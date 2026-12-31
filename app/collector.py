"""Collecte automatique : appelle l'API, enregistre les cotes et respecte le quota."""
import hashlib
import json
import logging
import threading
from datetime import timedelta

from . import config, db, propline, tennis

log = logging.getLogger("tennis")

EVENTS_EVERY = 15 * 60   # niveaux, qualifications, matchs sans cote
SCORES_EVERY = 30 * 60   # matchs terminés, abandons, annulations (à chaque passage si un match se joue)
RESERVE = 40             # appels gardés pour les demandes manuelles
MANUAL_COOLDOWN = 60     # secondes entre deux actualisations manuelles


# --- Enregistrement ---------------------------------------------------------------

def _flag(value):
    return None if value is None else int(bool(value))


def _valid(event):
    named = all(any(c.isalpha() for c in event.get(k) or "") for k in ("home_team", "away_team"))
    return bool(event.get("id") and named
                and not event.get("is_outright") and db.parse_iso(event.get("commence_time")))


def save_match(con, event, now):
    """Ajoute ou met à jour un match sans effacer une information déjà connue."""
    con.execute("""
        INSERT INTO matches (id, home, away, commence, tournament, tour, tier, qualifying, doubles, live,
                             first_seen, last_seen)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            home=excluded.home, away=excluded.away, commence=excluded.commence, live=excluded.live,
            tournament=COALESCE(excluded.tournament, tournament), tour=COALESCE(excluded.tour, tour),
            tier=COALESCE(excluded.tier, tier), qualifying=COALESCE(excluded.qualifying, qualifying),
            doubles=COALESCE(excluded.doubles, doubles), last_seen=excluded.last_seen""",
        (str(event["id"]), event["home_team"], event["away_team"],
         db.iso(db.parse_iso(event["commence_time"])), event.get("tournament"), event.get("tour"),
         event.get("tier"), _flag(event.get("qualifying")), _flag(event.get("doubles")),
         int(bool(event.get("live"))), now, now))
    # L'API fusionne parfois deux fiches du même match : on rattache l'ancien historique.
    for old in event.get("merged_from_event_ids") or []:
        old, new = str(old), str(event["id"])
        if old != new and con.execute("SELECT 1 FROM matches WHERE id=?", (old,)).fetchone():
            con.execute("UPDATE history SET match_id=? WHERE match_id=?", (new, old))
            con.execute("DELETE FROM quotes WHERE match_id=?", (old,))
            con.execute("DELETE FROM matches WHERE id=?", (old,))


def _add_history(con, match_id, book, home, away, live, now):
    con.execute("INSERT INTO history (match_id, book, home, away, live, seen_at) VALUES (?,?,?,?,?,?)",
                (match_id, book, home, away, live, now))


def save_odds(events, now):
    with db.connect() as con:
        for event in filter(_valid, events):
            save_match(con, event, now)
            match_id, live = str(event["id"]), int(bool(event.get("live")))
            status = con.execute("SELECT status FROM matches WHERE id=?", (match_id,)).fetchone()["status"]
            if status and status not in ("upcoming", "postponed"):
                live = 1    # match commencé ou fini : ce n'est plus une cote d'avant-match
            known = {r["book"]: r for r in
                     con.execute("SELECT * FROM quotes WHERE match_id=?", (match_id,))}
            usable, listed = [], 0
            for bookmaker in event.get("bookmakers") or []:
                key = bookmaker.get("key")
                if not key or key in tennis.PICKEM:
                    continue
                quote = tennis.match_winner(event, bookmaker)
                if not quote:
                    continue
                listed += 1
                home, away = quote["home"], quote["away"]
                # Cote figée depuis le début du match, ou copie d'un autre bookmaker : hors moyenne.
                averaged = (not bookmaker.get("same_prices_as") and not (live and bookmaker.get("pregame_only"))
                            and tennis.margin_ok(home, away))
                con.execute("INSERT INTO books VALUES (?,?) ON CONFLICT(key) DO UPDATE SET title=excluded.title",
                            (key, bookmaker.get("title") or key))
                con.execute("INSERT OR REPLACE INTO quotes VALUES (?,?,?,?,?,?,1,?,?)",
                            (match_id, key, home, away, int(quote["suspended"]), int(averaged),
                             quote["time"], now))
                before = known.get(key)
                if not quote["suspended"]:
                    if averaged:
                        usable.append(quote)
                    if before is None or (before["home"], before["away"]) != (home, away):
                        _add_history(con, match_id, key, home, away, live, now)
            mean = tennis.average(usable)
            if mean:
                last = con.execute("SELECT home, away FROM history WHERE match_id=? AND book='*' "
                                   "ORDER BY id DESC LIMIT 1", (match_id,)).fetchone()
                if last is None or (last["home"], last["away"]) != mean:
                    _add_history(con, match_id, "*", *mean, live, now)
            con.execute("UPDATE matches SET cur_home=?, cur_away=?, cur_books=?, listed_books=?, "
                        "cur_at=COALESCE(?, cur_at) WHERE id=?",
                        (*(mean or (None, None)), len(usable), listed, now if mean else None, match_id))
        # Ce qui n'est plus dans la réponse n'est plus proposé : la cote ne doit plus paraître actuelle.
        con.execute("UPDATE quotes SET active=0 WHERE active=1 AND seen_at<>?", (now,))
        con.execute("UPDATE matches SET cur_home=NULL, cur_away=NULL, cur_books=0, listed_books=0, live=0 "
                    "WHERE listed_books>0 AND id NOT IN (SELECT match_id FROM quotes WHERE active=1)")


def save_events(events, now):
    with db.connect() as con:
        for event in filter(_valid, events):
            save_match(con, event, now)


def save_scores(rows):
    with db.connect() as con:
        for row in rows:
            play = row.get("situation") if isinstance(row.get("situation"), dict) else {}
            live_state = json.dumps({"period": row.get("period"), "sets": play.get("sets"),
                                     "points": play.get("points"), "server": play.get("server")}) if play else None
            # Le détail des sets n'est donné qu'en direct : on garde le dernier connu, marqué comme ancien.
            if live_state is None:
                known = con.execute("SELECT live_state FROM matches WHERE id=?", (str(row.get("id")),)).fetchone()
                if known and known["live_state"]:
                    live_state = json.dumps({"sets": json.loads(known["live_state"]).get("sets"), "old": True})
            con.execute("UPDATE matches SET status=?, home_score=?, away_score=?, "
                        "live_state=COALESCE(?, live_state) WHERE id=?",
                        (row.get("status") or ("final" if row.get("completed") else None),
                         row.get("home_score"), row.get("away_score"), live_state, str(row.get("id"))))


# --- Boucle -------------------------------------------------------------------------

class Collector:
    def __init__(self):
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._manual_at = None
        self.running = False
        self.error = None          # {"code", "message"}
        self.next_run = None
        self.interval = None       # secondes, après adaptation au quota

    def start(self):
        threading.Thread(target=self._loop, name="collecte", daemon=True).start()

    def request_refresh(self):
        """Demande manuelle. -> (acceptée, message)"""
        with self._lock:
            now = db.now_utc()
            if self.running:
                return False, "Une actualisation est déjà en cours."
            if self._manual_at and (now - self._manual_at).total_seconds() < MANUAL_COOLDOWN:
                return False, "Cotes tout juste actualisées. Réessayez dans une minute."
            blocked = self._blocked_until()
            if blocked and self.error and self.error["code"] in ("quota", "rate", "local_limit"):
                return False, self.error["message"]
            self._manual_at = now
        with db.connect() as con:
            db.set_meta(con, "blocked_until", None)
        self.next_run = now
        self._wake.set()
        return True, "Actualisation lancée."

    # -- quota et attente --

    @staticmethod
    def _key_mark():
        return hashlib.sha256(config.api_key().encode()).hexdigest()[:12]

    def _blocked_until(self):
        """Fin d'une pause demandée par l'API. Une nouvelle clé annule la pause."""
        with db.connect() as con:
            until = db.parse_iso(db.get_meta(con, "blocked_until"))
            mark = db.get_meta(con, "blocked_key")
        return until if until and until > db.now_utc() and mark == self._key_mark() else None

    def _block(self, seconds):
        with db.connect() as con:
            db.set_meta(con, "blocked_until", db.iso(db.now_utc() + timedelta(seconds=seconds)))
            db.set_meta(con, "blocked_key", self._key_mark())

    def _pick_interval(self):
        """Intervalle voulu, allongé si le quota restant ne suffit pas jusqu'à minuit UTC."""
        wanted = config.refresh_minutes() * 60
        now = db.now_utc()
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0)
        left = config.daily_limit() - db.calls_today()
        if propline.quota.get("remaining") is not None:
            left = min(left, propline.quota["remaining"])
        seconds = (midnight - now).total_seconds()
        # Un passage coûte au plus 2 appels (cotes et scores), plus la liste des matchs à part.
        budget = max(1, (left - RESERVE - seconds / EVENTS_EVERY) / 2)
        return int(max(wanted, min(seconds / budget, 6 * 3600)))

    def _due(self, con, name, every):
        last = db.parse_iso(db.get_meta(con, name))
        return last is None or (db.now_utc() - last).total_seconds() >= every

    # -- un passage --

    def run_once(self):
        now = db.iso(db.now_utc())
        rows = propline.odds()
        if not isinstance(rows, list):
            raise propline.ApiError("bad_json", "L'API a renvoyé une réponse inattendue.", 300)
        with db.connect() as con:
            had_odds = con.execute("SELECT COUNT(*) FROM quotes WHERE active=1").fetchone()[0]
        if not rows and had_odds > 20:
            # Un tableau soudain vide est une panne probable : on garde les cotes déjà relevées.
            raise propline.ApiError("empty", "L'API n'a renvoyé aucun match. Dernières cotes conservées.", 300)
        save_odds(rows, now)
        with db.connect() as con:
            db.set_meta(con, "last_success", now)
            unknown = con.execute("SELECT 1 FROM matches WHERE last_seen=? AND tier IS NULL AND doubles IS NULL "
                                  "LIMIT 1", (now,)).fetchone()
            events_due = self._due(con, "events_at", EVENTS_EVERY) or (
                unknown and self._due(con, "events_at", 290))
            playing = con.execute("SELECT 1 FROM matches WHERE live=1 LIMIT 1").fetchone()
            # Match commencé sans résultat : on redemande les scores à chaque passage.
            waiting = con.execute("SELECT 1 FROM matches WHERE commence<=? AND commence>? AND (status IS NULL OR "
                                  "status IN ('upcoming', 'in_progress')) LIMIT 1",
                                  (now, db.iso(db.now_utc() - timedelta(hours=8)))).fetchone()
            scores_due = playing or waiting or self._due(con, "scores_at", SCORES_EVERY)
        if events_due:
            rows = propline.events()
            save_events(rows if isinstance(rows, list) else [], now)
            with db.connect() as con:
                db.set_meta(con, "events_at", now)
        if scores_due:
            rows = propline.scores()
            save_scores(rows if isinstance(rows, list) else [])
            with db.connect() as con:
                db.set_meta(con, "scores_at", now)

    def _cycle(self):
        self.running = True
        try:
            self.run_once()
            self.error = None
            self.interval = self._pick_interval()
            self.next_run = db.now_utc() + timedelta(seconds=self.interval)
            log.info("Cotes actualisées. Appels aujourd'hui : %s", db.calls_today())
        except propline.ApiError as err:
            self.error = {"code": err.code, "message": err.message}
            pause = err.retry_after or 120
            self.next_run = db.now_utc() + timedelta(seconds=pause)
            if err.code != "no_key":
                self._block(pause)
            log.warning("Actualisation impossible (%s) : %s", err.code, err.message)
        except Exception:
            self.error = {"code": "internal", "message": "Erreur interne. Détail dans data\\journal.log."}
            self.next_run = db.now_utc() + timedelta(seconds=300)
            log.exception("Erreur pendant la collecte")
        finally:
            self.running = False

    def _loop(self):
        # Au redémarrage, des cotes récentes déjà en base ne sont pas redemandées.
        with db.connect() as con:
            last = db.parse_iso(db.get_meta(con, "last_success"))
        blocked = self._blocked_until()
        if blocked:
            self.next_run = blocked
            self.error = {"code": "quota", "message": "Pause demandée par l'API. Reprise automatique."}
        elif last:
            self.next_run = last + timedelta(seconds=config.refresh_minutes() * 60)
        last_purge = None
        while True:
            now = db.now_utc()
            if not config.api_key():
                self.error = {"code": "no_key", "message": "Aucune clé API."}
                self.next_run = None
            elif self.error and self.error["code"] == "no_key":
                self.error, self.next_run = None, now
            if self.error and self.error["code"] in ("quota", "bad_key") and not self._blocked_until():
                self.next_run = now     # pause terminée, ou clé remplacée
            if config.api_key() and (self.next_run is None or now >= self.next_run):
                self._cycle()
            if last_purge != now.date():
                last_purge = now.date()
                db.purge(config.history_days())
            # Réveils courts : une clé collée, une demande manuelle ou une sortie de veille sont vite vues.
            self._wake.wait(5)
            self._wake.clear()

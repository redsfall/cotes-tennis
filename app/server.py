"""Site local Flask : pages et données lues dans la base, sans appel à l'API (sauf « autres cotes »)."""
import json
import os
import threading
import time
from datetime import date, datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from flask import Flask, abort, jsonify, request, send_from_directory

from . import config, db, propline, tennis
from .collector import Collector

PARIS = ZoneInfo("Europe/Paris")
app = Flask(__name__, static_folder="static", static_url_path="/static")
collector = Collector()
_markets_cache = {}      # id du match -> (heure, données)
MARKETS_TTL = 300


@app.before_request
def local_only():
    """Seul ce navigateur, sur cet ordinateur, peut utiliser le site."""
    if (request.host or "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method == "POST" and request.headers.get("X-Requested-With") != "cotes-tennis":
        abort(403)


@app.after_request
def headers(response):
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"
    return response


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


# --- Aides ------------------------------------------------------------------------

def paris(text):
    dt = db.parse_iso(text)
    return dt.astimezone(PARIS) if dt else None


def stamp(text):
    """Date de la base -> {iso, day, time} à l'heure de Paris."""
    dt = paris(text)
    return dt and {"iso": dt.isoformat(), "day": dt.strftime("%Y-%m-%d"), "time": dt.strftime("%H:%M")}


def day_bounds(day):
    start = datetime(day.year, day.month, day.day, tzinfo=PARIS)
    nxt = day + timedelta(days=1)
    return db.iso(start), db.iso(datetime(nxt.year, nxt.month, nxt.day, tzinfo=PARIS))


STATUS = {"final": "Terminé", "retired": "Abandon", "walkover": "Forfait", "postponed": "Reporté",
          "cancelled": "Annulé", "expired": "Score non fourni"}
WAIT = 4 * 3600     # au-delà, sans nouvelle de l'API, le match est classé sans résultat


def status_of(row, last_success):
    if row["status"] in STATUS:
        return "closed", STATUS[row["status"]]
    if row["live"] or row["status"] == "in_progress":
        try:
            period = str(json.loads(row["live_state"] or "{}").get("period") or "")
        except ValueError:
            period = ""
        return "live", (f"{period[4:]}. set" if period.startswith("Set ") else "En direct")
    late = (db.now_utc() - db.parse_iso(row["commence"])).total_seconds()
    if late < 0:
        return "upcoming", None
    if row["cur_home"] is None and late > WAIT:
        return "closed", "Score non fourni"
    # Vu en direct puis plus rien : le résultat arrive en général au relevé suivant.
    return "started", ("Résultat attendu" if row["live_state"] or row["cur_home"] is None else "Début attendu")


def score_of(row, state, need=2):
    """Score affichable. need : sets à gagner, ou None si le format n'est pas connu (doubles, UTR).

    Seul ce qui est certain est affiché : {won: sets gagnés, sets: détail, games: total de jeux, winner}.
    """
    try:
        play = json.loads(row["live_state"] or "{}")
        sets = [[int(a), int(b)] for a, b in play.get("sets") or []][:5]
    except (ValueError, TypeError):
        play, sets = {}, []
    pair = None if row["home_score"] is None or row["away_score"] is None else [row["home_score"], row["away_score"]]
    empty = {"won": None, "sets": [], "games": None, "winner": None, "server": None, "points": None}
    if state == "live":
        points = play.get("points")
        if play.get("old"):      # l'API ne donne plus le score : ne pas présenter l'ancien comme actuel
            return empty
        return {**empty, "won": pair if pair and max(pair) <= 3 else None, "sets": sets, "server": play.get("server"),
                "points": points if isinstance(points, list) and len(points) == 2 else None}
    if state != "closed" or not pair or row["status"] not in ("final", "retired"):
        return None
    if row["status"] == "retired":
        return {**empty, "games": pair}
    if max(pair) <= 3:      # déjà en sets
        return {**empty, "won": pair, "winner": "home" if pair[0] > pair[1] else "away" if pair[1] > pair[0] else None}
    if not need:
        return {**empty, "games": pair}
    winner, won, detail = tennis.read_result(pair, sets, need)
    return {**empty, "won": won, "sets": detail or [], "games": pair, "winner": winner}

def opening_rows(con, match_ids, book):
    """Première et dernière cote d'avant-match relevées, par match."""
    result = {}
    for i in range(0, len(match_ids), 500):
        part = match_ids[i:i + 500]
        marks = ",".join("?" * len(part))
        rows = con.execute(f"""
            SELECT h.match_id, h.home, h.away, h.seen_at, x.first FROM history h JOIN (
                SELECT MIN(id) AS first, MAX(id) AS last FROM history
                WHERE book=? AND live=0 AND match_id IN ({marks}) GROUP BY match_id) x
            ON h.id IN (x.first, x.last) ORDER BY h.id""", (book, *part))
        for r in rows:
            entry = result.setdefault(r["match_id"], {})
            entry.setdefault("open", r)
            entry["last"] = r
    return result


def pair(row):
    return row and {"home": row["home"], "away": row["away"], "at": stamp(row["seen_at"])}


def itf_stages(con):
    rows = con.execute("SELECT DISTINCT tier, tour, tournament, commence FROM matches WHERE tournament IS NOT NULL")
    return tennis.itf_stages((*tennis.classify(r["tier"], r["tour"], r["tournament"]), r["tournament"],
                              db.parse_iso(r["commence"]).timestamp()) for r in rows)


def named(row, stages):
    """-> (catégorie, niveau, nom unique du tournoi)."""
    category, level = tennis.classify(row["tier"], row["tour"], row["tournament"])
    label, level = tennis.tournament_label(row["tournament"], category, level,
                                           db.parse_iso(row["commence"]).timestamp(), stages)
    return category, level, label


DONE = ("final", "retired", "walkover")


def merge(rows, seen, weight):
    """Réunit les fiches d'un même match que l'API sépare quand un bookmaker écrit les noms autrement.

    La fiche la plus complète est gardée et reprend le résultat connu de l'autre.
    seen : dernière cote moyenne par match. weight : nombre de bookmakers vus par match.
    """
    rows = [dict(r) for r in rows if name_ok(r["home"]) and name_ok(r["away"])]
    rows.sort(key=lambda r: (bool(r["tournament"]), weight.get(r["id"], 0), r["status"] in DONE), reverse=True)
    kept = []
    for r in rows:
        start = db.parse_iso(r["commence"])
        for k in kept:
            gap = abs((start - db.parse_iso(k["commence"])).total_seconds())
            if gap > 12 * 3600:
                continue
            link = tennis.same_match((r["home"], r["away"]), (k["home"], k["away"]))
            # Rencontres entre pays : le nom est traduit (« Kroatië »), on compare l'heure et les cotes.
            if (not link and gap == 0 and not r["tournament"] and "h2h" in (k["tournament"] or "").lower()
                    and weight.get(r["id"], 0) <= 2 and r["id"] in seen and k["id"] in seen
                    and all(abs(a / b - 1) < 0.12 for a, b in zip(seen[r["id"]], seen[k["id"]]))):
                link = "same"
            if link:
                take_result(k, r, link == "flipped")
                break
        else:
            kept.append(r)
    return sorted(kept, key=lambda r: (r["commence"], r["id"]))


def name_ok(name):
    return any(c.isalpha() for c in name)


def take_result(keep, other, flipped):
    if keep["status"] in DONE or not (other["status"] in DONE or other["status"] == "in_progress"):
        return
    if keep["status"] == "in_progress" and other["status"] == "in_progress" and keep["live_state"]:
        return
    a, b = ("away_score", "home_score") if flipped else ("home_score", "away_score")
    keep.update(status=other["status"], home_score=other[a], away_score=other[b])
    if not flipped:
        keep["live_state"] = other["live_state"] or keep["live_state"]


def merge_data(con):
    weight = {r[0]: r[1] for r in con.execute("SELECT match_id, COUNT(*) FROM quotes GROUP BY match_id")}
    seen = {r["match_id"]: (r["home"], r["away"]) for r in con.execute(
        "SELECT match_id, home, away FROM history WHERE id IN (SELECT MAX(id) FROM history WHERE book='*' GROUP BY match_id)")}
    return seen, weight

def describe(row, chosen, last_success, stages):
    category, level, label_name = named(row, stages)
    surface, origin = tennis.surface_for(label_name, category, chosen)
    if not surface:
        surface, origin = tennis.surface_for(row["tournament"], category, chosen)
    state, label = status_of(row, last_success)
    doubles = row["doubles"] if row["doubles"] is not None else ("/" in row["home"] and "/" in row["away"])
    return {"id": row["id"], "home": row["home"], "away": row["away"], "start": stamp(row["commence"]),
            "tournament": label_name, "category": category, "level": level, "surface": surface,
            "surface_origin": origin, "qualifying": bool(row["qualifying"]), "doubles": bool(doubles),
            "state": state, "state_label": label, "score": score_of(row, state, sets_needed(row, category, doubles))}


def sets_needed(row, category, doubles):
    if doubles or category in ("other", "unknown"):
        return None
    slam = category == "atp" and not row["qualifying"] and tennis.SLAMS.search(row["tournament"] or "")
    return 3 if slam else 2


def chosen_surfaces(con):
    return {r["venue"]: r["surface"] for r in con.execute("SELECT * FROM surfaces")}


# --- Données ------------------------------------------------------------------------

@app.get("/api/matches")
def matches():
    today = datetime.now(PARIS).date()
    wanted, book = request.args.get("date", "today"), request.args.get("book", "avg")
    if wanted == "all":
        low, high = day_bounds(today)[0], "9999"
    else:
        try:
            day = today if wanted == "today" else date.fromisoformat(wanted)
            low, high = day_bounds(day)
        except (ValueError, OverflowError):
            abort(400)
    with db.connect() as con:
        rows = con.execute("SELECT * FROM matches WHERE commence>=? AND commence<? ORDER BY commence, id",
                           (low, high)).fetchall()
        chosen, last_success, stages = chosen_surfaces(con), db.get_meta(con, "last_success"), itf_stages(con)
        rows = merge(rows, *merge_data(con))

        ids = [r["id"] for r in rows]
        single = book not in ("avg", "best")
        # « best » compare la meilleure cote actuelle à l'ouverture moyenne.
        openings = opening_rows(con, ids, book if single else "*")
        quotes = {}
        for q in con.execute("SELECT q.*, b.title FROM quotes q JOIN matches m ON m.id=q.match_id "
                             "LEFT JOIN books b ON b.key=q.book WHERE m.commence>=? AND m.commence<? "
                             "AND q.active=1 AND q.suspended=0", (low, high)):
            quotes.setdefault(q["match_id"], []).append(q)
        titles = {r["key"]: r["title"] for r in con.execute("SELECT * FROM books")}
    result = []
    for row in rows:
        item = describe(row, chosen, last_success, stages)
        offers = quotes.get(row["id"], [])
        fair = [q for q in offers if q["in_average"]]
        best = None
        if fair:
            top_home, top_away = max(fair, key=lambda q: q["home"]), max(fair, key=lambda q: q["away"])
            best = {"home": top_home["home"], "home_book": top_home["title"],
                    "away": top_away["away"], "away_book": top_away["title"]}
        if single:
            mine = next((q for q in offers if q["book"] == book), None)
            now = mine and {"home": mine["home"], "away": mine["away"]}
        elif book == "best":
            now = best and {"home": best["home"], "away": best["away"]}
        else:
            now = {"home": row["cur_home"], "away": row["cur_away"]} if row["cur_home"] else None
        # Un match terminé n'a plus de cote « actuelle ».
        if item["state"] == "closed":
            now = None
        seen = openings.get(row["id"], {})
        item.update(now=now, open=pair(seen.get("open")), last=pair(seen.get("last")), best=best,
                    books=len(offers), listed=row["listed_books"],
                    prob=tennis.probabilities(now["home"], now["away"]) if now else None)
        result.append(item)
    return jsonify(matches=result, day=wanted, books=[{"key": k, "title": t} for k, t in
                                                      sorted(titles.items(), key=lambda x: x[1].lower())])


def around(commence):
    start = db.parse_iso(commence)
    return db.iso(start - timedelta(hours=12)), db.iso(start + timedelta(hours=12))


@app.get("/api/match/<match_id>")
def match_detail(match_id):
    with db.connect() as con:
        row = con.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
        if not row:
            abort(404)
        day = [r for r in con.execute("SELECT * FROM matches WHERE commence BETWEEN ? AND ?", around(row["commence"]))
               if r["id"] != row["id"] and tennis.same_match((r["home"], r["away"]), (row["home"], row["away"]))]
        row = dict(row)
        for other in day:
            take_result(row, other, tennis.same_match((other["home"], other["away"]), (row["home"], row["away"])) == "flipped")
        item = describe(row, chosen_surfaces(con), db.get_meta(con, "last_success"), itf_stages(con))
        books = []
        for q in con.execute("SELECT q.*, b.title FROM quotes q LEFT JOIN books b ON b.key=q.book "
                             "WHERE match_id=? ORDER BY active DESC, suspended, title COLLATE NOCASE",
                             (match_id,)):
            first = con.execute("SELECT home, away, seen_at FROM history WHERE match_id=? AND book=? AND live=0 "
                                "ORDER BY id LIMIT 1", (match_id, q["book"])).fetchone()
            last = con.execute("SELECT home, away, seen_at FROM history WHERE match_id=? AND book=? AND live=0 "
                               "ORDER BY id DESC LIMIT 1", (match_id, q["book"])).fetchone()
            books.append({"key": q["book"], "last": pair(last), "title": q["title"] or q["book"], "home": q["home"], "away": q["away"],
                          "open": pair(first), "active": bool(q["active"]), "suspended": bool(q["suspended"]),
                          "in_average": bool(q["in_average"]), "at": stamp(q["seen_at"])})
        series = [{"home": h["home"], "away": h["away"], "live": bool(h["live"]), "at": stamp(h["seen_at"])}
                  for h in con.execute("SELECT * FROM history WHERE match_id=? AND book='*' ORDER BY id",
                                       (match_id,))]
    now = {"home": row["cur_home"], "away": row["cur_away"]} if row["cur_home"] else None
    item.update(now=now, now_at=stamp(row["cur_at"]), books=books, series=series,
                prob=tennis.probabilities(now["home"], now["away"]) if now else None)
    return jsonify(item)


MARKET_NAMES = {"h2h": "Vainqueur", "spreads": "Handicap jeux", "totals": "Total de jeux",
                "total_sets": "Nombre de sets", "set_spread": "Handicap sets"}


def period_name(period):
    if not period:
        return "Match"
    return f"Set {period[1:]}" if len(period) == 2 and period[0] == "s" else None


def group_markets(event):
    """Regroupe les autres marchés par type, période et ligne, avec la meilleure cote de chaque issue."""
    groups = {}
    for bookmaker in event.get("bookmakers") or []:
        if bookmaker.get("key") in tennis.PICKEM or bookmaker.get("same_prices_as"):
            continue
        for market in bookmaker.get("markets") or []:
            key, period = market.get("key"), period_name(market.get("period"))
            if key not in MARKET_NAMES or period is None or market.get("suspended_at") or market.get("team"):
                continue
            if key == "h2h" and period == "Match":
                continue
            legs = {}
            for o in market.get("outcomes") or []:
                side, price, name = tennis.side_of(o, event), tennis.to_decimal(o), str(o.get("name") or "")
                leg = side or {"over": "over", "under": "under"}.get(name.lower())
                if leg and price:
                    legs[leg] = (price, o.get("point"))
            order = ("home", "away") if "home" in legs else ("over", "under")
            if set(legs) != set(order):
                continue
            point = legs[order[0]][1]
            if key != "h2h" and point is None:
                continue
            if not tennis.margin_ok(legs[order[0]][0], legs[order[1]][0]):
                continue
            group = groups.setdefault((key, period, point, order), [])
            group.append((bookmaker.get("title") or bookmaker.get("key"), legs[order[0]][0], legs[order[1]][0]))
    result = []
    rank = list(MARKET_NAMES)
    for (key, period, point, order), offers in sorted(
            groups.items(), key=lambda g: (g[0][1] != "Match", g[0][1], rank.index(g[0][0]), g[0][2] or 0)):
        names = {"home": event["home_team"], "away": event["away_team"], "over": "Plus de", "under": "Moins de"}
        legs = []
        for index, leg in enumerate(order, 1):
            top = max(offers, key=lambda o: o[index])
            line = point if point is None or leg != "away" else -point
            legs.append({"name": names[leg], "point": line, "average": round(median(o[index] for o in offers), 3),
                         "best": top[index], "best_book": top[0]})
        result.append({"market": MARKET_NAMES[key], "period": period, "signed": order[0] == "home",
                       "legs": legs, "books": len(offers)})
    return result


@app.get("/api/match/<match_id>/markets")
def match_markets(match_id):
    """Handicaps, totaux et sets : 1 appel à l'API, gardé 5 minutes en mémoire."""
    with db.connect() as con:
        if not con.execute("SELECT 1 FROM matches WHERE id=?", (match_id,)).fetchone():
            abort(404)
    cached = _markets_cache.get(match_id)
    if not cached or time.time() - cached[0] > MARKETS_TTL:
        try:
            event = propline.event_markets(match_id)
        except propline.ApiError as err:
            return jsonify(error=err.message), 503
        if not isinstance(event, dict) or not event.get("home_team"):
            return jsonify(error="L'API a renvoyé une réponse inattendue."), 503
        cached = (time.time(), group_markets(event))
        if len(_markets_cache) > 200:
            _markets_cache.clear()
        _markets_cache[match_id] = cached
    return jsonify(markets=cached[1], time=datetime.fromtimestamp(cached[0], PARIS).strftime("%H:%M"))


@app.get("/api/status")
def status():
    today = datetime.now(PARIS).date()
    with db.connect() as con:
        last = db.get_meta(con, "last_success")
        days = []
        for offset in range(-1, 7):
            day = today + timedelta(days=offset)
            count = con.execute("SELECT COUNT(*) FROM matches WHERE commence>=? AND commence<?",
                                day_bounds(day)).fetchone()[0]
            days.append({"date": day.isoformat(), "count": count})
    age = (db.now_utc() - db.parse_iso(last)).total_seconds() if last else None
    interval = collector.interval or config.refresh_minutes() * 60
    limit = min(config.daily_limit(), propline.quota.get("limit") or config.daily_limit())
    used = max(db.calls_today(), propline.quota.get("used") or 0) if propline.quota else db.calls_today()
    return jsonify(
        today=today.isoformat(), days=days, last=stamp(last), age=age,
        stale=bool(age is not None and age > 3 * interval),
        next=stamp(db.iso(collector.next_run)) if collector.next_run else None,
        running=collector.running, error=collector.error, has_key=bool(config.api_key()),
        interval=round(interval / 60, 1), wanted=config.refresh_minutes(),
        calls={"used": used, "limit": limit}, env_file=str(config.ENV_FILE))


@app.post("/api/refresh")
def refresh():
    if not config.api_key():
        return jsonify(ok=False, message="Ajoutez d'abord votre clé API dans le fichier .env.")
    ok, message = collector.request_refresh()
    return jsonify(ok=ok, message=message)


@app.post("/api/quit")
def quit_site():
    """Arrêt demandé par arreter.bat. Chaque écriture est déjà validée dans la base."""
    threading.Timer(0.5, os._exit, (0,)).start()
    return jsonify(ok=True)


@app.post("/api/surface")
def set_surface():
    """Surface choisie à la main pour un tournoi. Mémorisée pour les prochaines éditions."""
    data = request.get_json(silent=True) or {}
    surface = data.get("surface")
    with db.connect() as con:
        row = con.execute("SELECT * FROM matches WHERE id=?", (str(data.get("match_id")),)).fetchone()
        if not row or surface not in (*tennis.SURFACES, None):
            abort(400)
        category, _, label = named(row, itf_stages(con))
        venue = tennis.venue_key(label, category)
        if not venue:
            return jsonify(ok=False, message="Ce tournoi n'a pas de nom utilisable."), 400
        if surface:
            con.execute("INSERT OR REPLACE INTO surfaces VALUES (?,?)", (venue, surface))
        else:
            con.execute("DELETE FROM surfaces WHERE venue=?", (venue,))
    return jsonify(ok=True)

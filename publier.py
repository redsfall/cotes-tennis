"""Un relevé : lit l'API, met à jour l'historique, puis fabrique la page HTML et ses données chiffrées.

Lancé par GitHub Actions. Réglages : secrets PROPLINE_API_KEY et SITE_PASSWORD.
Rien de lisible n'est publié : ni la clé, ni les cotes, ni l'historique.
"""
import json
import logging
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("TENNIS_WORK", HERE / "travail"))      # jamais publié
STATE = Path(os.environ.get("TENNIS_STATE", HERE / "etat"))       # historique chiffré, gardé entre deux relevés
SITE = Path(os.environ.get("TENNIS_SITE", HERE / "site"))         # ce qui est mis en ligne
WORK.mkdir(parents=True, exist_ok=True)
STATE.mkdir(parents=True, exist_ok=True)
os.environ["TENNIS_DATA_DIR"] = str(WORK)
os.environ["TENNIS_ENV_FILE"] = str(WORK / "reglages.env")

DAYS = range(-2, 8)
MARKETS = "h2h,spreads,totals,total_sets,set_spread"


def vault(action, source, target):
    return subprocess.run(["node", str(HERE / "coffre.mjs"), action, str(source), str(target)]).returncode


def stop(message):
    print(f"::error::{message}")
    sys.exit(1)


def main():
    key = os.environ.get("PROPLINE_API_KEY", "").strip()
    if not key:
        stop("Le secret PROPLINE_API_KEY est absent ou vide.")
    if len(os.environ.get("SITE_PASSWORD", "").strip()) < 12:
        stop("Le secret SITE_PASSWORD doit contenir au moins 12 caractères.")
    (WORK / "reglages.env").write_text(f"PROPLINE_API_KEY={key}\nHISTORY_DAYS=10\n", encoding="utf-8")

    database, saved = WORK / "tennis.db", STATE / "historique.coffre"
    if saved.exists() and not database.exists() and vault("ouvrir", saved, database):
        print("::warning::Historique illisible (mot de passe changé ?). Un nouvel historique commence.")
        database.unlink(missing_ok=True)

    from app import config, db, propline, server, tennis
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    db.init()

    # Un seul appel ramène tous les matchs avec toutes leurs cotes.
    received = []

    def all_odds():
        rows = propline.get("/v1/sports/tennis/odds", markets=MARKETS, period="all")
        received.extend(rows if isinstance(rows, list) else [])
        return rows

    propline.odds = all_odds
    collector = server.collector
    if collector._blocked_until():
        collector.error = {"code": "quota", "message": "Quota gratuit du jour épuisé. Reprise automatique."}
    else:
        collector._cycle()
    db.purge(config.history_days())
    if collector.error:
        if collector.error["code"] == "bad_key":
            collector.error["message"] = "Clé API refusée. Vérifiez le secret PROPLINE_API_KEY sur GitHub."
        elif collector.error["code"] == "internal":
            collector.error["message"] = "Le dernier relevé a échoué. Nouvel essai automatique."

    SITE.mkdir(parents=True, exist_ok=True)
    data = export(server, collector, received)
    plain = WORK / "donnees.json"
    plain.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    if vault("fermer", plain, SITE / "donnees.coffre") or vault("fermer", compact(db, database), saved):
        stop("Chiffrement impossible.")

    static = HERE / "app" / "static"
    for name in ("app.js", "style.css", "theme.js", "icon.svg"):
        shutil.copy(static / name, SITE / name)
    for name in ("index.html", "enligne.js", "enligne.css"):
        shutil.copy(HERE / "web" / name, SITE / name)
    (SITE / ".nojekyll").touch()
    print(f"{len(data['matches'])} matchs, page de {round((SITE / 'donnees.coffre').stat().st_size / 1000)} ko, "
          f"historique de {round(saved.stat().st_size / 1000)} ko.")


def compact(db, database):
    """Copie propre de la base, sans fichier temporaire de SQLite."""
    copy = database.with_name("copie.db")
    copy.unlink(missing_ok=True)
    with db.connect() as con:
        con.execute("VACUUM INTO ?", (str(copy),))
    return copy


def export(server, collector, received):
    """Mêmes réponses que le site local, réunies en un seul fichier."""
    client = server.app.test_client()

    def read(path):
        response = client.get(path, base_url="http://127.0.0.1")
        if response.status_code != 200:
            raise RuntimeError(f"{path} : {response.status_code}")
        return response.get_json()

    markets = {}
    for event in received:
        if event.get("id") and event.get("home_team") and event.get("away_team"):
            markets[str(event["id"])] = server.group_markets(event)
    today = datetime.now(server.PARIS).date()
    matches, books = [], []
    for offset in DAYS:
        answer = read(f"/api/matches?date={(today + timedelta(days=offset)).isoformat()}")
        books = answer["books"]
        for match in answer["matches"]:
            detail = read(f"/api/match/{match['id']}")
            match["detail"] = {k: detail[k] for k in ("books", "series", "now", "now_at", "prob")}
            match["markets"] = markets.get(match["id"], [])
            matches.append(match)
    status = read("/api/status")
    return {"made": server.stamp(server.db.iso(server.db.now_utc())), "matches": matches, "books": books,
            "status": {"last": status["last"], "calls": status["calls"], "error": collector.error}}


if __name__ == "__main__":
    main()

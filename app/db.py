"""Base SQLite locale : matchs, dernières cotes, historique, surfaces, compteur d'appels."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    id            TEXT PRIMARY KEY,
    home          TEXT NOT NULL,
    away          TEXT NOT NULL,
    commence      TEXT NOT NULL,
    tournament    TEXT,
    tour          TEXT,
    tier          TEXT,
    qualifying    INTEGER,
    doubles       INTEGER,
    live          INTEGER NOT NULL DEFAULT 0,
    status        TEXT,
    home_score    INTEGER,
    away_score    INTEGER,
    live_state    TEXT,             -- sets, point en cours et serveur (JSON)
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    cur_home      REAL,
    cur_away      REAL,
    cur_books     INTEGER NOT NULL DEFAULT 0,
    listed_books  INTEGER NOT NULL DEFAULT 0,
    cur_at        TEXT
);
CREATE INDEX IF NOT EXISTS idx_matches_commence ON matches(commence);

-- Dernière cote connue de chaque bookmaker.
CREATE TABLE IF NOT EXISTS quotes (
    match_id   TEXT NOT NULL,
    book       TEXT NOT NULL,
    home       REAL NOT NULL,
    away       REAL NOT NULL,
    suspended  INTEGER NOT NULL DEFAULT 0,
    in_average INTEGER NOT NULL DEFAULT 1,
    active     INTEGER NOT NULL DEFAULT 1,
    book_time  TEXT,
    seen_at    TEXT NOT NULL,
    PRIMARY KEY (match_id, book)
);

-- Une ligne par changement de cote. book = '*' : moyenne (médiane) des bookmakers.
CREATE TABLE IF NOT EXISTS history (
    id        INTEGER PRIMARY KEY,
    match_id  TEXT NOT NULL,
    book      TEXT NOT NULL,
    home      REAL NOT NULL,
    away      REAL NOT NULL,
    live      INTEGER NOT NULL DEFAULT 0,
    seen_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history ON history(match_id, book, id);

CREATE TABLE IF NOT EXISTS books (key TEXT PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS surfaces (venue TEXT PRIMARY KEY, surface TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    """Date ISO de l'API -> datetime UTC, ou None si la valeur est inutilisable."""
    try:
        dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


@contextmanager
def connect():
    """Une connexion par opération : validée à la fin, annulée en cas d'erreur."""
    con = sqlite3.connect(config.DB_FILE, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def init():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)


def get_meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(con, key, value):
    con.execute("INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, None if value is None else str(value)))


def count_call():
    with connect() as con:
        con.execute("INSERT INTO usage VALUES (?,1) ON CONFLICT(day) DO UPDATE SET calls=calls+1",
                    (now_utc().strftime("%Y-%m-%d"),))


def calls_today():
    with connect() as con:
        row = con.execute("SELECT calls FROM usage WHERE day=?",
                          (now_utc().strftime("%Y-%m-%d"),)).fetchone()
    return row["calls"] if row else 0


def purge(days):
    limit = iso(now_utc() - timedelta(days=days))
    with connect() as con:
        for table in ("history", "quotes"):
            con.execute(f"DELETE FROM {table} WHERE match_id IN "
                        "(SELECT id FROM matches WHERE commence < ?)", (limit,))
        con.execute("DELETE FROM matches WHERE commence < ?", (limit,))
        con.execute("DELETE FROM usage WHERE day < ?", (limit[:10],))

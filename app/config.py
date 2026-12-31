"""Réglages : lus dans le fichier .env, relu à chaque utilisation.

Relire le fichier à chaque fois permet de coller sa clé API sans redémarrer.
"""
import os
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
DATA_DIR = Path(os.environ.get("TENNIS_DATA_DIR", ROOT / "data"))
DB_FILE = DATA_DIR / "tennis.db"
LOG_FILE = DATA_DIR / "journal.log"
API_BASE = os.environ.get("PROPLINE_BASE_URL", "https://api.prop-line.com")


def _env():
    env_file = Path(os.environ.get("TENNIS_ENV_FILE", ENV_FILE))
    try:
        # utf-8-sig : le Bloc-notes de Windows peut ajouter une marque invisible au début.
        return dotenv_values(env_file, encoding="utf-8-sig") if env_file.exists() else {}
    except (OSError, UnicodeDecodeError):
        return {}


def _int(name, default, low, high):
    try:
        value = int(str(_env().get(name) or default).strip())
    except ValueError:
        value = default
    return max(low, min(high, value))


def api_key():
    key = (_env().get("PROPLINE_API_KEY") or "").strip()
    return "" if key.lower().startswith("collez") else key


def refresh_minutes():
    return _int("REFRESH_MINUTES", 5, 1, 1440)


def daily_limit():
    return _int("API_DAILY_LIMIT", 1000, 10, 10_000_000)


def history_days():
    return _int("HISTORY_DAYS", 90, 1, 3650)


def port():
    return _int("PORT", 5000, 1024, 65535)

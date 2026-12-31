"""Client de l'API PropLine (https://prop-line.com/docs).

La clé voyage dans un en-tête, jamais dans l'adresse : elle n'apparaît donc pas dans le journal.
"""
import requests

from . import config, db


class ApiError(Exception):
    """Erreur expliquée en français. retry_after : secondes à attendre avant de réessayer."""

    def __init__(self, code, message, retry_after=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


_session = requests.Session()
_session.headers.update({"Accept": "application/json", "User-Agent": "cotes-tennis-local/1.0"})

# Quota annoncé par l'API dans ses en-têtes : {"limit", "used", "remaining", "reset"}
quota = {}


def _header_int(response, name):
    try:
        return int(float(response.headers[name]))
    except (KeyError, ValueError):
        return None


def _read_quota(response):
    values = {k: _header_int(response, f"X-Daily-{k.capitalize()}")
              for k in ("limit", "used", "remaining", "reset")}
    if values["remaining"] is not None:
        quota.clear()
        quota.update(values)


def _error_code(response):
    try:
        detail = response.json().get("detail")
        return detail.get("error", "") if isinstance(detail, dict) else ""
    except (ValueError, AttributeError):
        return ""


def get(path, **params):
    key = config.api_key()
    if not key:
        raise ApiError("no_key", "Aucune clé API. Collez votre clé dans le fichier .env.")
    if db.calls_today() >= config.daily_limit():
        raise ApiError("local_limit", "Limite quotidienne fixée dans le fichier .env atteinte. "
                       "Reprise automatique à minuit UTC.", 3600)
    db.count_call()
    try:
        response = _session.get(config.API_BASE + path, params=params,
                                headers={"X-API-Key": key}, timeout=(10, 90))
    except requests.Timeout:
        raise ApiError("timeout", "L'API met trop de temps à répondre.", 60) from None
    except requests.exceptions.SSLError:
        raise ApiError("ssl", "Connexion sécurisée refusée. Vérifiez l'heure de l'ordinateur et "
                       "l'antivirus.", 300) from None
    except requests.RequestException:
        raise ApiError("network", "API injoignable. Vérifiez votre connexion Internet.", 60) from None

    _read_quota(response)
    status = response.status_code
    wait = _header_int(response, "Retry-After")
    if status == 200:
        try:
            return response.json()
        except ValueError:
            raise ApiError("bad_json", "L'API a renvoyé une réponse illisible.", 120) from None
    if status in (401, 403):
        raise ApiError("bad_key", "Clé API refusée. Vérifiez-la dans le fichier .env.", 60)
    if status == 429:
        if _error_code(response).startswith("daily"):
            raise ApiError("quota", "Quota gratuit du jour épuisé. Reprise automatique à minuit UTC.",
                           wait or 3600)
        raise ApiError("rate", "Trop de demandes rapprochées. Nouvel essai automatique.", wait or 30)
    if status == 404:
        raise ApiError("not_found", "Donnée introuvable dans l'API.", 300)
    raise ApiError("server", f"L'API rencontre un problème (code {status}).", wait or 120)


def odds():
    """Cotes « vainqueur du match » de tous les matchs, tous bookmakers, en un seul appel."""
    return get("/v1/sports/tennis/odds", markets="h2h")


def events():
    return get("/v1/sports/tennis/events")


def scores():
    return get("/v1/sports/tennis/scores", days_from=2)


def event_markets(event_id):
    return get(f"/v1/sports/tennis/events/{event_id}/odds", period="all", line_type="main,alternate",
               markets="h2h,spreads,totals,total_sets,set_spread")

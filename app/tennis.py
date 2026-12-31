"""Règles métier : conversion des cotes, moyenne, probabilités, compétitions et surfaces."""
import re
import unicodedata
from functools import lru_cache
from statistics import median

# --- Cotes ------------------------------------------------------------------

# Jeux de pronostics à gains fixes : leurs prix ne sont pas des cotes de match.
PICKEM = {"prizepicks", "underdog", "sleeper", "dabble", "parlayplay", "pick6", "draftkings_pick6"}

# Somme des probabilités brutes acceptée dans la moyenne. Au-delà, le marché est vide ou aberrant.
MARGIN_MIN, MARGIN_MAX = 0.93, 1.25


def to_decimal(outcome):
    """Cote décimale d'une issue, ou None. L'API donne des cotes américaines (+150, -200)."""
    exact = outcome.get("price_decimal")
    if isinstance(exact, (int, float)) and exact > 1:
        return round(float(exact), 3)
    price = outcome.get("price")
    if not isinstance(price, (int, float)) or abs(price) < 100:
        return None
    return round(1 + (price / 100 if price > 0 else 100 / -price), 3)


def side_of(outcome, event):
    side = outcome.get("side")
    if side in ("home", "away"):
        return side
    if outcome.get("name") == event["home_team"]:
        return "home"
    if outcome.get("name") == event["away_team"]:
        return "away"
    return None


def match_winner(event, bookmaker):
    """Les deux cotes « vainqueur » d'un bookmaker, ou None s'il en manque une."""
    best = None
    for market in bookmaker.get("markets") or []:
        if market.get("key") != "h2h" or market.get("period"):
            continue
        prices = {}
        for outcome in market.get("outcomes") or []:
            side, price = side_of(outcome, event), to_decimal(outcome)
            if side and price:
                prices[side] = price
        if len(prices) == 2:
            row = {**prices, "time": market.get("last_update") or "",
                   "suspended": bool(market.get("suspended_at"))}
            # Un bookmaker peut renvoyer deux fois le marché : la ligne ouverte la plus récente gagne.
            if best is None or (not row["suspended"], row["time"]) > (not best["suspended"], best["time"]):
                best = row
    return best


def margin_ok(home, away):
    return MARGIN_MIN <= 1 / home + 1 / away <= MARGIN_MAX


def average(quotes):
    """Médiane des cotes : une seule cote erronée ne la fausse pas."""
    if not quotes:
        return None
    return round(median(q["home"] for q in quotes), 3), round(median(q["away"] for q in quotes), 3)


def probabilities(home, away):
    """Probabilités implicites en %, marge du bookmaker retirée, et cette marge."""
    if not home or not away:
        return None
    raw_home, raw_away = 1 / home, 1 / away
    total = raw_home + raw_away
    return {"home": round(100 * raw_home / total, 1), "away": round(100 * raw_away / total, 1),
            "raw_home": round(100 * raw_home, 1), "raw_away": round(100 * raw_away, 1),
            "margin": round(100 * (total - 1), 1)}


# --- Résultats ------------------------------------------------------------------

SET_SCORES = [(6, n) for n in range(5)] + [(7, 5), (7, 6)]
SET_SCORES += [(b, a) for a, b in SET_SCORES]


def set_winner(games):
    """Vainqueur d'un set terminé (« home » ou « away »), sinon None."""
    return ("home" if games[0] > games[1] else "away") if tuple(games) in SET_SCORES else None


@lru_cache(maxsize=4000)
def possible_results(total, seen=(), need=2):
    """Toutes les suites de sets donnant ce total de jeux, compte tenu des sets vus en direct.

    Après un match, l'API ne donne que le total de jeux (12-5). On n'en déduit que ce qui est certain.
    """
    found = []

    def play(sets, left, won):
        if max(won) == need:
            if left == (0, 0):
                found.append(tuple(sets))
            return
        i = len(sets)
        for score in SET_SCORES:
            rest = (left[0] - score[0], left[1] - score[1])
            if min(rest) < 0:
                continue
            if i < len(seen):
                done = set_winner(seen[i]) is not None
                if (done and score != seen[i]) or score[0] < seen[i][0] or score[1] < seen[i][1]:
                    continue
            home = score[0] > score[1]
            play(sets + [score], rest, (won[0] + home, won[1] + (not home)))

    play([], total, (0, 0))
    return [sets for sets in found if len(sets) >= len(seen)]


def read_result(total, seen=(), need=2):
    """-> (vainqueur, sets gagnés, détail des sets) ; None pour ce qui n'est pas certain."""
    options = possible_results(tuple(total), tuple(map(tuple, seen)), need)
    if not options and seen:
        options = possible_results(tuple(total), (), need)
    counts = {(sum(a > b for a, b in sets), sum(a < b for a, b in sets)) for sets in options}
    winners = {"home" if a > b else "away" for a, b in counts}
    return (winners.pop() if len(winners) == 1 else None,
            list(counts.pop()) if len(counts) == 1 else None,
            [list(s) for s in options[0]] if len(options) == 1 else None)


SLAMS = re.compile(r"australian open|roland garros|french open|wimbledon|us open", re.I)


# --- Compétitions -------------------------------------------------------------

LEVEL = re.compile(r"\b([MW])\s?-?(15|25|35|40|50|60|75|80|100)\b", re.I)
WOMEN = re.compile(r"\b(women|womens|ladies|femmes|girls)\b|women's|\(w\)", re.I)
MEN = re.compile(r"\b(men|mens|hommes|boys)\b|men's|\(m\)", re.I)


def classify(tier, tour, tournament):
    """-> (catégorie, niveau). Une compétition non reconnue reste visible (« unknown »)."""
    name = tournament or ""
    found = LEVEL.search(name)
    level = (found.group(1) + found.group(2)).upper() if found else None
    kind = tier or {"ATP": "atp", "WTA": "wta", "Challenger": "challenger", "ITF": "itf", "UTR": "utr",
                    "Exhibition": "exhibition", "Team": "team"}.get(tour or "")
    if kind == "wta" and not tier and re.search(r"\b125k?\b", name, re.I):
        kind = "wta125"
    if kind is None and level:
        kind = "itf"
    if kind == "itf":
        if level:
            return ("itf_m" if level[0] == "M" else "itf_w"), level
        if WOMEN.search(name):
            return "itf_w", None
        return ("itf_m" if MEN.search(name) else "itf_x"), None
    if kind in ("atp", "wta", "challenger", "wta125"):
        return kind, None
    if kind == "team":
        return "team", None
    return ("other" if kind in ("utr", "exhibition") else "unknown"), None


# --- Surfaces -----------------------------------------------------------------

SURFACES = ("hard", "clay", "grass", "indoor")

# Mots présents dans le nom du tournoi (certains bookmakers précisent la surface).
SURFACE_WORDS = [
    ("indoor", re.compile(r"\bindoors?\b|\bi\.?\s?hard\b|\bcarpet\b", re.I)),
    ("clay", re.compile(r"\bclay\b|terre battue", re.I)),
    ("grass", re.compile(r"\bgrass\b|\bgazon\b", re.I)),
    ("hard", re.compile(r"\bhard\b", re.I)),
]

# Tournois principaux dont la surface est stable d'une année à l'autre.
MAIN_TOUR = {
    "hard": "australian open|melbourne|brisbane|adelaide|auckland|hobart|hong kong|united cup|doha|dubai|"
            "abu dhabi|delray beach|acapulco|merida|austin|indian wells|miami|washington|toronto|montreal|"
            "cincinnati|winston salem|cleveland|monterrey|us open|chengdu|hangzhou|tokyo|beijing|shanghai|"
            "wuhan|seoul|osaka|guangzhou|ningbo|singapore|guadalajara",
    "clay": "rio de janeiro|buenos aires|santiago|houston|marrakech|bucharest|monte carlo|barcelona|munich|"
            "madrid|rome|roma|hamburg|geneva|strasbourg|rabat|charleston|bogota|roland garros|french open|"
            "bastad|gstaad|umag|kitzbuhel|estoril|iasi|palermo",
    "grass": "wimbledon|halle|queens|queen s club|eastbourne|mallorca|hertogenbosch|nottingham|birmingham|"
             "bad homburg|berlin|newport",
    "indoor": "rotterdam|montpellier|marseille|dallas|linz|stockholm|almaty|brussels|vienna|basel|paris|metz|"
              "atp finals|nitto|turin",
}
# Étapes ITF hebdomadaires jouées toujours sur la même surface.
ITF_VENUES = {"hard": "monastir|sharm el?.?sheikh", "clay": "antalya|santa margherita di pula"}

NOISE = re.compile(r"\b(itf|atp|wta|challenger|world tennis tour|world tennis|men|women|mens|womens|singles|"
                   r"doubles|qualifying|qualification|qualifiers|qualies|quals?|md|wd|125k?|k|presented|by|"
                   r"hard|clay|grass|indoors?|outdoors?|[mw]\s?\d{2,3}|\d+)\b")


def plain(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


# Un même tournoi arrive sous plusieurs noms : « ITF M15 Monastir », « ITF Men - Monastir (TUN) », « ITF Men Tunisia ».
PLACE_ALIAS = {"marrakesh": "Marrakech"}
COUNTRY_VENUE = {"tunisia": "Monastir", "egypt": "Sharm El Sheikh", "turkey": "Antalya", "turkiye": "Antalya"}
SAME_WEEK = 4 * 86400


def place_of(tournament):
    """Nom du lieu, sans circuit, niveau, tableau ni code pays : « ITF Men - Monastir (TUN) » -> « Monastir »."""
    name = re.sub(r"\([A-Z]{3}\)", " ", (tournament or "").replace("\u2019", "'"))
    name = re.sub(r"\b(wom[ae]n|m[ae]n)'s\b", " ", name, flags=re.I)
    name = re.sub(NOISE.pattern, " ", name, flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" -,:/")
    return PLACE_ALIAS.get(plain(name), name)


def itf_stages(rows):
    """Étapes ITF au niveau connu : {(catégorie, lieu): [(début, niveau)]}. rows : (catégorie, niveau, nom, début)."""
    stages = {}
    for category, level, tournament, start in rows:
        if level:
            stages.setdefault((category, plain(place_of(tournament))), []).append((start, level))
    return stages


def tournament_label(tournament, category, level, start, stages):
    """-> (nom unique, niveau). Le niveau absent n'est complété que si la même étape, la même semaine, n'en a qu'un."""
    if not tournament or category in ("other", "unknown"):
        return tournament, level
    if category == "team":
        name = re.split(r"\s+-\s+|\s+(?:wo)?men(?:'s)?\s+(?:singles|doubles)\b", tournament, flags=re.I)[0]
        return (f"{name}, rencontres entre pays" if re.search(r"\bh2h\b", tournament, re.I) else name), None
    place = place_of(tournament)
    if not category.startswith("itf"):
        return place or tournament, None

    def levels(where):
        return {lv for at, lv in stages.get((category, plain(where)), []) if abs(at - start) <= SAME_WEEK}

    venue = COUNTRY_VENUE.get(plain(place))
    if venue and levels(venue):
        place = venue
    if not level and len(levels(place)) == 1:
        level = next(iter(levels(place)))
    return " ".join(filter(None, (level, place))) or tournament, level


@lru_cache(maxsize=20000)
def name_words(name):
    return {w for w in plain(name).split() if len(w) >= 4}


def same_match(a, b):
    """Même affiche écrite autrement : « C. Hemery - Y. Kadiri H. » et « Calvin Hemery - Youssef Kadiri Hassani ».

    -> None, « same » ou « flipped » (joueurs donnés dans l'autre sens).
    """
    if ("/" in a[0]) != ("/" in b[0]):
        return None
    a1, a2, b1, b2 = map(name_words, (*a, *b))
    if a1 & b1 and a2 & b2:
        return "same"
    return "flipped" if a1 & b2 and a2 & b1 else None


def venue_key(tournament, category):
    """Clé stable d'un lieu : « ITF M15 Monastir 45 » et « M15 Monastir Qualifying » -> itf:monastir."""
    place = plain(place_of(tournament))
    if not place:
        return None
    group = "itf" if category.startswith("itf") else category
    return f"{group}:{place}"


def surface_for(tournament, category, chosen):
    """-> (surface, origine). chosen : surfaces choisies par l'utilisateur, prioritaires."""
    if not tournament:
        return None, None
    key = venue_key(tournament, category)
    if key in chosen:
        return chosen[key], "vous"
    for surface, pattern in SURFACE_WORDS:
        if pattern.search(tournament):
            return surface, "nom du tournoi"
    name = plain(tournament)
    if category in ("atp", "wta", "team"):
        if re.search(r"\bstuttgart\b", name):
            return ("grass" if category == "atp" else "clay"), "calendrier habituel"
        table = MAIN_TOUR
    elif category.startswith("itf"):
        table = ITF_VENUES
    else:
        return None, None
    for surface, places in table.items():
        if re.search(rf"\b(?:{places})\b", name):
            return surface, "calendrier habituel"
    return None, None

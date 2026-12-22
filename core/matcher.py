"""Appariement des albums locaux avec la discographie MusicBrainz."""
from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

_THRESHOLD = 72
_YEAR_TOLERANCE = 2  # années acceptées entre un album local et la base


def normalize(text: str) -> str:
    """Minuscules, sans accents ni ponctuation, espaces normalisés."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _year_compatible(local_year: int | None, db_year: int | None) -> bool:
    if local_year is None or db_year is None:
        return True
    return abs(local_year - db_year) <= _YEAR_TOLERANCE


def match_albums(local_albums: list[dict], db_albums: list[dict]) -> tuple[list[dict], list[dict]]:
    """Associe les albums locaux à la discographie.

    :param local_albums: ``[{"title", "year", "rel_path", ...}]``
    :param db_albums: ``[{"title", "year"}]``
    :return: ``(resultat_base, extras)`` où ``resultat_base`` contient pour chaque
             album de la base ``{"title", "year", "present", "matchedLocal"}``
             et ``extras`` les albums locaux absents de la base.
    """
    norm_local = [normalize(a.get("title")) for a in local_albums]
    norm_db = [normalize(a.get("title")) for a in db_albums]

    candidates: list[tuple[int, int, int]] = []
    for i, local in enumerate(local_albums):
        for j, db in enumerate(db_albums):
            if not norm_local[i] or not norm_db[j]:
                continue
            if not _year_compatible(local.get("year"), db.get("year")):
                continue
            score = fuzz.token_set_ratio(norm_local[i], norm_db[j])
            if score < _THRESHOLD:
                continue
            # pénalité si les années sont connues et éloignées
            ly, dy = local.get("year"), db.get("year")
            if ly and dy and abs(ly - dy) == _YEAR_TOLERANCE:
                score -= 8
            candidates.append((int(score), i, j))

    candidates.sort(key=lambda c: (-c[0], c[1], c[2]))

    result = [
        {"title": db["title"], "year": db.get("year"), "present": False, "matchedLocal": None}
        for db in db_albums
    ]
    used_local: set[int] = set()
    used_db: set[int] = set()
    for score, i, j in candidates:
        if i in used_local or j in used_db:
            continue
        used_local.add(i)
        used_db.add(j)
        result[j] = {
            "title": db_albums[j]["title"],
            "year": db_albums[j].get("year"),
            "present": True,
            "matchedLocal": local_albums[i].get("rel_path"),
        }

    extras = [
        {
            "title": a.get("title"),
            "year": a.get("year"),
            "relPath": a.get("rel_path"),
            "source": a.get("source"),
        }
        for i, a in enumerate(local_albums)
        if i not in used_local
    ]
    return result, extras

"""Client MusicBrainz : recherche d'artistes et discographies studio.

- Cache SQLite (TTL 30 jours) pour ne jamais re-télécharger inutilement.
- Throttling global à ~1 requête/seconde (politique MusicBrainz).
- Retries avec backoff sur erreurs réseau et 5xx.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path

import requests

log = logging.getLogger("metalupdate")

BASE_URL = "https://musicbrainz.org/ws/2"
USER_AGENT = "metalupdate/0.1 ( https://github.com/LockedInside/metalupdate )"
CACHE_TTL = 30 * 24 * 60 * 60  # 30 jours

_throttle_lock = threading.Lock()
_last_request_at = 0.0

_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
# Enregistrements live dans MusicBrainz (titres « AAAA-MM-JJ : lieu » / « Live in … ») :
# classés type « Album » mais pas des albums studio — on les exclut des « manquants ».
_LIVE_TITLE = re.compile(r"^\d{4}-\d{2}-\d{2}\s*:|^Live in \w", re.IGNORECASE)


class MusicBrainzError(RuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def default_data_dir() -> Path:
    return Path.home() / ".metalupdate"


def _connect(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(data_dir / "cache.sqlite", timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cache ("
        " key TEXT PRIMARY KEY,"
        " data TEXT NOT NULL,"
        " ts INTEGER NOT NULL)"
    )
    return conn


def _throttled_get(url: str, params: dict, retries: int = 3) -> dict:
    """GET JSON avec limitation de débit et retry bref sur 5xx / réseau.

    Les retries sont volontairement courts : si MusicBrainz est saturé
    (503) pendant une période, c'est le circuit d'arrêt du scan (app.py)
    qui doit produire une erreur claire — pas des dizaines de minutes
    d'attente par artiste.
    """
    global _last_request_at
    last_error = "inconnu"
    for attempt in range(retries):
        with _throttle_lock:
            wait = 1.05 - (time.time() - _last_request_at)
            if wait > 0:
                time.sleep(wait)
            _last_request_at = time.time()
        try:
            resp = requests.get(
                url,
                params=params,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=20,
            )
        except requests.RequestException as exc:
            last_error = f"réseau : {exc}"
            log.warning(
                "MusicBrainz — %s (tentative %d/%d)", last_error, attempt + 1, retries
            )
            time.sleep(min(2.0 ** (attempt + 1), 10))
            continue
        if resp.status_code == 200:
            try:
                return resp.json()
            except ValueError:
                raise MusicBrainzError("réponse non-JSON de MusicBrainz") from None
        if 500 <= resp.status_code < 600:
            last_error = f"HTTP {resp.status_code}"
            log.warning(
                "MusicBrainz — %s (tentative %d/%d)", last_error, attempt + 1, retries
            )
            time.sleep(min(2.0 ** (attempt + 1), 10))
            continue
        raise MusicBrainzError(
            f"MusicBrainz a répondu {resp.status_code} : {resp.text[:200]}"
        )
    raise MusicBrainzError(
        f"MusicBrainz inaccessible après {retries} tentatives ({last_error})"
    )


def check_health(timeout: float = 20.0) -> dict:
    """Vérification rapide de l'état de MusicBrainz (1 tentative, sans retry ni cache).

    Sert de « pré-vol » avant le scan : on sait si MusicBrainz répond
    (et en combien de temps), est saturé (503) ou injoignable (réseau),
    AVANT de lancer la comparaison.
    Pas de retries ici : c'est une sonde d'état, pas un téléchargement.
    Le timeout est volontairement le même que celui du scan (20 s) :
    si la sonde réussit en < 20 s, le scan a de bonnes chances de passer.
    """
    global _last_request_at
    with _throttle_lock:
        wait = 1.05 - (time.time() - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.time()
    t0 = time.time()
    try:
        resp = requests.get(
            f"{BASE_URL}/artist",
            params={"query": "Metallica", "limit": 1},
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        latency_ms = int((time.time() - t0) * 1000)
        log.warning(
            "MusicBrainz pré-vol — injoignable (%s) en %d ms",
            type(exc).__name__,
            latency_ms,
        )
        return {
            "status": "down",
            "latency_ms": latency_ms,
            "http_status": None,
            "message": (
                "MusicBrainz est injoignable (problème réseau). "
                "Vérifiez votre connexion ou réessayez dans quelques minutes."
            ),
        }
    latency_ms = int((time.time() - t0) * 1000)
    if resp.status_code == 200:
        return {
            "status": "ok",
            "latency_ms": latency_ms,
            "http_status": 200,
            "message": f"MusicBrainz répond (en {latency_ms} ms). Prêt pour la comparaison.",
        }
    message = (
        "MusicBrainz est saturé"
        if resp.status_code in (502, 503, 504)
        else "MusicBrainz répond de façon inattendue"
    )
    log.warning(
        "MusicBrainz pré-vol — HTTP %d en %d ms", resp.status_code, latency_ms
    )
    return {
        "status": "busy",
        "latency_ms": latency_ms,
        "http_status": resp.status_code,
        "message": (
            f"{message} (HTTP {resp.status_code}). "
            "Le scan risque d'être interrompu — réessayez dans quelques minutes."
        ),
    }


def _cache_get(conn: sqlite3.Connection, key: str):
    row = conn.execute("SELECT data, ts FROM cache WHERE key = ?", (key,)).fetchone()
    if row and time.time() - row[1] < CACHE_TTL:
        try:
            return json.loads(row[0])
        except json.JSONDecodeError:
            return None
    return None


def _cache_put(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO cache (key, data, ts) VALUES (?, ?, ?)",
        (key, json.dumps(value, ensure_ascii=False), int(time.time())),
    )
    conn.commit()


def _parse_year(value: str | None) -> int | None:
    if not value:
        return None
    m = _YEAR.search(value)
    return int(m.group(1)) if m else None


def search_artists(name: str, limit: int = 10, data_dir: Path | None = None) -> list[dict]:
    """Recherche d'artistes dans MusicBrainz (résultat paginé, le plus pertinent d'abord)."""
    name = name.strip()
    if not name:
        return []
    data_dir = data_dir or default_data_dir()
    key = f"artist-search:{name.lower()}"
    conn = _connect(data_dir)
    try:
        cached = _cache_get(conn, key)
        if cached is not None:
            return cached
        data = _throttled_get(f"{BASE_URL}/artist", {"query": name, "limit": limit})
        artists = [
            {
                "mbid": a.get("id"),
                "name": (a.get("name") or "").strip(),
                "type": a.get("type") or "",
                "country": a.get("country") or "",
                "disambiguation": a.get("disambiguation") or "",
                "score": a.get("score") or 0,
            }
            for a in data.get("artists", [])
            if a.get("id")
        ]
        _cache_put(conn, key, artists)
        return artists
    finally:
        conn.close()


def get_artist(mbid: str, data_dir: Path | None = None) -> dict:
    """Détails d'un artiste (nom, pays, description, genres)."""
    data_dir = data_dir or default_data_dir()
    key = f"artist:{mbid}"
    conn = _connect(data_dir)
    try:
        cached = _cache_get(conn, key)
        if cached is not None:
            return cached
        data = _throttled_get(f"{BASE_URL}/artist/{mbid}", {})
        artist = {
            "mbid": data.get("id", mbid),
            "name": (data.get("name") or "").strip(),
            "type": data.get("type") or "",
            "country": data.get("country") or "",
            "disambiguation": (data.get("disambiguation") or "").strip(),
            "genres": sorted(
                {g.get("name") for g in data.get("genres", []) if g.get("name")}
            ),
        }
        _cache_put(conn, key, artist)
        return artist
    finally:
        conn.close()


def get_albums(mbid: str, data_dir: Path | None = None) -> list[dict]:
    """Tous les albums studio (release-group type « Album ») d'un artiste, triés par année."""
    data_dir = data_dir or default_data_dir()
    key = f"albums:{mbid}"
    conn = _connect(data_dir)
    try:
        cached = _cache_get(conn, key)
        if cached is not None:
            return cached

        page_size = 100
        offset = 0
        albums: list[dict] = []
        while True:
            data = _throttled_get(
                f"{BASE_URL}/release-group",
                {
                    "artist": mbid,
                    "type": "album",  # majuscule => 400 "not a recognized type"
                    "limit": page_size,
                    "offset": offset,
                },
            )
            groups = data.get("release-groups", [])
            for group in groups:
                title = (group.get("title") or "").strip()
                if not title or _LIVE_TITLE.match(title):
                    continue
                year = _parse_year(group.get("first-release-date")) or _parse_year(
                    group.get("date")
                )
                albums.append({"title": title, "year": year})
            offset += page_size
            if not groups:
                break

        # Dé-doublonne (certains titres sont regroupés de façon inattendue) puis trie.
        seen = set()
        unique = []
        for album in albums:
            ident = (album["title"].lower(), album["year"])
            if ident in seen:
                continue
            seen.add(ident)
            unique.append(album)
        unique.sort(key=lambda a: (a["year"] or 9999, a["title"].lower()))
        _cache_put(conn, key, unique)
        return unique
    finally:
        conn.close()

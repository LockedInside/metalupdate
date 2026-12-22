"""Scan du dossier de musique.

Arborescence attendue :
    <racine>/<Artiste>/<Artiste - Année - Album>/...
    <racine>/<Artiste>/<Artiste - Album>/...

Le titre et l'année sont lus en priorité dans ``album.nfo``
(format Jellyfin/Plex) s'il existe, sinon déduits du nom du dossier.
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

_YEAR_IN_TEXT = re.compile(r"\b((?:19|20)\d{2})\b")
_LEADING_YEAR = re.compile(r"^\s*((?:19|20)\d{2})\s*[-–—. :]*\s*(.+)$")

_SKIP_DIRS = {"$recycle.bin", "system volume information"}


@dataclass
class LocalAlbum:
    title: str
    year: int | None
    path: str
    rel_path: str
    source: str = "folder"  # "folder" | "album.nfo"


@dataclass
class LocalArtist:
    name: str
    rel_path: str
    path: str
    albums: list[LocalAlbum] = field(default_factory=list)


def _nfo_tag(text: str, name: str) -> str | None:
    """Extrait la valeur d'une balise XML (tolérant aux nfo imparfaits)."""
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", text, re.S | re.I)
    if not m:
        return None
    value = m.group(1).strip()
    return value or None


def _read_album_nfo(album_dir: Path) -> tuple[str | None, int | None]:
    nfo = album_dir / "album.nfo"
    if not nfo.is_file():
        return None, None
    try:
        text = nfo.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None, None
    title = _nfo_tag(text, "title")
    year = None
    raw_year = _nfo_tag(text, "year")
    if raw_year:
        m = _YEAR_IN_TEXT.search(raw_year)
        if m:
            year = int(m.group(1))
    return title, year


def _parse_folder_name(artist_name: str, folder_name: str) -> tuple[str, int | None]:
    """« Artiste - 1998 - Alternative 4 » -> (« Alternative 4 », 1998)."""
    name = folder_name.strip()
    artist = artist_name.strip()
    if name.lower().startswith(artist.lower()):
        rest = name[len(artist):].lstrip()
        if rest[:1] in {"-", "–", "—"}:
            name = rest[1:].strip()
    m = _LEADING_YEAR.match(name)
    if m:
        return m.group(2).strip(), int(m.group(1))
    return name, None


def _normalize_exclusion(e: str) -> str:
    """« Anathema / Album » == « Anathema/Album », insensible à la casse."""
    e = re.sub(r"\s*/\s*", "/", str(e).strip().replace("\\", "/"))
    return e.strip("/").lower()


def _is_excluded(rel_posix: str, exclusions: set[str]) -> bool:
    rel = rel_posix.lower()
    return any(rel == e or rel.startswith(e + "/") for e in exclusions)


def scan_folder(root: str | Path, exclusions: list[str] | None = None) -> list[LocalArtist]:
    """Parcourt ``root`` et renvoie la liste des artistes et albums locaux."""
    # Pas de resolve() : sur Windows il convertirait un lecteur mappé
    # (M:\Musique) en chemin réseau UNC dans tous les chemins renvoyés.
    root = Path(os.path.normpath(str(root).strip().strip('"')))
    exclusions = {
        _normalize_exclusion(e) for e in (exclusions or []) if str(e).strip()
    }
    artists: list[LocalArtist] = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return artists

    for entry in entries:
        if not entry.is_dir() or entry.name.startswith(".") or entry.name.lower() in _SKIP_DIRS:
            continue
        rel_artist = entry.relative_to(root).as_posix()
        if _is_excluded(rel_artist, exclusions):
            continue
        artist = LocalArtist(name=entry.name, rel_path=rel_artist, path=str(entry))

        try:
            albums = sorted(entry.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            albums = []
        for album_dir in albums:
            if not album_dir.is_dir() or album_dir.name.startswith("."):
                continue
            rel_album = Path(rel_artist) / album_dir.name
            rel_album = rel_album.as_posix()
            if _is_excluded(rel_album, exclusions):
                continue

            nfo_title, nfo_year = _read_album_nfo(album_dir)
            folder_title, folder_year = _parse_folder_name(entry.name, album_dir.name)
            title = nfo_title or folder_title
            year = nfo_year if nfo_year is not None else folder_year
            artist.albums.append(
                LocalAlbum(
                    title=title,
                    year=year,
                    path=str(album_dir),
                    rel_path=rel_album,
                    source="album.nfo" if nfo_title else "folder",
                )
            )

        if artist.albums:
            artists.append(artist)
    return artists


def local_artists_to_dict(artists: list[LocalArtist]) -> list[dict]:
    return [asdict(a) for a in artists]

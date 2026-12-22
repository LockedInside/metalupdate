"""Réglages persistés : dossier scanné, exclusions, alias artiste → MusicBrainz.

Tout est stocké dans ``~/.metalupdate`` (``settings.json``, ``aliases.json``
et ``cache.sqlite``).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

_NET_USE_CACHE: tuple[float, list[tuple[str, str]]] | None = None


def default_data_dir() -> Path:
    return Path.home() / ".metalupdate"


def _mapped_drives() -> list[tuple[str, str]]:
    """Lecteurs mappés d'après ``net use`` : [(lettre, partage réseau)].

    Cache de 60 s ; liste vide hors Windows ou si la commande échoue.
    """
    global _NET_USE_CACHE
    if os.name != "nt":
        return []
    now = time.time()
    if _NET_USE_CACHE and now - _NET_USE_CACHE[0] < 60:
        return _NET_USE_CACHE[1]
    pairs: list[tuple[str, str]] = []
    try:
        # ``net use`` s'écrit dans la page de code locale (cp850 en français,
        # pas cp1252) : on decode avec erreurs ignorées, les lettres et les
        # chemins réseau sont de l'ASCII pur de toute façon.
        raw = subprocess.run(
            ["net", "use"], capture_output=True, timeout=5
        ).stdout or b""
        out = raw.decode("cp1252", errors="replace")
        for line in out.splitlines():
            parts = line.split()
            if (
                len(parts) >= 3
                and re.fullmatch(r"[A-Za-z]:", parts[1])
                and parts[2].startswith("\\\\")
            ):
                pairs.append((parts[1].upper(), parts[2].rstrip("\\")))
    except (OSError, subprocess.SubprocessError):
        pass
    _NET_USE_CACHE = (now, pairs)
    return pairs


def normalize_root(path: str | None) -> str | None:
    """Met le chemin racine sous sa forme la plus lisible.

    Pas de ``Path.resolve()`` : sur Windows il convertirait un lecteur mappé
    (``M:\\Musique``) en chemin réseau (``\\\\serveur\\partage\\Musique``).
    Inversement, un chemin réseau couvert par un lecteur mappé est ramené
    à la lettre (``M:\\Musique`` plutôt que ``\\\\192.168.1.99\\Medias\\Musique``).
    """
    if not path or not str(path).strip():
        return path
    p = os.path.normpath(os.path.expanduser(str(path).strip().strip('"')))
    if os.name == "nt" and p.lower().startswith("\\\\"):
        for letter, remote in _mapped_drives():
            rp = remote.lower()
            if p.lower() == rp:
                return letter
            if p.lower().startswith(rp + "\\"):
                return letter + p[len(remote):]
    return p


def _settings_path(data_dir: Path | None = None) -> Path:
    return (data_dir or default_data_dir()) / "settings.json"


def _aliases_path(data_dir: Path | None = None) -> Path:
    return (data_dir or default_data_dir()) / "aliases.json"


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")


def load(data_dir: Path | None = None) -> dict:
    data = _load_json(_settings_path(data_dir), {})
    data.setdefault("root", None)
    data.setdefault("exclusions", [])
    if data.get("root"):
        data["root"] = normalize_root(data["root"])
    return data


def save(settings: dict, data_dir: Path | None = None) -> None:
    data = {
        "root": normalize_root(settings.get("root")),
        "exclusions": list(settings.get("exclusions") or []),
    }
    _write_json(_settings_path(data_dir), data)


def get_alias(root: str | None, artist: str, data_dir: Path | None = None) -> str | None:
    aliases = _load_json(_aliases_path(data_dir), {})
    key = f"{(root or '').strip().lower()}|{(artist or '').strip().lower()}"
    value = aliases.get(key)
    return value if isinstance(value, str) and value else None


def set_alias(root: str | None, artist: str, mbid: str, data_dir: Path | None = None) -> None:
    path = _aliases_path(data_dir)
    aliases = _load_json(path, {})
    key = f"{(root or '').strip().lower()}|{(artist or '').strip().lower()}"
    aliases[key] = mbid
    _write_json(path, aliases)

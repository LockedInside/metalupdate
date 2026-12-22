"""Réglages persistés : dossier scanné, exclusions, alias artiste → MusicBrainz.

Tout est stocké dans ``~/.metalupdate`` (``settings.json``, ``aliases.json``
et ``cache.sqlite``).
"""
from __future__ import annotations

import json
from pathlib import Path


def default_data_dir() -> Path:
    return Path.home() / ".metalupdate"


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
    return data


def save(settings: dict, data_dir: Path | None = None) -> None:
    data = {"root": settings.get("root"), "exclusions": list(settings.get("exclusions") or [])}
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

"""MetalUpdate — application Flask.

Compare une collection de musique locale avec la base MusicBrainz et
affiche, par artiste, les albums trouvés et manquants.

Lancement :
    python app.py          (puis le navigateur s'ouvre sur http://127.0.0.1:8321)

Le dossier scanné, les exclusions et les alias artiste → MusicBrainz
sont mémorisés dans ``~/.metalupdate``.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser
from dataclasses import asdict
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

from core import matcher, musicdb, scanner, settings

FROZEN = getattr(sys, "frozen", False)
_BASE = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent
WEB_DIR = _BASE / "web"
DATA_DIR = settings.default_data_dir()
PORT = int(os.environ.get("METALUPDATE_PORT", "8321"))


# --------------------------------------------------------------------------- #
# Job de comparaison (un seul à la fois, en arrière-plan)
# --------------------------------------------------------------------------- #
class ScanJob:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.status = "running"  # running | done | error
        self.artists: list[dict] = []
        self.current: str | None = None
        self.total = 0
        self.started_at = time.time()
        self.finished_at: float | None = None
        self.error: str | None = None

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "status": self.status,
                "total": self.total,
                "done": len(self.artists),
                "current": self.current,
                "artists": list(self.artists),
                "error": self.error,
                "elapsed": round((self.finished_at or time.time()) - self.started_at, 1),
            }


JOB: ScanJob | None = None


def _local_album_dicts(artist: scanner.LocalArtist) -> list[dict]:
    return [asdict(a) for a in artist.albums]


def _process_artist(artist: scanner.LocalArtist, root: str) -> dict:
    """Résultat complet pour un artiste local (base + matching + statuts)."""
    base: dict = {
        "name": artist.name,
        "relPath": artist.rel_path,
        "localCount": len(artist.albums),
        "status": "ok",  # ok | ambiguous | not-found | empty-db | error
        "mbid": None,
        "dbName": None,
        "dbCountry": None,
        "candidates": [],
        "found": [],
        "missing": [],
        "extras": [],
        "foundCount": 0,
        "missingCount": 0,
        "error": None,
    }
    try:
        mbid = settings.get_alias(root, artist.name)
        candidates: list[dict] = []
        if not mbid:
            candidates = musicdb.search_artists(artist.name, limit=5)
            if candidates:
                mbid = candidates[0]["mbid"]
        if not mbid:
            base["status"] = "not-found"
            return base

        base["mbid"] = mbid
        base["candidates"] = candidates or [{"mbid": mbid, "name": artist.name, "score": 0}]
        db_artist = musicdb.get_artist(mbid)
        base["dbName"] = db_artist.get("name")
        base["dbCountry"] = db_artist.get("country")

        top = candidates[0] if candidates else None
        if (
            top
            and top.get("score")
            and top["score"] < 100
            and (top.get("name") or "").strip().lower() != artist.name.strip().lower()
        ):
            base["status"] = "ambiguous"

        albums = musicdb.get_albums(mbid)
        db_present, extras = matcher.match_albums(_local_album_dicts(artist), albums)
        found = [a for a in db_present if a["present"]]
        missing = [a for a in db_present if not a["present"]]
        base["found"] = found
        base["missing"] = missing
        base["extras"] = extras
        base["foundCount"] = len(found)
        base["missingCount"] = len(missing)
        if base["status"] == "ok" and not albums:
            base["status"] = "empty-db"
    except musicdb.MusicBrainzError as exc:
        base["status"] = "error"
        base["error"] = str(exc)
    return base


def _run_job(job: ScanJob, root: str) -> None:
    try:
        artists = scanner.scan_folder(root, settings.load().get("exclusions"))
    except OSError as exc:
        with job.lock:
            job.status = "error"
            job.error = f"Dossier illisible : {exc}"
            job.finished_at = time.time()
        return
    with job.lock:
        job.total = len(artists)
    for artist in artists:
        with job.lock:
            job.current = artist.name
        result = _process_artist(artist, root)
        with job.lock:
            job.artists.append(result)
    with job.lock:
        job.status = "done"
        job.current = None
        job.finished_at = time.time()


def start_scan(root: str) -> ScanJob:
    global JOB
    job = ScanJob()
    JOB = job
    threading.Thread(target=_run_job, args=(job, root), daemon=True).start()
    return job


# --------------------------------------------------------------------------- #
# Sélecteur de dossier natif (tkinter dans un thread dédié)
# --------------------------------------------------------------------------- #
def _open_native_folder_dialog(start_path: str | None) -> str | None:
    result: list[str] = []

    def run() -> None:
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.update()
            chosen = filedialog.askdirectory(
                initialdir=start_path or os.path.expanduser("~"),
                title="Choisir le dossier de musique",
            )
            if chosen:
                result.append(str(chosen))
            root.destroy()
        except Exception:
            pass

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=180)
    return result[0] if result else None


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
app = Flask(__name__, static_folder=str(WEB_DIR), static_url_path="")


@app.get("/")
def index():
    return send_from_directory(WEB_DIR, "index.html")


@app.get("/api/state")
def api_state():
    s = settings.load()
    return jsonify(
        {
            "root": s.get("root"),
            "exclusions": s.get("exclusions") or [],
            "scan": JOB.snapshot() if JOB else None,
        }
    )


@app.post("/api/root")
def api_set_root():
    path = (request.get_json(silent=True) or {}).get("path", "")
    path = str(path).strip().strip('"')
    if not path or not Path(path).is_dir():
        return jsonify({"error": "Dossier introuvable"}), 400
    resolved = str(Path(path).resolve())
    s = settings.load()
    s["root"] = resolved
    settings.save(s)
    return jsonify({"root": resolved})


@app.post("/api/picker")
def api_picker():
    s = settings.load()
    chosen = _open_native_folder_dialog(s.get("root"))
    if not chosen:
        return jsonify({"path": None})
    return jsonify({"path": str(Path(chosen).resolve())})


@app.post("/api/exclusions")
def api_exclusions():
    data = request.get_json(silent=True) or {}
    exclusions = [
        str(e).strip().replace("\\", "/").strip("/")
        for e in (data.get("exclusions") or [])
    ]
    exclusions = [e for e in exclusions if e]
    s = settings.load()
    s["exclusions"] = exclusions
    settings.save(s)
    return jsonify({"exclusions": exclusions})


@app.post("/api/scan")
def api_scan_start():
    s = settings.load()
    root = s.get("root")
    if not root or not Path(root).is_dir():
        return jsonify({"error": "Aucun dossier de musique défini"}), 400
    start_scan(root)
    return jsonify({"started": True})


@app.get("/api/scan")
def api_scan_status():
    if JOB is None:
        return jsonify({"status": "idle"})
    return jsonify(JOB.snapshot())


@app.post("/api/artist/choose")
def api_artist_choose():
    """Valide le choix d'un artiste MusicBrainz pour un dossier local."""
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    mbid = str(data.get("mbid") or "").strip()
    root = settings.load().get("root")
    if not name or not mbid:
        return jsonify({"error": "name et mbid requis"}), 400
    settings.set_alias(root, name, mbid)
    artists = scanner.scan_folder(root, settings.load().get("exclusions"))
    for artist in artists:
        if artist.name == name:
            return jsonify(_process_artist(artist, root))
    return jsonify({"error": "Artiste local introuvable"}), 404


@app.post("/api/artist/search")
def api_artist_search():
    """Recherche d'artistes MusicBrainz (flux « nom non reconnu »)."""
    query = str((request.get_json(silent=True) or {}).get("query") or "").strip()
    if not query:
        return jsonify({"error": "query requis"}), 400
    try:
        return jsonify({"artists": musicdb.search_artists(query, limit=8)})
    except musicdb.MusicBrainzError as exc:
        return jsonify({"error": str(exc)}), 502


# --------------------------------------------------------------------------- #
def main() -> None:
    if os.environ.get("METALUPDATE_NO_BROWSER") != "1":
        threading.Timer(
            1.2, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")
        ).start()
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()

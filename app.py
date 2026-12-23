"""MetalUpdate — application Flask.

Compare une collection de musique locale avec la base MusicBrainz et
affiche, par artiste, les albums trouvés et manquants.

Lancement :
    python app.py          (puis le navigateur s'ouvre sur http://127.0.0.1:8321)

Le dossier scanné, les exclusions et les alias artiste → MusicBrainz
sont mémorisés dans ``~/.metalupdate``.
"""
from __future__ import annotations

import json
import logging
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

VERSION = "0.6"


def _setup_logging() -> None:
    """Journal d'activité dans ``~/.metalupdate/metalupdate.log`` (et console)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not root.handlers:
        fh = logging.FileHandler(DATA_DIR / "metalupdate.log", encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    logging.getLogger("werkzeug").setLevel(logging.INFO)


log = logging.getLogger("metalupdate")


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


def _fail_job(job: ScanJob, message: str) -> None:
    with job.lock:
        job.status = "error"
        job.error = message
        job.current = None
        job.finished_at = time.time()


# Circuit d'arrêt : MusicBrainz saturé (503) ou injoignable.
# Au-delà de ce nombre d'artistes consécutifs en erreur réseau, le scan
# s'arrête avec un message clair — au lieu de gaspiller des heures
# de retries sur 180 artistes.
MAX_CONSECUTIVE_MB_ERRORS = 3
_MB_STATUS_ERRORS = {"inaccessible", "http", "réseau", "503", "502", "504", "busy"}


def _is_mb_outage_error(result: dict) -> bool:
    """Vrai si l'échec de l'artiste ressemble à une panne MusicBrainz
    (503/502/réseau), et non à un artiste introuvable ou ambigu."""
    if result.get("status") != "error":
        return False
    msg = (result.get("error") or "").lower()
    return any(marker in msg for marker in _MB_STATUS_ERRORS)


def _run_job_inner(job: ScanJob, root: str) -> None:
    try:
        artists = scanner.scan_folder(root, settings.load().get("exclusions"))
    except OSError as exc:
        _fail_job(job, f"Dossier illisible : {exc}")
        return
    with job.lock:
        job.total = len(artists)
    consecutive_mb_errors = 0
    for artist in artists:
        with job.lock:
            job.current = artist.name
        log.info("scan : artiste « %s »", artist.name)
        result = _process_artist(artist, root)
        with job.lock:
            job.artists.append(result)
        if _is_mb_outage_error(result):
            consecutive_mb_errors += 1
            log.warning(
                "panne MusicBrainz — artiste « %s » : %s (%d erreur(s) consécutive(s))",
                artist.name, result.get("error"), consecutive_mb_errors,
            )
            if consecutive_mb_errors >= MAX_CONSECUTIVE_MB_ERRORS:
                last_err = (result.get("error") or "erreur inconnue")[:120]
                _fail_job(
                    job,
                    f"MusicBrainz est inaccessible ou saturé ({last_err}). "
                    f"Le scan a été arrêté après {consecutive_mb_errors} "
                    "artistes consécutifs en erreur. Réessayez dans quelques "
                    "minutes — les artistes déjà téléchargés sont en cache "
                    "et seront instantanés.",
                )
                log.error(
                    "scan arrêté (circuit d'arrêt) : %d erreurs MusicBrainz consécutives",
                    consecutive_mb_errors,
                )
                return
        else:
            consecutive_mb_errors = 0
    with job.lock:
        job.status = "done"
        job.current = None
        job.finished_at = time.time()
    log.info("scan terminé : %d artiste(s)", len(job.artists))


def _save_last_scan(job: ScanJob, root: str) -> None:
    """Persiste les derniers résultats (scan terminé ou arrêté) dans
    ``~/.metalupdate/last_scan.json`` : à la réouverture, la page les
    redonne sans repartir une comparaison complète."""
    snap = job.snapshot()
    payload = {
        "saved_at": time.time(),
        "root": root,
        "status": snap["status"],
        "error": snap.get("error"),
        "total": snap["total"],
        "elapsed": snap.get("elapsed"),
        "artists": snap["artists"],
    }
    path = DATA_DIR / "last_scan.json"
    tmp = path.with_name("last_scan.json.tmp")
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        tmp.replace(path)
        log.info(
            "derniers résultats enregistrés (%d artiste(s), statut=%s)",
            len(snap["artists"]), snap["status"],
        )
    except OSError:
        log.exception("impossible d'enregistrer les derniers résultats")


def _run_job(job: ScanJob, root: str) -> None:
    log.info("scan démarré (dossier=%s)", root)
    try:
        _run_job_inner(job, root)
    except Exception:
        log.exception("erreur inattendue pendant le scan")
        _fail_job(job, "Erreur inattendue pendant le scan (détails dans metalupdate.log)")
    _save_last_scan(job, root)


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


@app.after_request
def _no_cache_local_assets(resp):
    """L'app tourne en local : aucun cache navigateur, pour qu'un build
    récent soit toujours servi (un app.js ancien en cache provoquait des
    comportements fantômes — scans qui « ne font rien »). Flask pose déjà
    « no-cache » sur les fichiers statiques : on remplace par « no-store »."""
    resp.headers["Cache-Control"] = "no-store, must-revalidate"
    return resp


@app.get("/")
def index():
    return send_from_directory(WEB_DIR, "index.html")


@app.get("/api/state")
def api_state():
    s = settings.load()
    return jsonify(
        {
            "version": VERSION,
            "pid": os.getpid(),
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
    # Pas de resolve() : sur Windows il convertirait un lecteur mappé
    # (M:\Musique) en chemin réseau UNC. On garde la forme saisie,
    # et un UNC couvert par un lecteur mappé est ramené à la lettre.
    root = settings.normalize_root(path)
    s = settings.load()
    s["root"] = root
    settings.save(s)
    return jsonify({"root": root})


@app.post("/api/picker")
def api_picker():
    s = settings.load()
    chosen = _open_native_folder_dialog(s.get("root"))
    if not chosen:
        return jsonify({"path": None})
    return jsonify({"path": settings.normalize_root(chosen)})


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
    # Un scan tourne déjà (autre onglet, double clic) : on ne le relance pas.
    if JOB is not None and JOB.snapshot()["status"] == "running":
        return jsonify({"started": False, "scan": JOB.snapshot()})
    job = start_scan(root)
    return jsonify({"started": True, "scan": job.snapshot()})


@app.get("/api/scan")
def api_scan_status():
    if JOB is None:
        return jsonify({"status": "idle"})
    return jsonify(JOB.snapshot())


@app.get("/api/health")
def api_health():
    """Pré-vol : état de MusicBrainz (ok | busy | down), sans lancer de scan."""
    return jsonify(musicdb.check_health())


@app.get("/api/last_scan")
def api_last_scan():
    """Derniers résultats enregistrés (terminés ou arrêtés), pour les
    redonner à l'ouverture sans repartir une comparaison. ``{}`` s'il
    n'y en a pas encore."""
    path = DATA_DIR / "last_scan.json"
    try:
        with open(path, encoding="utf-8") as fh:
            return jsonify(json.load(fh))
    except (OSError, json.JSONDecodeError):
        return jsonify({})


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


def _port_in_use(host: str, port: int) -> bool:
    """Vrai si un serveur répond déjà sur ``host:port``.

    On utilise un *connect* (et non un *bind*) : sur Windows le serveur
    Flask active ``SO_REUSEADDR``, ce qui autorise plusieurs sockets à se
    lier au même port — un second bind « réussirait » alors qu'un serveur
    est déjà en cours. Un connect, lui, ne passe que si quelqu'un écoute.
    """
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        try:
            s.connect((host, port))
            return True
        except OSError:
            return False


def _open_browser() -> None:
    if os.environ.get("METALUPDATE_NO_BROWSER") == "1":
        return
    threading.Timer(
        1.0, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")
    ).start()


# --------------------------------------------------------------------------- #
def main() -> None:
    _setup_logging()
    log.info(
        "démarrage — version=%s pid=%s port=%s frozen=%s root=%s",
        VERSION, os.getpid(), PORT, FROZEN, settings.load().get("root"),
    )

    # Cas fréquent : on double-clique l'exécutable alors qu'une instance est
    # déjà en cours (fenêtre ouverte, ou orpheline qui tient encore le port).
    # Comme Windows autorise le double-bind (SO_REUSEADDR), la 2ᵉ instance
    # s'allumerait silencieusement et répondrait à côté de la 1ʳᵉ — c'est la
    # source du « POST vu par une instance, GET vu par l'autre ». On détecte
    # donc un serveur déjà actif et on le laisse faire : on ouvre le
    # navigateur sur l'instance existante, puis on quitte proprement.
    if _port_in_use("127.0.0.1", PORT):
        message = (
            f"MetalUpdate est déjà en cours sur le port {PORT}.\n"
            "La fenêtre existante a été ouverte. Cette instance se ferme.\n"
            "(Si la page ne répond pas, cherche « MetalUpdate.exe » dans le "
            "Gestionnaire des tâches, termine-le, puis relance.)\n"
        )
        log.info("instance déjà en cours sur %s — on ouvre le navigateur et on quitte", PORT)
        print(message)
        _open_browser()
        try:
            input("Appuie sur Entrée pour quitter…")
        except EOFError:
            pass
        return

    _open_browser()
    try:
        app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
    except OSError as exc:
        # Concurrence de dernière minute (deux lancements quasi simultanés).
        message = (
            f"ERREUR : démarrage impossible — {exc}\n"
            f"Le port {PORT} vient d'être pris par une autre instance de "
            "MetalUpdate.\n"
            "Une fenêtre s'est peut-être ouverte : si ce n'est pas le cas, "
            "relance l'application.\n"
        )
        log.error("démarrage impossible : %s", exc)
        print(message, file=sys.stderr)
        try:
            input("Appuie sur Entrée pour quitter…")
        except EOFError:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()

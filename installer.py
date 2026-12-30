"""Setup: everything the app can use but does not contain - is it there, where is it, download it, or use another place.

One job at a time downloads a list of items one after the other; one failure does not stop the rest. Shortcut icons
(desktop, Start menu, app folder) are made by make_shortcut.bat. Downloads come only from the projects' own pages."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
import zipfile
from pathlib import Path

import anki
import audio_tools
import dictionary
import exporter
import settings
import storage
import transcribe

HERE = Path(__file__).resolve().parent
WIN = sys.platform.startswith("win")
ORDER = ("ffmpeg", "whisper", "ytdlp", "model", "nllb", "font")          # whisper before the models: it downloads them
NEEDED = ("ffmpeg", "whisper", "ytdlp", "model")                         # the first start offers these
FFMPEG_API = "https://api.github.com/repos/GyanD/codexffmpeg/releases/latest"
FONT_URL = "https://raw.githubusercontent.com/rastikerdar/vazirmatn/v33.003/fonts/ttf/"
FONT_SHA = {"Vazirmatn-Regular.ttf": "b69fd4c680b8f3f225feabcc655a2c585d97627b8f5f5c0f9985e894069f3a56",
            "Vazirmatn-Bold.ttf": "f635fdbea28f265de395ba83b4b1570dcf2f58d13c65469e61903b1c2d2ae723"}
_LOCK = threading.Lock()
_RUN = {"job": ""}


# ---------------------------------------------------------------- what is there
def _ffmpeg_version(path: str) -> str:
    try:
        code, out = transcribe._run([path, "-version"], 15)
        m = re.search(r"ffmpeg version (\S+)", out)
        return m.group(1) if code == 0 and m else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def running() -> str:
    job = exporter.JOBS.get(_RUN["job"])
    return _RUN["job"] if job and not job["finished"] else ""


def status(fresh=False) -> dict:
    st = transcribe.status(fresh)
    ff = audio_tools.find_ffmpeg()
    py = next((p for p in st["pythons"] if p["whisper"]), None)
    cmd = transcribe._ytdlp_cmd() if st["ytdlp"] else None
    fonts = anki.find_fonts()
    get = settings.load().get

    def item(id_, name, what, ok, detail, size, path="", kind="folder", hint="", can=True):
        return {"id": id_, "name": name, "what": what, "ok": bool(ok), "detail": detail, "size": size, "path": path or "",
                "kind": kind, "hint": hint, "can": can, "needed": id_ in NEEDED}
    items = [
        item("ffmpeg", "ffmpeg", "cuts and converts the sound", ff, f"{_ffmpeg_version(ff)} · {ff}" if ff else "", "120 MB",
             get("ffmpeg_path"), "program", "The ffmpeg program, or its folder", WIN),
        item("whisper", "faster-whisper", "writes subtitles, checks your words", py,
             f"{py['whisper']} · Python {py['version']} · {py['path']}" if py else "", "150 MB",
             get("python_path"), "program", "The Python that has (or gets) faster-whisper"),
        item("ytdlp", "yt-dlp", "downloads from links", cmd, f"{st['ytdlp_version']} · {cmd[0]}" if cmd else "",
             "3 MB", get("ytdlp_path"), "program", "The yt-dlp program"),
        item("model", "Speech model", "what listens: a Whisper model, or TinyASR", st["cached"], ", ".join(st["cached"]), "480 MB",
             get("models_folder"), "folder", st["models_folder"] or "Hugging Face cache"),
        item("nllb", "Translation model", "translates subtitles offline (NLLB-200, not for commercial use)", st["nllb"]["cached"],
             (get("nllb_path") or "Hugging Face cache") if st["nllb"]["cached"] else "", "620 MB", get("nllb_path"), "folder", "Hugging Face cache"),
        item("font", "Vazirmatn font", "nicer Persian text on the cards", fonts, str(next(iter(fonts.values())).parent) if fonts else "",
             "250 KB", get("font_folder"), "folder", "Folder with Vazirmatn-Regular.ttf"),
    ]
    missing = any(not i["ok"] and i["needed"] for i in items)
    base = transcribe.models_folder() or str(transcribe.hub_folder())
    try:
        free = shutil.disk_usage(base).free
    except OSError:
        free = 0
    kind = "chosen by you" if get("models_folder") else "shared with Sentence Lab" if transcribe.models_folder() else "the cache of Hugging Face"
    return {"items": items, "folder": {"path": base, "kind": kind, "free": free}, "models": st["models"], "cached": st["cached"], "job": running(), "windows": WIN,
            "first": missing and not get("setup_seen"), "shortcuts": shortcuts()}


# ---------------------------------------------------------------- use another place
def set_path(id_: str, path: str) -> None:
    """Remember where an item is; empty = find it automatically. ValueError when it is not there."""
    path = path.strip().strip('"')
    p = Path(path).expanduser() if path else None
    if id_ == "model":
        return transcribe.set_models_folder(path)
    if id_ == "dict":
        dictionary.set_folder(path)
        return None
    if id_ not in ("ffmpeg", "whisper", "ytdlp", "nllb", "font"):
        raise ValueError("Unknown item.")
    if p and not p.exists():
        raise ValueError("This path does not exist.")
    exe = ".exe" if WIN else ""
    if p and id_ in ("ffmpeg", "ytdlp") and p.is_dir():
        name = ("ffmpeg" if id_ == "ffmpeg" else "yt-dlp") + exe
        p = next((d / name for d in (p, p / "bin") if (d / name).is_file()), None)
        if not p:
            raise ValueError("There is no %s in this folder." % name)
    if p and id_ == "ffmpeg" and not _ffmpeg_version(str(p)):
        raise ValueError("This is not a working ffmpeg.")
    if p and id_ == "ytdlp" and not transcribe.ytdlp_version([str(p)]):
        raise ValueError("This is not a working yt-dlp.")
    if p and id_ == "whisper":
        if p.is_dir():
            p = p / ("python" + exe)
        if not p.is_file() or transcribe.probe_python(str(p), True)["version"] == "?":
            raise ValueError("This is not a working Python.")
    if p and id_ == "nllb" and not transcribe.is_nllb(p):
        raise ValueError("There is no translation model in this folder (model.bin and tokenizer.json).")
    if p and id_ == "font" and not any(p.rglob("Vazirmatn-Regular.ttf")):
        raise ValueError("There is no Vazirmatn-Regular.ttf in this folder.")
    key = {"ffmpeg": "ffmpeg_path", "whisper": "python_path", "ytdlp": "ytdlp_path", "nllb": "nllb_path", "font": "font_folder"}[id_]
    settings.put(key, str(p) if p else "")
    if id_ == "ytdlp":
        transcribe._YTDLP.clear()
    return None


# ---------------------------------------------------------------- downloads
def _open(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30)


def _download(job, url: str, dst: Path, sha: str) -> None:
    """To `dst`, only when the checksum is right."""
    part, h, got = dst.with_name(dst.name + ".part"), hashlib.sha256(), 0
    try:
        with _open(url) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            while True:
                if job["cancelled"]:
                    raise RuntimeError("Cancelled.")
                chunk = r.read(262144)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if total:
                    job["part"] = got / total
        if h.hexdigest() != sha.lower():
            raise RuntimeError("The downloaded file is damaged (wrong checksum). Try again.")
        storage.replace(part, dst)
    finally:
        if part.exists():
            part.unlink()


def _get_ffmpeg(job) -> None:
    if not WIN:
        raise RuntimeError("Install it with your system: brew install ffmpeg (Mac) or sudo apt install ffmpeg (Linux).")
    with _open(FFMPEG_API) as r:
        rel = json.loads(r.read().decode("utf-8"))
    a = next((a for a in rel.get("assets", []) if a["name"].endswith("essentials_build.zip")), None)
    if not a or not str(a.get("digest") or "").startswith("sha256:"):
        raise RuntimeError("The ffmpeg download was not found. Get it from ffmpeg.org and choose its place here.")
    z = HERE / "ffmpeg-download.zip"
    try:
        _download(job, a["browser_download_url"], z, a["digest"].split(":", 1)[1])
        with zipfile.ZipFile(z) as f:
            for name in ("ffmpeg.exe", "ffprobe.exe"):
                m = next(n for n in f.namelist() if n.endswith("/bin/" + name))
                part = HERE / (name + ".part")
                with f.open(m) as src, open(part, "wb") as out:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                storage.replace(part, HERE / name)
    finally:
        if z.exists():
            z.unlink()
    if settings.get("ffmpeg_path"):
        settings.put("ffmpeg_path", "")


def _get_font(job) -> None:
    (HERE / "fonts").mkdir(exist_ok=True)
    for name, sha in FONT_SHA.items():
        _download(job, FONT_URL + name, HERE / "fonts" / name, sha)


def install(items, model: str = "small", python: str = "") -> str:
    """Download these items one after the other -> job id. `python` = the one for faster-whisper."""
    todo = [i for i in ORDER if i in items]
    with _LOCK:
        if running():
            raise ValueError("A download is already running.")
        job_id, job = transcribe._new_job("setup")
        _RUN["job"] = job_id
    job.update(items=todo, step="", index=0, part=0, ok=[])

    def python_now():
        have = [p for p in [python] + transcribe.find_pythons() if p]
        return next((p for p in have if transcribe.probe_python(p)["whisper"]), None)

    def one(i):
        if i == "ffmpeg":
            return _get_ffmpeg(job)
        if i == "font":
            return _get_font(job)
        if i in ("whisper", "ytdlp"):
            transcribe.pip_install(job_id, job, i, python or settings.get("python_path") or python_now() or sys.executable)
            if i == "ytdlp" and settings.get("ytdlp_path"):
                settings.put("ytdlp_path", "")               # else the old copy would stay in use
            return None
        py = python_now()
        if not py and not (i == "model" and model == transcribe.TINY):
            raise RuntimeError("needs faster-whisper first.")
        return transcribe.fetch_model(job_id, job, model if i == "model" else "nllb", py)

    names = {"ffmpeg": "ffmpeg", "whisper": "faster-whisper", "ytdlp": "yt-dlp", "model": "the model " + model,
             "nllb": "the translation model", "font": "the Vazirmatn font"}

    def run():
        try:
            for n, i in enumerate(todo):
                if job["cancelled"]:
                    break
                job.update(step=i, index=n, part=0, stage=f"Downloading {names[i]}...")
                try:
                    one(i)
                    job["ok"].append(i)
                except Exception as e:
                    if not job["cancelled"]:
                        why = "no internet connection" if "getaddrinfo" in str(e) or "urlopen error" in str(e) else str(e)
                        job["errors"].append(f"{names[i]}: {why}")
                job["done"] = int((n + 1) / len(todo) * 1000)
            job["stage"] = "Cancelled" if job["cancelled"] else "Not everything could be downloaded" if job["errors"] else "Ready"
        finally:
            job["finished"] = True

    threading.Thread(target=run, daemon=True).start()
    return job_id


# ---------------------------------------------------------------- shortcut icons (Windows)
def _places() -> dict:
    if not WIN:
        return {}
    import ctypes
    out = {"folder": HERE}
    for name, csidl in (("desktop", 0x10), ("menu", 0x02)):          # this user's desktop / Start menu programs
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
            out[name] = Path(buf.value)
    return out


def _is_ours(lnk: Path) -> bool:
    try:
        data = lnk.read_bytes()
        return "run.bat".encode("utf-16-le") in data or b"run.bat" in data
    except OSError:
        return False


def shortcuts() -> dict:
    return {k: _is_ours(d / "Sub Studio.lnk") for k, d in _places().items()}


def set_shortcut(where: str, on: bool) -> None:
    d = _places().get(where)
    if not d:
        raise ValueError("Shortcuts are made only on Windows.")
    lnk = d / "Sub Studio.lnk"
    if not on:
        if _is_ours(lnk):
            lnk.unlink()
        return
    r = subprocess.run([str(HERE / "make_shortcut.bat"), str(d)], env=dict(os.environ, SS_QUIET="1"), stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, errors="replace", timeout=60, **transcribe.NO_WINDOW)
    if not _is_ours(lnk):
        raise ValueError("The shortcut could not be made. " + (r.stderr or r.stdout or "").strip()[-200:])

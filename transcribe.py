"""Transcribe tab: download media from a link (yt-dlp) and make an SRT with faster-whisper.

Both tools are OPTIONAL and run as subprocesses, so the app itself stays standard-library only:
- yt-dlp: `python -m yt_dlp` (this Python) or a `yt-dlp` executable on PATH.
- faster-whisper: `whisper_worker.py` runs under a Python the user picks (it may differ from this one).
- TinyASR: one more model in the list, but with an own worker (`tiny_worker.py`) and package (wasmtime, in this Python).
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

import audio_tools
import exporter
import naming
import settings
import srt_parser
import text_tools
import tiny_worker

HERE = Path(__file__).resolve().parent
WORKER = HERE / "whisper_worker.py"
TINY, TINY_WORKER = "tinyasr", HERE / "tiny_worker.py"
NO_WINDOW = {"creationflags": 0x08000000} if sys.platform.startswith("win") else {}
PROCS = {}            # job id -> running Popen (kept out of JOBS so JOBS stays JSON)
MODELS = [            # (name, size, note)
    ("tiny", "75 MB", "fastest, rough"),
    ("base", "145 MB", "fast"),
    ("small", "480 MB", "good balance on CPU"),
    ("medium", "1.5 GB", "accurate, slow on CPU"),
    ("large-v3-turbo", "1.6 GB", "near large-v3 quality, much faster"),
    ("large-v3", "3 GB", "best quality, slowest"),
    ("nb-whisper-medium", "3 GB", "only for Norwegian, from the National Library of Norway"),
    (TINY, "114 MB", "small and light, by Telegram: only Norwegian, English and Persian"),
]
MODEL_REPOS = {"large-v3-turbo": "mobiuslabsgmbh--faster-whisper-large-v3-turbo"}
MADE_FOR = {"nb-whisper-medium": "no"}      # models that are good at one language only
KNOWS = {TINY: tuple(tiny_worker.PACKS)}   # models that cannot be used for any other language
_PY_CACHE = {}
_STATUS_LOCK = threading.Lock()


# ---------------------------------------------------------------- environment
def _run(cmd, timeout=30):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, **NO_WINDOW)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def find_pythons() -> list:
    own = settings.get("python_path")            # chosen in Settings
    found = ([own] if own else []) + [sys.executable]
    if sys.platform.startswith("win") and shutil.which("py"):
        try:
            _, out = _run(["py", "-0p"], 10)
            found += [m.group(1).strip() for m in re.finditer(r"([A-Za-z]:\\[^\r\n*]*?python\.exe)", out)]
        except (OSError, subprocess.SubprocessError):
            pass
    for name in ("python3", "python"):
        p = shutil.which(name)
        if p and "WindowsApps" not in p:
            found.append(p)
    seen, out = set(), []
    for p in found:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen and os.path.isfile(p):
            seen.add(key)
            out.append(p)
    return out


PROBE = ("import json,sys,importlib.util as u\n"
         "v=None\n"
         "if u.find_spec('faster_whisper'):\n"
         "  import importlib.metadata as m\n"
         "  v=m.version('faster-whisper')\n"
         "print(json.dumps({'version':sys.version.split()[0],'whisper':v}))")


def probe_python(py: str, fresh=False) -> dict:
    if not fresh and py in _PY_CACHE:
        return _PY_CACHE[py]
    info = {"path": py, "version": "?", "whisper": None}
    try:
        code, out = _run([py, "-c", PROBE], 20)
        line = next((l for l in out.splitlines() if l.startswith("{")), "")
        if line:
            info.update(json.loads(line))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    _PY_CACHE[py] = info
    return info


_YTDLP = {}


def ytdlp_version(cmd) -> str:
    """"" = not there or not working. Asks a new process: this one does not see packages installed since it started."""
    try:
        seen = None
        if len(cmd) == 1:                        # yt-dlp.exe unpacks itself for seconds: asked again only when the file is another one
            info = os.stat(cmd[0])
            seen = [cmd[0], info.st_size, int(info.st_mtime)]
            old = settings.get("ytdlp_seen") or {}
            if old.get("file") == seen:
                return old.get("version", "")
        code, out = _run(cmd + ["--version"], 30)
        v = out.strip().splitlines()[-1].strip() if code == 0 and out.strip() else ""
        if not re.match(r"\d{4}\.\d", v):
            return ""
        if seen:
            settings.put("ytdlp_seen", {"file": seen, "version": v})
        return v
    except (OSError, subprocess.SubprocessError):
        return ""


def _ytdlp_choice(fresh=False):
    """Newest of: the yt_dlp module in this Python, a yt-dlp executable on PATH. -> (cmd, version)"""
    if _YTDLP and not fresh:
        return _YTDLP["cmd"], _YTDLP["version"]
    own, exe = settings.get("ytdlp_path"), shutil.which("yt-dlp")
    options = [[own]] if own and os.path.isfile(own) else [[sys.executable, "-m", "yt_dlp"]] + ([[exe]] if exe else [])
    best, best_v = None, ""
    with ThreadPoolExecutor(2) as pool:
        versions = list(pool.map(ytdlp_version, options))
    for cmd, v in zip(options, versions):
        if not v:
            continue
        key = tuple(int(x) for x in re.findall(r"\d+", v))
        if best is None or key > tuple(int(x) for x in re.findall(r"\d+", best_v)):
            best, best_v = cmd, v
    if best:                                     # nothing found: look again next time, it may only have been too slow
        _YTDLP.update(cmd=best, version=best_v)
    return best, best_v


def _ytdlp_cmd():
    return _ytdlp_choice()[0]


def models_folder() -> str:
    """Folder with one sub-folder per Whisper model (settings.json `models_folder`), else that of Sentence Lab when it
    is next to this app, so both share one copy. "" = only the Hugging Face cache."""
    own = settings.get("models_folder")
    if own:
        return own
    try:
        return next((str(d / "models") for d in sorted(HERE.parent.iterdir())
                     if (d / "sentence_lab" / "config.py").is_file() and (d / "models").is_dir()), "")
    except OSError:
        return ""


def set_models_folder(folder: str) -> None:
    folder = folder.strip().strip('"')
    if folder and not os.path.isdir(folder):
        raise ValueError("This folder does not exist.")
    settings.put("models_folder", folder)


def tiny_folder() -> str:
    return os.path.join(models_folder() or str(HERE / "models"), TINY)


def has_wasmtime() -> bool:
    """The package that runs TinyASR; pip may have installed it since the app started."""
    import site
    folder = site.getusersitepackages() if site.ENABLE_USER_SITE else ""
    if folder and os.path.isdir(folder) and folder not in sys.path:
        site.addsitedir(folder)
    importlib.invalidate_caches()
    return bool(importlib.util.find_spec("wasmtime"))


def has_tiny() -> bool:
    return all(os.path.isfile(os.path.join(tiny_folder(), f)) for f in tiny_worker.FILES) and has_wasmtime()


def hub_name(name: str) -> str:
    """What faster-whisper downloads for this model."""
    return "NbAiLab/" + name if name.startswith("nb-") else name


def model_path(name: str) -> str:
    """What faster-whisper gets: the model's folder, or its name (Hugging Face cache, downloaded when missing)."""
    if name == TINY:
        return tiny_folder()
    base = models_folder()
    p = os.path.join(base, name) if base else ""
    return p if p and os.path.isfile(os.path.join(p, "model.bin")) else hub_name(name)


def default_model(lang: str = "") -> str:
    """The model for a language when nobody chose one: one made for it, else the best general one on this computer."""
    have = cached_models()
    own = [m for m in have if MADE_FOR.get(m) == lang and lang]
    return (own + [m for m in ("large-v3-turbo", "small", "medium", "large-v3", "base", "tiny") if m in have]
            + [TINY for _ in "1" if TINY in have and lang in KNOWS[TINY]] + ["small"])[0]      # TinyASR hears an accent less well: only when there is no other


def hub_folder() -> Path:
    return Path(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
                or Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub")


def model_places() -> list:
    """The models with the folder where each one is, or where a download puts it."""
    have, base, out = cached_models(), models_folder(), []
    for name, size, note in MODELS:
        path = model_path(name)
        if name != TINY and path == hub_name(name):                 # not in the models folder
            path = str(hub_folder()) if name in have or not base else os.path.join(base, name)
        out.append({"name": name, "size": size, "note": note, "ok": name in have, "path": os.path.normpath(path)})
    return out


def cached_models() -> list:
    hub, have = hub_folder(), []
    for name, _, _ in MODELS:
        if name == TINY:
            have += [TINY] if has_tiny() else []
            continue
        repo = MODEL_REPOS.get(name) or ("Systran--faster-whisper-" + name if hub_name(name) == name else hub_name(name).replace("/", "--"))
        snaps = hub / f"models--{repo}" / "snapshots"
        if model_path(name) != hub_name(name) or snaps.is_dir() and any((s / "model.bin").exists() for s in snaps.iterdir()):
            have.append(name)
    return have


def status(fresh=False) -> dict:
    with _STATUS_LOCK, ThreadPoolExecutor(8) as pool:    # each one starts a program: at the same time, but once for all askers
        yt = pool.submit(_ytdlp_choice, fresh)
        pys = list(pool.map(lambda p: probe_python(p, fresh), find_pythons()))
        cmd, ver = yt.result()
    return {"pythons": pys, "ytdlp": cmd is not None, "ytdlp_version": ver,
            "ytdlp_kind": "" if not cmd else ("python module" if len(cmd) > 1 else "yt-dlp.exe"), "ffmpeg": audio_tools.find_ffmpeg() is not None,
            "models": model_places(), "cached": cached_models(), "knows": KNOWS,
            "auto": dict({"": default_model()}, **{lang: default_model(lang) for lang in KNOWS[TINY]}),      # "" = other languages
            "models_folder": models_folder(), "models_folder_set": bool(settings.get("models_folder")),
            "nllb": {"cached": nllb_cached(), "langs": [[k, v[1]] for k, v in NLLB.items()]},
            "default_python": next((p["path"] for p in pys if p["whisper"]), sys.executable)}


# ---------------------------------------------------------------- jobs
def _new_job(kind: str) -> tuple:
    job_id = uuid.uuid4().hex
    job = {"kind": kind, "done": 0, "total": 1000, "errors": [], "files": [], "finished": False,
           "stage": "Starting...", "log": [], "lines": [], "media": "", "srt": "", "site_subs": [],
           "language": "", "duration": 0, "pos": 0, "elapsed": 0, "cancelled": False}
    exporter.JOBS[job_id] = job
    return job_id, job


def _log(job, line):
    line = line.rstrip()
    if line:
        job["log"] = (job["log"] + [line])[-40:]


def _stream(job_id, job, cmd, on_line, env=None):
    """Run cmd, call on_line for every output line. Returns exit code (or None if cancelled)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            bufsize=1, text=True, encoding="utf-8", errors="replace", env=env, **NO_WINDOW)
    PROCS[job_id] = proc
    if job["cancelled"]:                 # Cancel was clicked just before the process existed
        proc.kill()
    try:
        for raw in proc.stdout:
            for line in raw.replace("\r", "\n").split("\n"):
                if line.strip():
                    on_line(line)
        return proc.wait()
    finally:
        PROCS.pop(job_id, None)


def cancel(job_id: str) -> bool:
    job = exporter.JOBS.get(job_id)
    if job:
        job["cancelled"] = True
    p = PROCS.get(job_id)
    if p and p.poll() is None:
        p.kill()
        return True
    return False


def start(p: dict) -> str:
    job_id, job = _new_job("transcribe")
    threading.Thread(target=_run_job, args=(job_id, job, p), daemon=True).start()
    return job_id


def _run_job(job_id, job, p):
    try:
        transcribe = p.get("transcribe", True)
        share = 350 if (p["source"] == "link" and transcribe) else (1000 if p["source"] == "link" else 0)
        media = p.get("file", "")
        if p["source"] == "link":
            media = _download(job_id, job, p, share)
        if job["cancelled"]:
            raise RuntimeError("Cancelled.")
        job["media"] = media
        if transcribe:
            _whisper(job_id, job, p, media, share)
        job["done"] = 1000
        job["stage"] = "Done"
    except Exception as e:
        job["errors"].append(str(e))
        job["stage"] = "Cancelled" if job["cancelled"] else "Failed"
    finally:
        job["finished"] = True


_PCT = re.compile(r"\[download\]\s+([\d.]+)%")


def _download(job_id, job, p, share) -> str:
    cmd = _ytdlp_cmd()
    if not cmd:
        raise RuntimeError("yt-dlp is not installed (use the Install button).")
    out_dir = Path(p["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    args = ["--newline", "--progress", "--no-playlist", "--encoding", "utf-8", "-P", str(out_dir),
            "-o", "%(title).90B [%(id)s].%(ext)s", "--print", "after_move:filepath", "--windows-filenames"]
    if p.get("video"):
        args += ["-f", "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/bv*+ba/b", "--merge-output-format", "mp4"]
    else:
        args += ["-f", "bestaudio[ext=m4a]/bestaudio/best"]
    if p.get("site_subs"):
        args += ["--write-subs", "--sub-langs", "all,-live_chat", "--convert-subs", "srt"]
    ff = audio_tools.find_ffmpeg()
    if ff:
        args += ["--ffmpeg-location", ff]
    job["stage"] = "Downloading..."
    paths = []

    def on_line(line):
        m = _PCT.search(line)
        if m:
            job["done"] = int(float(m.group(1)) / 100 * share)
            job["stage"] = "Downloading... " + m.group(1) + "%"
            return
        s = line.strip()
        if os.path.isabs(s) and os.path.isfile(s):
            paths.append(s)
        else:
            _log(job, line)

    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    code = _stream(job_id, job, cmd + args + ["--", p["url"]], on_line, env)
    if job["cancelled"]:
        raise RuntimeError("Cancelled.")
    if code != 0 or not paths:
        last = next((l for l in reversed(job["log"]) if "ERROR" in l), job["log"][-1] if job["log"] else "")
        raise RuntimeError("Download failed. " + last)
    media = paths[-1]
    stem = Path(media).stem
    job["site_subs"] = sorted(str(s) for s in out_dir.glob(glob_escape(stem) + ".*.srt")
                              if not re.search(r"\.(edited|retimed|second)\.srt$", s.name))
    job["done"] = share
    return media


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", s)


def _plain_srt(path, folder) -> str:
    """A copy of any subtitle file the app can read (VTT, ASS, odd encodings) as simple SRT: the workers read only that."""
    cues = srt_parser.parse_srt(srt_parser.read_text(path))
    dst = Path(folder) / "in.srt"
    dst.write_text("\n".join(f"{i}\n{srt_parser.fmt_ts(c.start)} --> {srt_parser.fmt_ts(c.end)}\n{c.text}\n"
                             for i, c in enumerate(cues, 1)), encoding="utf-8")
    return str(dst)


def _whisper(job_id, job, p, media, share):
    if not media or not os.path.isfile(media):
        raise RuntimeError("Media file not found.")
    py = p.get("python") or sys.executable
    out_dir = Path(p.get("srt_dir") or Path(media).parent)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = naming.unique_stem(out_dir, Path(media).stem, [".srt", ".words.json"] + ([".txt"] if p.get("save_txt") else []), False)
    out = str(out_dir / (stem + ".srt"))
    name = p.get("model") or "small"
    model, base = model_path(name), models_folder()
    tiny = name == TINY
    if tiny and name not in cached_models():
        fetch_model(job_id, job, name, py)
    to = os.path.join(base, name) if base and not tiny and name not in cached_models() else ""      # a missing model is downloaded there
    args = {"media": media, "out": out, "model": model, "to": to, "language": p.get("language") or "",
            "device": p.get("device") or "cpu", "vad": p.get("vad", True), "mode": p.get("mode") or "sentences",
            "max_dur": p.get("max_dur") or 12, "prompt": p.get("prompt") or "", "reference": p.get("reference") or "",
            "ffmpeg": audio_tools.find_ffmpeg() or ""}
    tmp = tempfile.TemporaryDirectory()          # goes away with this function
    if args["mode"] == "reference" and args["reference"]:
        args["reference"] = _plain_srt(args["reference"], tmp.name)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1")

    def attempt(device):
        args["device"] = device
        result = {}

        def on_line(line):
            if not line.startswith("@@"):
                _log(job, line)
                return
            try:
                m = json.loads(line[2:])
            except ValueError:
                return
            if "error" in m:
                result["error"] = m["error"]
            elif "done" in m:
                result.update(m)
            elif m.get("stage") == "model":
                job["stage"] = m.get("msg", "Loading model...")
            elif m.get("stage") == "model_ready":
                job["stage"] = "Model ready"
            elif m.get("stage") == "decode":
                job["stage"] = m.get("msg", "Reading audio...")
            elif m.get("stage") == "transcribe":
                job["language"], job["duration"] = m.get("language", ""), m.get("duration", 0)
                job["stage"] = f"Transcribing ({job['language']}) with {name}..."
            elif "pos" in m:
                job["pos"], job["elapsed"] = m["pos"], m.get("elapsed", 0)
                if job["duration"]:
                    job["done"] = share + int(min(1, m["pos"] / job["duration"]) * (1000 - share))
                if m.get("t"):
                    job["lines"] = (job["lines"] + [{"s": m["s"], "e": m["e"], "t": m["t"]}])[-60:]

        code = _stream(job_id, job, [sys.executable if tiny else py, "-u", str(TINY_WORKER if tiny else WORKER), json.dumps(args)], on_line, env)
        return code, result

    job["model"] = name
    job["stage"] = "Starting TinyASR..." if tiny else "Starting Whisper..."
    code, res = attempt("cpu" if tiny else args["device"])
    if not job["cancelled"] and "done" not in res and args["device"] != "cpu":
        job["errors"].append(f"GPU failed ({res.get('error') or 'worker exited'}) - retrying on CPU.")
        job["lines"] = []
        code, res = attempt("cpu")
    if job["cancelled"]:
        raise RuntimeError("Cancelled.")
    if "done" not in res:
        raise RuntimeError(res.get("error") or ("Speech recognition stopped (exit code %s). " % code) + (job["log"][-1] if job["log"] else ""))
    job["srt"] = res["done"]
    job["count"] = res.get("count", 0)
    if p.get("save_txt"):
        cues = srt_parser.parse_srt(srt_parser.read_text(res["done"]))
        txt = str(out_dir / (stem + ".txt"))
        Path(txt).write_text(text_tools.srt_to_text(cues, p.get("txt_options") or {}) + "\n", encoding="utf-8")
        job["txt"] = txt


def _in_background(work) -> str:
    """Run work(job_id, job) as a job of its own."""
    job_id, job = _new_job("install")

    def run():
        try:
            work(job_id, job)
            job["stage"], job["done"] = "Installed", 1000
        except Exception as e:
            job["errors"].append(str(e))
            job["stage"] = "Cancelled" if job["cancelled"] else "Failed"
        finally:
            job["finished"] = True

    threading.Thread(target=run, daemon=True).start()
    return job_id


_BAR = re.compile(r"(\d+)%\|.*?/\s*[\d.]+[GM]")       # a progress bar of Hugging Face, only of the large files


def fetch_model(job_id, job, name, py) -> None:
    """Download a speech model into the models folder (without one: the Hugging Face cache), or "nllb" into that cache."""
    result, base = {}, models_folder()

    def on_line(line):
        if line.startswith("@@"):
            result.update(json.loads(line[2:]))
            job["part"] = result.get("part", job.get("part", 0))
            return
        m = _BAR.search(line)
        if m:
            job["part"] = int(m.group(1)) / 100
        else:
            _log(job, line)

    if name == "nllb":
        worker, args = TR_WORKER, {"get": NLLB_REPO}
    else:
        size = next(s for n, s, _ in MODELS if n == name)
        job["stage"] = f"Downloading {name} ({size})..."
        worker, args = WORKER, {"get": hub_name(name), "to": os.path.join(base, name) if base else ""}
    if name == TINY:                             # one button: also the package that runs it
        if not has_wasmtime():
            pip_install(job_id, job, "tiny", sys.executable)
            job["stage"] = f"Downloading {name} ({size})..."
        py, worker, args = sys.executable, TINY_WORKER, {"get": name, "to": tiny_folder()}
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1")
    _stream(job_id, job, [py, "-u", str(worker), json.dumps(args)], on_line, env)
    if job["cancelled"]:
        raise RuntimeError("Cancelled.")
    if not result.get("done"):
        raise RuntimeError(result.get("error") or "The download stopped.")


def get_model(p: dict) -> str:
    return _in_background(lambda job_id, job: fetch_model(job_id, job, p["model"], p["python"]))


def pip_install(job_id, job, what, py) -> None:
    """pip install faster-whisper into `py`, or yt-dlp into the app's own Python."""
    pkg = {"whisper": "faster-whisper", "ytdlp": "yt-dlp", "tiny": "wasmtime"}.get(what)
    if not pkg:
        raise RuntimeError("Unknown package.")
    target = py if what == "whisper" else sys.executable
    import speech                                # (it imports this module)
    job["stage"] = f"Installing {pkg}..."
    with speech.released() if what != "ytdlp" else nullcontext():      # Windows cannot replace files that the loaded model has open
        code = _stream(job_id, job, [target, "-m", "pip", "install", "--upgrade", pkg],
                       lambda l: _log(job, l), dict(os.environ, PYTHONIOENCODING="utf-8"))
    _PY_CACHE.pop(target, None)
    _YTDLP.clear()
    if job["cancelled"]:
        raise RuntimeError("Cancelled.")
    if code != 0:
        why = next((l for l in reversed(job["log"]) if "ERROR" in l), job["log"][-1] if job["log"] else f"exit code {code}")
        raise RuntimeError("pip failed: " + why)


def install(p: dict) -> str:
    """A button of the Transcribe tab: faster-whisper / yt-dlp."""
    return _in_background(lambda job_id, job: pip_install(job_id, job, p.get("what"), p.get("python") or sys.executable))


# ---------------------------------------------------------------- offline translation (NLLB-200)
TR_WORKER = HERE / "translate_worker.py"
NLLB_REPO = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
NLLB = {  # short code -> (NLLB code, name)
    "no": ("nob_Latn", "Norwegian (Bokmål)"), "nn": ("nno_Latn", "Norwegian (Nynorsk)"), "en": ("eng_Latn", "English"),
    "fa": ("pes_Arab", "Persian"), "ar": ("arb_Arab", "Arabic"), "de": ("deu_Latn", "German"), "fr": ("fra_Latn", "French"),
    "es": ("spa_Latn", "Spanish"), "it": ("ita_Latn", "Italian"), "pt": ("por_Latn", "Portuguese"), "nl": ("nld_Latn", "Dutch"),
    "sv": ("swe_Latn", "Swedish"), "da": ("dan_Latn", "Danish"), "fi": ("fin_Latn", "Finnish"), "tr": ("tur_Latn", "Turkish"),
    "ru": ("rus_Cyrl", "Russian"), "uk": ("ukr_Cyrl", "Ukrainian"), "pl": ("pol_Latn", "Polish"), "ja": ("jpn_Jpan", "Japanese"),
    "zh": ("zho_Hans", "Chinese"), "ko": ("kor_Hang", "Korean"), "hi": ("hin_Deva", "Hindi"), "ur": ("urd_Arab", "Urdu"),
    "ps": ("pbt_Arab", "Pashto"), "tg": ("tgk_Cyrl", "Tajik"), "ku": ("kmr_Latn", "Kurdish (Kurmanji)"),
}


def is_nllb(folder) -> bool:
    return (Path(folder) / "model.bin").exists() and (Path(folder) / "tokenizer.json").exists()


def nllb_path() -> str:
    """What the translation worker gets: the folder chosen in Settings, else the name (Hugging Face cache)."""
    own = settings.get("nllb_path")
    return own if own and is_nllb(own) else NLLB_REPO


def nllb_cached() -> bool:
    if nllb_path() != NLLB_REPO:
        return True
    hub = Path(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
               or Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub")
    snaps = hub / ("models--" + NLLB_REPO.replace("/", "--")) / "snapshots"
    return snaps.is_dir() and any(is_nllb(s) for s in snaps.iterdir())


def translate(p: dict) -> str:
    """Translate an SRT line by line, keeping its timings. Output: '<stem>.<tgt>.srt' next to it."""
    job_id, job = _new_job("translate")

    def run():
        try:
            src = Path(p["srt"])
            stem = naming.unique_stem(src.parent, src.stem + "." + p["tgt"], [".srt"], False)
            out = str(src.parent / (stem + ".srt"))
            tmp = tempfile.TemporaryDirectory()          # goes away with this function
            args = {"srt": _plain_srt(src, tmp.name), "out": out, "src": NLLB[p["src"]][0], "tgt": NLLB[p["tgt"]][0],
                    "device": p.get("device") or "cpu", "repo": nllb_path()}
            res = {}

            def on_line(line):
                if not line.startswith("@@"):
                    _log(job, line)
                    return
                try:
                    m = json.loads(line[2:])
                except ValueError:
                    return
                if "error" in m:
                    res["error"] = m["error"]
                elif "done" in m:
                    res.update(m)
                elif m.get("stage") == "model":
                    job["stage"] = m.get("msg", "Loading model...")
                elif m.get("stage") == "translate":
                    job["duration"] = m.get("total", 0)
                    job["stage"] = "Translating..."
                elif "pos" in m:
                    job["pos"], job["elapsed"] = m["pos"], m.get("elapsed", 0)
                    job["done"] = int(m["pos"] / max(1, job["duration"]) * 1000)
                    job["lines"] = (job["lines"] + [{"s": m.get("s", ""), "t": m.get("t", "")}])[-60:]

            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1")
            job["stage"] = "Starting..."
            code = _stream(job_id, job, [p["python"], "-u", str(TR_WORKER), json.dumps(args)], on_line, env)
            if job["cancelled"]:
                raise RuntimeError("Cancelled.")
            if "done" not in res:
                raise RuntimeError(res.get("error") or f"Translation stopped (exit code {code}). " + (job["log"][-1] if job["log"] else ""))
            job["srt"], job["count"] = res["done"], res.get("count", 0)
            job["done"], job["stage"] = 1000, "Done"
        except Exception as e:
            job["errors"].append(str(e))
            job["stage"] = "Cancelled" if job["cancelled"] else "Failed"
        finally:
            job["finished"] = True

    threading.Thread(target=run, daemon=True).start()
    return job_id

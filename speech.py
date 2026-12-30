"""Check my words (shadowing): what Whisper or TinyASR hears in a short recording of the user.

One `whisper_worker.py` (or `tiny_worker.py`) process in "serve" mode is kept with its model loaded, because loading takes seconds.
It ends when the app ends (stdin closes) or after IDLE seconds without work, to give the memory back.
Only models that are already on this computer are used; nothing is downloaded here."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager

import audio_tools
import transcribe

IDLE = 900
_LOCK = threading.Lock()
_NOW = {}                       # "p": the running worker, "key": (python, model, device), "timer": the idle timer


def models(lang: str = "") -> list:
    """Models on this computer (that know this language), smallest first."""
    return [m for m in transcribe.cached_models() if not lang or lang in transcribe.KNOWS.get(m, (lang,))]


def choose(model: str, lang: str = "") -> str:
    have = models(lang)
    if not have:
        raise RuntimeError("There is no speech model for this on this computer yet. Download one in the Transcribe tab, under Model.")
    best = transcribe.default_model(lang)
    return model if model in have else best if best in have else have[-1]


def python(wanted: str, model: str = "") -> str:
    if model == transcribe.TINY:
        return sys.executable
    for py in [wanted] + transcribe.find_pythons():
        if py and transcribe.probe_python(py)["whisper"]:
            return py
    raise RuntimeError("This needs faster-whisper. Install it in the Transcribe tab (free, runs on your computer).")


def _stop():
    p = _NOW.pop("p", None)
    if p and p.poll() is None:
        p.kill()
        try:
            p.wait(10)                  # its files are free only when it is really gone
        except subprocess.TimeoutExpired:
            pass


@contextmanager
def released():
    """While pip replaces the packages: the worker is ended (after the check it is busy with) and none is started."""
    with _LOCK:
        _stop()
        _NOW["held"] = _NOW.get("held", 0) + 1
    try:
        yield
    finally:
        with _LOCK:
            _NOW["held"] -= 1


def _idle():
    if _LOCK.acquire(blocking=False):           # busy: the timer is set again after the work
        try:
            _stop()
        finally:
            _LOCK.release()


def _read(p) -> dict:
    """Next answer of the worker; other output (warnings) is skipped."""
    last = ""
    for line in p.stdout:
        if line.startswith("@@"):
            return json.loads(line[2:])
        last = line.strip() or last
    return {"error": last or "Speech recognition stopped"}


def _worker(key):
    if _NOW.get("held"):
        raise RuntimeError("Speech recognition is being updated. Try again when that is finished.")
    p = _NOW.get("p")
    if p and p.poll() is None and _NOW.get("key") == key:
        return p
    _stop()
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1")
    args = {"serve": True, "model": transcribe.model_path(key[1]), "device": key[2], "ffmpeg": audio_tools.find_ffmpeg() or ""}
    p = subprocess.Popen([key[0], "-u", str(transcribe.TINY_WORKER if key[1] == transcribe.TINY else transcribe.WORKER), json.dumps(args)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env, **transcribe.NO_WINDOW)
    first = _read(p)
    if not first.get("ready"):
        p.kill()
        raise RuntimeError(first.get("error") or "Speech recognition did not start")
    _NOW.update(p=p, key=key)
    return p


def _timer():
    if _NOW.get("timer"):
        _NOW["timer"].cancel()
    t = threading.Timer(IDLE, _idle)
    t.daemon = True
    t.start()
    _NOW["timer"] = t


def warm(key) -> None:
    """Load the model in the background; an error is shown when something is checked."""
    def run():
        with _LOCK:
            try:
                _worker(key)
                _timer()
            except (OSError, ValueError, RuntimeError):
                pass
    threading.Thread(target=run, daemon=True).start()


def check(key, pcm: str, media: str, start: float, end: float, digits: bool, lang: str = "") -> dict:
    """pcm = base64 of 16 kHz mono 16-bit samples; empty = what Whisper hears in `media` from start to end (s). `lang` = the language when it is known, else the one spoken in `media` around `start` (s)."""
    with _LOCK:
        try:
            p = _worker(key)
            p.stdin.write(json.dumps({"pcm": pcm, "media": media, "start": start, "end": end, "digits": digits, "lang": lang}) + "\n")
            p.stdin.flush()
            answer = _read(p)
        except (OSError, ValueError) as e:
            _stop()
            raise RuntimeError(f"Speech recognition stopped ({e}).")
        _timer()
    if "text" not in answer:
        raise RuntimeError(answer.get("error") or "Speech recognition gave no answer")
    return dict(answer, model=key[1])

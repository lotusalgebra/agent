"""
lotus_film — the cinematic-film skill as a LOTUS pipeline step (phase 3).

topic ─▶ [writing] ─▶ GATE beats ─▶ [building] ─▶ GATE look ─▶ GATE voice ─▶ [finishing] ─▶ GATE final ─▶ Publish queue

- writing:   claude -p (Pro login) runs the cinematic-film skill: script.json, photos.json, map.json,
             facts.md. It may only write inside the film's folder. LOTUS then runs make_beats.py.
- building:  LOTUS runs the skill's scripts: Commons images, map, grade, a SCRATCH voice (edge-tts),
             split/build narration, claude -p writes scene.py, probe stills + a 30 s draft.
- voice:     the user records their own takes into audio/takes/<take>.wav (RECORDING_SCRIPT.md).
             A take whose bytes match the scratch voice is refused: the delivered film is always
             the user's voice (memory feedback_voice_always_mine).
- finishing: split, narration, cues, synthesized SFX, mix at -14 LUFS, full 1080x1920 render.
- final:     approving sends the MP4 to lotus_publish.prepare(); posting still needs its own Approve.

Each gate has Approve and Revise-with-notes in the dashboard Films tab (/api/film/*).
State lives in <film>/lotus_film.json. Nothing here spends vidIQ or Flow credits.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

import lotus_publish as _pub
from lotus_config import REPO_DIR

SKILL = Path(os.path.expanduser("~/.claude/skills/cinematic-film"))
PY = SKILL / ".venv" / "bin" / "python"          # skia-python lives in the skill's own venv
EDGE_TTS = REPO_DIR / "venv" / "bin" / "edge-tts"
STATE = "lotus_film.json"
SIZE_FINAL, SIZE_DRAFT = "1080x1920", "720x1280"
STEP_TIMEOUT = int(os.environ.get("LOTUS_FILM_STEP_TIMEOUT", "3600"))
CLAUDE_TIMEOUT = int(os.environ.get("LOTUS_FILM_CLAUDE_TIMEOUT", "1800"))
SERVE_EXT = {".jpg", ".png", ".mp4", ".md", ".json"}
_lock = threading.RLock()
_running: set = set()


def _cfg() -> dict:
    try:
        return json.loads(_pub.CONFIG_PATH.read_text()).get("film", {}) or {}
    except (OSError, ValueError):
        return {}


def root() -> Path:
    return Path(os.path.expanduser(_cfg().get("root", "~/Desktop/InstgramPost")))


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _slug(text: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", text)[:4]
    return "".join(w[:1].upper() + w[1:] for w in words) or datetime.now().strftime("Film%Y%m%d%H%M")


def folder(slug: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9]+", slug or ""):
        raise ValueError("bad film id")
    d = root() / f"{slug}_Film"
    if not (d / STATE).is_file():
        raise ValueError(f"no LOTUS film {slug!r}")
    return d


def load(proj: Path) -> dict:
    return json.loads((proj / STATE).read_text())


def _save(proj: Path, **kw) -> dict:
    with _lock:
        st = load(proj) if (proj / STATE).is_file() else {}
        st.update(kw, updated=_now())
        tmp = proj / (STATE + ".tmp")           # atomic: the dashboard polls this file while jobs write it
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        tmp.replace(proj / STATE)
        return st


def _log(proj: Path, msg: str):
    with _lock:
        _save(proj, log=(load(proj).get("log") or [])[-40:] + [f"{_now()[11:19]} {msg}"])


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ── running the skill's scripts ───────────────────────────────────────────

def _run(proj: Path, script: str, *args, py: bool = True) -> str:
    cmd = ([str(PY), str(SKILL / "scripts" / script)] if py else [script]) + [str(a) for a in args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=STEP_TIMEOUT,
                       cwd=str(proj), stdin=subprocess.DEVNULL)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        raise RuntimeError(f"{script}: {out[-1200:]}")
    return out


def _skill(proj: Path, script: str, *args) -> str:
    _log(proj, script + (" " + " ".join(map(str, args)) if args else ""))
    return _run(proj, script, "--project", proj, *args)


def _claude_write(proj: Path, prompt: str) -> str:
    """claude -p with the skill; file writes are confined to this film's folder."""
    allowed = ["Read", "Glob", "Grep", "WebSearch", "WebFetch",
               f"Write(/{proj}/**)", f"Edit(/{proj}/**)"]
    events = _pub._claude(prompt, allowed, timeout=CLAUDE_TIMEOUT, cwd=proj)
    res = next((e for e in reversed(events) if e.get("type") == "result"), {})
    if res.get("is_error"):
        raise RuntimeError(f"claude -p: {str(res.get('result'))[:500]}")
    return str(res.get("result") or "")


def _lint(proj: Path) -> list:
    out = _skill(proj, "make_beats.py")
    return [l.strip() for l in out.splitlines()[1:] if l.startswith("  ")]


# ── stages ────────────────────────────────────────────────────────────────

def _script_prompt(st: dict, proj: Path, notes: str = "", lint: list = ()) -> str:
    base = (f"You are writing a cinematic film with the cinematic-film skill. Read {SKILL}/SKILL.md, "
            f"{SKILL}/references/story.md and {SKILL}/references/archive.md, and look at "
            f"{SKILL}/assets/wright-flyer/ (script.json, photos.json, map.json) for the file formats.\n"
            f"Film folder (the only place you may write): {proj}\n")
    if notes or lint:
        return base + ("Revise the existing script.json (and photos.json / map.json if needed) in place.\n"
                       + (f"The user's notes: {notes}\n" if notes else "")
                       + ("Fix these lint warnings from make_beats.py:\n" + "\n".join(lint) + "\n" if lint else "")
                       + "Keep everything else. Reply with one line saying what changed.")
    lang = st.get("lang", "hi")
    return base + (
        f"Topic: {st['topic']}\n"
        + (f"Extra direction from the user: {st['notes']}\n" if st.get("notes") else "")
        + f"Format: a 9:16 YouTube Short / Instagram Reel, 60-90 seconds, look '{st.get('look', 'night')}'.\n"
        + ("Narration language: Hindi. Write `text` and `spoken` in Devanagari Hindi (numbers as Hindi words in "
           "`spoken`) and add `text_en` with the English meaning. Typed on-screen labels are short English caps.\n"
           if lang == "hi" else "Narration language: English.\n")
        + "Research the facts with web search first; every claim needs a source. Then write:\n"
          "- script.json: takes of lines with text, spoken, hero, typed (follow the skill's rules: one hero per line, "
          "hits on spoken words, time only moves forward after the cold open). Open with a strong hook.\n"
          "- photos.json: only free-licensed Wikimedia Commons files, in the skill's format.\n"
          "- map.json: only if the story moves between places; otherwise do not create it.\n"
          "- facts.md: one line per claim with its source URL.\n"
          "Overwrite the template's script.json/photos.json/map.json. Write no other files. "
          "Reply with one line: the film's title.")


def _write_script(proj: Path, notes: str = ""):
    st = load(proj)
    _log(proj, "claude: " + ("revising the script" if notes else "researching and writing the script"))
    _claude_write(proj, _script_prompt(st, proj, notes))
    lint = _lint(proj)
    if lint:
        _log(proj, f"claude: fixing {len(lint)} lint warning(s)")
        _claude_write(proj, _script_prompt(st, proj, lint=lint))
        lint = _lint(proj)
    _save(proj, lint=lint, gate="beats", stage="beats")


def _scratch_voice(proj: Path):
    voice = _cfg().get("scratch_voice", "hi-IN-MadhurNeural" if load(proj).get("lang", "hi") == "hi" else "en-US-GuyNeural")
    # edge-tts fails intermittently (NoAudioReceived): retry inside the command tts_say runs per take
    cmd = (f"for i in 1 2 3 4; do '{EDGE_TTS}' --voice {voice} -f '{{txt}}' --write-media '{{out}}' && exit 0; "
           "sleep 3; done; exit 1")
    missing = [t["take"] for t in voice_status(proj) if t["state"] == "missing"]
    if not missing:                             # every take already uploaded: no scratch voice at all
        _save(proj, voice="own", scratch_hashes=[])
        return
    _skill(proj, "tts_say.py", "--cmd", cmd, "--only", ",".join(missing))   # never overwrite an uploaded take
    tdir = proj / "audio" / "takes"
    hashes = sorted(_sha(tdir / f"{t}.wav") for t in missing)
    _save(proj, voice="scratch", scratch_hashes=hashes)


def _narration(proj: Path):
    _skill(proj, "split_takes.py")
    _skill(proj, "build_narration.py")


def _scene_prompt(st: dict, proj: Path, notes: str = "", error: str = "") -> str:
    return (f"You are writing scene.py for a cinematic-film project. Read {SKILL}/SKILL.md, "
            f"{SKILL}/references/film.md and both shipped scenes ({SKILL}/assets/template/scene.py, "
            f"{SKILL}/assets/wright-flyer/scene.py) and the engine API in {SKILL}/scripts/engine.py.\n"
            f"Project: {proj} (script.json, photos.json, map.json if present, audio/timing.json, assets/).\n"
            f"The film is vertical 9:16 (rendered at 1080x1920), look '{st.get('look', 'night')}': keep each "
            "line's hero inside the vertical frame, type big enough for a phone, and the night look lifted "
            "(it was too dark before: keep vignette near 0.45, spotlight dim at most 0.35, no fade to black).\n"
            + ("Edit the existing scene.py in place. " if (proj / "scene.py").is_file() and (notes or error) else "Write scene.py. ")
            + (f"The user's notes on the look: {notes}\n" if notes else "")
            + (f"The last render failed with:\n{error[-1500:]}\nFix the cause.\n" if error else "")
            + "Time everything with doc.L / doc.W, never fixed seconds. Write only scene.py. "
              "Reply with one line saying what you did.")


def _probes(proj: Path) -> list:
    timing = json.loads((proj / "audio" / "timing.json").read_text())
    rows = timing.get("lines") or timing.get("segments") or timing
    times = []
    for r in rows if isinstance(rows, list) else []:
        s, e = r.get("start"), r.get("end")
        if isinstance(s, (int, float)) and isinstance(e, (int, float)):
            times.append(round((s + e) / 2, 2))
    if not times:
        dur = float(timing.get("total_duration") or 30)
        times = [round(dur * i / 9, 2) for i in range(1, 9)]
    pdir = proj / "out" / "probe"
    for old in pdir.glob("t*.png"):
        old.unlink()
    _skill(proj, "render.py", "--size", SIZE_DRAFT, "--probe", ",".join(map(str, times)))
    return times


def _contact_sheet(proj: Path) -> str:
    from PIL import Image, ImageDraw
    shots = sorted((proj / "out" / "probe").glob("t*.png"))
    if not shots:
        raise RuntimeError("render.py made no probe stills")
    tw, th, cols = 270, 480, 6
    rows = (len(shots) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw, rows * (th + 24)), (12, 14, 22))
    d = ImageDraw.Draw(sheet)
    for i, p in enumerate(shots):
        x, y = (i % cols) * tw, (i // cols) * (th + 24)
        sheet.paste(Image.open(p).convert("RGB").resize((tw, th)), (x, y))
        d.text((x + 6, y + th + 5), f"line {i + 1} · {float(p.stem[1:]):.1f}s", fill=(200, 210, 230))
    out = proj / "out" / "look_sheet.jpg"
    sheet.save(out, quality=86)
    return "out/look_sheet.jpg"


def _scene_and_look(proj: Path, notes: str = ""):
    st = load(proj)
    error = ""
    for attempt in range(3):
        _log(proj, "claude: " + ("fixing scene.py" if error else "revising scene.py" if notes else "writing scene.py"))
        _claude_write(proj, _scene_prompt(st, proj, notes if attempt == 0 else "", error))
        try:
            _probes(proj)
            break
        except RuntimeError as e:
            error = str(e)
    else:
        raise RuntimeError(f"scene.py still fails after 3 tries: {error[-400:]}")
    sheet = _contact_sheet(proj)
    _skill(proj, "render.py", "--size", SIZE_DRAFT, "--t0", "0", "--t1", "30",
           "--out", "out/draft_30s.mp4", "--audio", "audio/narration.m4a")
    _save(proj, gate="look", stage="look", look_sheet=sheet, draft="out/draft_30s.mp4")


def _build(proj: Path):
    _skill(proj, "get_fonts.py")
    if (proj / "photos.json").is_file():
        _log(proj, "fetch_commons.py get")
        _run(proj, "fetch_commons.py", "get", "--project", proj)
    if (proj / "map.json").is_file():
        _skill(proj, "make_map.py")
    _skill(proj, "prep_assets.py")
    _log(proj, "voice: your uploaded takes; scratch edge-tts only for missing ones (timing only, never delivered)")
    _scratch_voice(proj)
    _narration(proj)
    _lint(proj)                                 # beats.md re-timed against the real narration
    _scene_and_look(proj)


def _recording_script(proj: Path) -> str:
    script = json.loads((proj / "script.json").read_text())
    out = [f"# Recording script — {script.get('title', proj.name)}", "",
           "Record each take in one go, with a short pause (about half a second) between lines.",
           "Save it as **audio/takes/<take>.wav** (overwrite the scratch file). .m4a / .mp3 with the same name also work.", ""]
    for take in script["takes"]:
        out += [f"## {take['take']}", ""]
        out += [f"{l['id']}. {l['spoken']}" + (f"  _({l['text_en']})_" if l.get("text_en") else "") for l in take["lines"]]
        out.append("")
    (proj / "RECORDING_SCRIPT.md").write_text("\n".join(out))
    return "RECORDING_SCRIPT.md"


def voice_status(proj: Path) -> list:
    """Per take: missing | scratch | own. Converts a same-named .m4a/.mp3 to the .wav split_takes reads."""
    st = load(proj)
    scratch = set(st.get("scratch_hashes") or [])
    tdir = proj / "audio" / "takes"
    rows = []
    for take in json.loads((proj / "script.json").read_text())["takes"]:
        name = take["take"]
        wav = tdir / f"{name}.wav"
        alt = next((tdir / f"{name}{x}" for x in (".m4a", ".mp3", ".aiff") if (tdir / f"{name}{x}").is_file()), None)
        if alt and (not wav.is_file() or _sha(wav) in scratch):
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(alt), "-ar", "48000", "-ac", "1", str(wav)],
                           check=True, stdin=subprocess.DEVNULL, timeout=300)
        state = "missing" if not wav.is_file() else "scratch" if _sha(wav) in scratch else "own"
        rows.append({"take": name, "lines": len(take["lines"]), "state": state,
                     "spoken": [l.get("spoken", "") for l in take["lines"]]})
    return rows


AUDIO_EXT = (".wav", ".m4a", ".mp3", ".aiff", ".aif", ".caf", ".webm", ".ogg")
MAX_TAKE_BYTES = 300 * 1024 * 1024


def upload_take(slug: str, take: str, filename: str, data: bytes) -> dict:
    """Save the user's own recording of one take as audio/takes/<take>.wav (48 kHz mono)."""
    proj = folder(slug)
    if proj.name in _running:
        raise ValueError("this film is working right now; upload when it stops")
    if load(proj).get("gate") not in ("beats", "look", "voice"):
        raise ValueError("upload takes at the beats, look or voice step")
    names = [t["take"] for t in json.loads((proj / "script.json").read_text())["takes"]]
    if take not in names:
        raise ValueError(f"unknown take {take!r}")
    ext = Path(filename or "").suffix.lower()
    if ext not in AUDIO_EXT:
        raise ValueError(f"audio files only ({', '.join(AUDIO_EXT)})")
    if not data or len(data) > MAX_TAKE_BYTES:
        raise ValueError("empty or too large (300 MB max)")
    tdir = proj / "audio" / "takes"
    tdir.mkdir(parents=True, exist_ok=True)
    raw, tmp = tdir / f".{take}.upload{ext}", tdir / f".{take}.new.wav"
    raw.write_bytes(data)
    try:
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-ar", "48000", "-ac", "1", str(tmp)],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        if r.returncode != 0:
            raise ValueError(f"could not read that audio: {r.stderr.strip()[-300:]}")
        tmp.replace(tdir / f"{take}.wav")
        for x in AUDIO_EXT[1:]:                 # a stale same-named .m4a/.mp3 must not win later
            (tdir / f"{take}{x}").unlink(missing_ok=True)
    finally:
        raw.unlink(missing_ok=True); tmp.unlink(missing_ok=True)
    _log(proj, f"uploaded your take {take} ({filename})")
    return summary(proj)


def _finish(proj: Path):
    takes = voice_status(proj)
    bad = [t["take"] for t in takes if t["state"] != "own"]
    if bad:
        raise ValueError("these takes are still missing or the scratch voice: " + ", ".join(bad))
    _save(proj, voice="own")
    _narration(proj)
    _probes(proj)                                # scene.py re-times itself to the new voice; check it renders
    _contact_sheet(proj)
    _skill(proj, "render.py", "--cues")
    _skill(proj, "build_sfx.py")
    _skill(proj, "mix_soundtrack.py", "--lufs", "-14")
    st = load(proj)
    out = f"out/{st['slug']}.mp4"
    _skill(proj, "render.py", "--size", SIZE_FINAL, "--out", out, "--audio", "audio/mix.m4a")
    _save(proj, gate="final", stage="final", final=out, look_sheet="out/look_sheet.jpg")


# ── public actions ────────────────────────────────────────────────────────

def _job(proj: Path, stage: str, fn):
    key = proj.name
    with _lock:
        if key in _running:
            raise ValueError("this film is already working; wait for it")
        _running.add(key)
    _save(proj, stage=stage, gate=None, error=None)

    def run():
        try:
            fn()
        except Exception as e:
            _save(proj, error=str(e)[:1500], gate=load(proj).get("last_gate"))
            _log(proj, f"ERROR {str(e)[:200]}")
        finally:
            with _lock:
                _running.discard(key)
    threading.Thread(target=run, daemon=True, name=f"film-{key}").start()


def create(topic: str, title: str = "", notes: str = "", lang: str = "hi", look: str = "night") -> dict:
    topic = (topic or "").strip()
    if len(topic) < 3:
        raise ValueError("give the film a topic")
    if lang not in ("hi", "en"):
        raise ValueError("lang must be hi or en")
    slug = _slug(title or topic)
    proj = root() / f"{slug}_Film"
    if proj.exists():
        raise ValueError(f"{proj} already exists; pick another title")
    out = _run(root(), "new_project.py", str(proj), "--title", title or topic)
    (proj / "map.json").unlink(missing_ok=True)          # the template's coffee map; Claude adds one if the story travels
    _save(proj, slug=slug, topic=topic, title=title or topic, notes=notes, lang=lang, look=look,
          created=_now(), voice=None, log=[f"{_now()[11:19]} {out.splitlines()[-1] if out else 'project created'}"])
    _job(proj, "writing", lambda: _write_script(proj))
    return summary(proj)


def approve(slug: str) -> dict:
    proj = folder(slug)
    gate = load(proj).get("gate")
    _save(proj, last_gate=gate)
    if gate == "beats":
        _job(proj, "building", lambda: _build(proj))
    elif gate == "look":
        _save(proj, gate="voice", stage="voice", recording_script=_recording_script(proj), last_gate="voice")
    elif gate == "voice":
        if any(t["state"] != "own" for t in voice_status(proj)):
            raise ValueError("record your own takes first: every take must be your voice, not the scratch")
        _job(proj, "finishing", lambda: _finish(proj))
    elif gate == "final":
        st = load(proj)
        if st.get("voice") != "own":
            raise ValueError("this film still has the scratch voice; it cannot go to Publish")
        post = _pub.prepare(str(proj / st["final"]))
        _save(proj, gate=None, stage="published_queue", post_id=post.get("id"))
    else:
        raise ValueError("nothing to approve right now")
    return summary(proj)


def revise(slug: str, notes: str) -> dict:
    proj = folder(slug)
    notes = (notes or "").strip()
    if not notes:
        raise ValueError("write what to change")
    gate = load(proj).get("gate")
    _save(proj, last_gate=gate)
    if gate == "beats":
        _job(proj, "writing", lambda: _write_script(proj, notes))
    elif gate in ("look", "final"):
        def again():
            _scene_and_look(proj, notes)
            if gate == "final":
                _finish(proj)
        _job(proj, "building", again)
    else:
        raise ValueError("revise works at the beats, look or final gate")
    return summary(proj)


def retry(slug: str) -> dict:
    """Re-run the step that failed."""
    proj = folder(slug)
    st = load(proj)
    if not st.get("error") or proj.name in _running:
        raise ValueError("nothing failed")
    stage, last = st.get("stage"), st.get("last_gate")
    if stage == "writing":
        _job(proj, "writing", lambda: _write_script(proj))
    elif stage == "building":
        _job(proj, "building", (lambda: _build(proj)) if last == "beats" else (lambda: _scene_and_look(proj)))
    elif stage == "finishing":
        _job(proj, "finishing", lambda: _finish(proj))
    else:
        raise ValueError(f"cannot retry stage {stage}")
    return summary(proj)


def summary(proj: Path) -> dict:
    st = load(proj)
    st.pop("scratch_hashes", None)
    st["folder"] = str(proj)
    st["running"] = proj.name in _running
    if (proj / "beats.md").is_file():
        st["beats_md"] = (proj / "beats.md").read_text()[:20000]
    if st.get("gate") in ("beats", "look", "voice") and (proj / "script.json").is_file():
        try:
            st["takes"] = voice_status(proj)
        except (ValueError, KeyError, subprocess.SubprocessError):
            st["takes"] = []
    return st


def list_films() -> list:
    films = [summary(p.parent) for p in root().glob(f"*_Film/{STATE}")]
    return sorted(films, key=lambda s: s.get("updated", ""), reverse=True)


def file_path(slug: str, rel: str) -> Path:
    proj = folder(slug)
    p = (proj / rel).resolve()
    if not p.is_relative_to(proj.resolve()) or p.suffix.lower() not in SERVE_EXT or not p.is_file():
        raise ValueError("not a film file")
    return p


# ── HTTP: /api/film/* ─────────────────────────────────────────────────────

def handle_http(handler, method: str) -> bool:
    """
    GET  /api/film/films                     every LOTUS film, newest first
    GET  /api/film/<slug>/file?path=rel      a still, sheet or MP4 inside the film (session cookie, for <img>/<video>)
    POST /api/film/new        {"topic", "title"?, "notes"?, "lang"?: hi|en, "look"?}
    POST /api/film/<slug>/approve            pass the current gate
    POST /api/film/<slug>/revise {"notes"}   redo the current gate with notes
    POST /api/film/<slug>/retry              re-run the step that failed
    POST /api/film/<slug>/take/<take>        raw audio body (X-Filename): the user's own take
    """
    path, _, query = handler.path.partition("?")
    if not path.startswith("/api/film/"):
        return False
    try:
        m = re.fullmatch(r"/api/film/([A-Za-z0-9]+)/file", path)
        if m and method == "GET":           # server.py already checked the session cookie/token
            from urllib.parse import parse_qs
            p = file_path(m.group(1), (parse_qs(query).get("path") or [""])[0])
            if p.suffix == ".mp4":
                return _pub._send_video(handler, str(p))
            body = p.read_bytes()
            handler.send_response(200)
            handler.send_header("Content-Type", {".jpg": "image/jpeg", ".png": "image/png",
                                                 ".md": "text/markdown; charset=utf-8"}.get(p.suffix, "application/json"))
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            handler.wfile.write(body)
            return True
        if not _pub._token_ok(handler):
            return _pub._reply(handler, 401, {"error": "unauthorized"})
        if method == "GET" and path == "/api/film/films":
            return _pub._reply(handler, 200, {"films": list_films(), "root": str(root())})
        if method != "POST":
            return _pub._reply(handler, 404, {"error": "not found"})
        n = int(handler.headers.get("Content-Length") or 0)
        m = re.fullmatch(r"/api/film/([A-Za-z0-9]+)/take/([A-Za-z0-9_-]+)", path)
        if m:                                   # raw audio body; X-Filename carries the original name
            if n > MAX_TAKE_BYTES:
                return _pub._reply(handler, 413, {"error": "too large (300 MB max)"})
            from urllib.parse import unquote
            return _pub._reply(handler, 200, {"film": upload_take(m.group(1), m.group(2),
                                                                  unquote(handler.headers.get("X-Filename", "")),
                                                                  handler.rfile.read(n))})
        body = json.loads(handler.rfile.read(n) or b"{}") if n else {}
        if path == "/api/film/new":
            return _pub._reply(handler, 202, {"film": create(body.get("topic", ""), body.get("title", ""),
                                                             body.get("notes", ""), body.get("lang", "hi"),
                                                             body.get("look", "night"))})
        m = re.fullmatch(r"/api/film/([A-Za-z0-9]+)/(approve|revise|retry)", path)
        if m:
            a = m.group(2)
            fn = approve(m.group(1)) if a == "approve" else retry(m.group(1)) if a == "retry" \
                else revise(m.group(1), body.get("notes", ""))
            return _pub._reply(handler, 200, {"film": fn})
        return _pub._reply(handler, 404, {"error": "not found"})
    except ValueError as e:
        return _pub._reply(handler, 400, {"error": str(e)})
    except Exception as e:
        return _pub._reply(handler, 502, {"error": str(e)[:500]})


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "list":
        for f in list_films():
            print(f"{f['slug']:<24} stage={f.get('stage')} gate={f.get('gate')} voice={f.get('voice')} {f.get('error') or ''}")
    else:
        print("usage: python lotus_film.py list   (everything else is in the dashboard Films tab)")

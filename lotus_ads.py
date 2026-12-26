#!/usr/bin/env python3
"""LOTUS Ads: brief JSON -> platform-ready video ad creatives (template lives in lotus-ads/).

    venv/bin/python lotus_ads.py lotus-ads/briefs/kaze-pass.json [--formats 9x16,1x1]
                                 [--variants a,b] [--safe-zones] [--dry-run]

A brief inside a LOTUS project folder (<projects_root>/<project>/Ads/<id>.json) can
name footage relative to the project ("Videos/Clip3.mp4") and renders into
<project>/Ads/<id>/, which the dashboard serves under /projects/.

Stages (each cached, so a re-run only redoes what changed):
  1. ingest   trim + normalise every scene clip to H.264 30 fps, no audio
  2. voice    optional voiceover per line (gemini | elevenlabs | say | file | none)
  3. timing   scene timeline, caption chunks, copy-fit lint (reading speed)
  4. render   one Remotion bundle, every variant x format (pipeline/render.mjs)
  5. finish   two-pass loudness normalisation to the platform target, QC probe,
              poster frames, manifest.json + index.html review page
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from lotus_config import PYTHON, REPO_DIR

ROOT = REPO_DIR / "lotus-ads"   # Remotion project
PUBLIC = ROOT / "public"
def _ff_tools() -> tuple[str, str, dict]:
    """ffmpeg/ffprobe: a system install if there is one, else the copy Remotion ships
    for this platform (node_modules/@remotion/compositor-<platform>/), which needs its
    folder on the dynamic-library path. Cross-platform: darwin / win32 / linux."""
    exe = ".exe" if sys.platform == "win32" else ""
    ff, fp = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if ff and fp:
        return ff, fp, dict(os.environ)
    for d in sorted((ROOT / "node_modules" / "@remotion").glob("compositor-*")):
        if (d / f"ffmpeg{exe}").exists():
            env = dict(os.environ)
            var = {"darwin": "DYLD_LIBRARY_PATH", "win32": "PATH"}.get(sys.platform, "LD_LIBRARY_PATH")
            env[var] = str(d) + os.pathsep + env.get(var, "")
            return str(d / f"ffmpeg{exe}"), str(d / f"ffprobe{exe}"), env
    raise RuntimeError("no ffmpeg found: install ffmpeg or run `npm install` in lotus-ads/")


FF, FP, FF_ENV = _ff_tools() if (ROOT / "node_modules").exists() or shutil.which("ffmpeg") else ("ffmpeg", "ffprobe", dict(os.environ))
FPS = 30

# Where each format runs. Used in the manifest and the review page.
PLACEMENTS = {
    "9x16": ["TikTok", "Instagram/Facebook Reels + Stories", "YouTube Shorts"],
    "4x5": ["Instagram/Facebook feed"],
    "1x1": ["Instagram/Facebook feed", "Meta right column / Marketplace"],
    "16x9": ["YouTube in-stream", "Facebook in-stream", "landing pages"],
}
LOUDNESS = {"I": -14.0, "TP": -1.5, "LRA": 11.0}  # YouTube/Meta/TikTok all sit near -14 LUFS
MAX_WPS = 3.6  # on-screen words per second a viewer can actually read
# Industry looks, implemented in lotus-ads/src/templates.ts. Starter briefs: lotus-ads/templates/.
TEMPLATES = ("bold", "ecommerce", "beverage", "restaurant", "jewellery", "cloudkitchen", "d2c", "lotusalgebra")
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}


_listeners: list = []  # run_brief(on_event=...) hooks the dashboard job in here


def log(stage: str, msg: str, **extra) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {stage:<7} {msg}", flush=True)
    for cb in list(_listeners):
        try:
            cb({"stage": stage, "msg": msg, **extra})
        except Exception:  # noqa: BLE001 - a broken listener must not kill a render
            pass


class Cancelled(Exception):
    pass


def resolve(p: str, bases: list[Path]) -> Path:
    """Absolute / ~ paths as-is; relative paths tried against each base in turn."""
    q = Path(p).expanduser()
    if q.is_absolute():
        return q
    for b in bases:
        if (b / q).exists():
            return b / q
    return bases[0] / q


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, capture_output=True, text=True, env=FF_ENV, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({r.returncode}):\n{r.stderr[-2000:]}")
    return r


def probe_duration(path: Path) -> float:
    r = run([FP, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(r.stdout.strip())


def key_of(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:10]


# ---------------------------------------------------------------- 1. ingest

def ingest_clip(src: Path, t_in: float, dur: float, job_dir: Path) -> str:
    """Trim [t_in, t_in+dur] (+ a little pad for the cut overlap) to a clean 30 fps proxy."""
    if not src.exists():
        raise FileNotFoundError(src)
    pad = 0.5
    k = key_of(str(src), src.stat().st_mtime, t_in, dur)
    out = job_dir / f"clip_{k}.mp4"
    if not out.exists():
        total = probe_duration(src)
        if total < dur:
            raise ValueError(f"{src.name} is {total:.2f}s; the scene needs {dur:.2f}s - pick a longer clip")
        if total - t_in < dur:  # e.g. the voiceover stretched the scene: slide the in-point earlier
            log("ingest", f"{src.name}: in {t_in}s -> {total - dur:.2f}s so {dur:.2f}s fits")
            t_in = total - dur
        avail = total - t_in
        run([FF, "-v", "error", "-y", "-ss", f"{t_in:.3f}", "-i", str(src), "-t", f"{min(dur + pad, avail):.3f}",
             "-an", "-r", str(FPS), "-vf", "scale=-2:1920", "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "16", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)])
    return str(out.relative_to(PUBLIC))


def ingest_image(src: Path, fit: str, job_dir: Path) -> str:
    """Product photo / still -> a right-sized copy in public/ (PNG keeps a cut-out's alpha)."""
    if not src.exists():
        raise FileNotFoundError(src)
    from PIL import Image
    alpha = fit == "contain"
    k = key_of(str(src), src.stat().st_mtime, fit)
    out = job_dir / f"img_{k}.{'png' if alpha else 'jpg'}"
    if not out.exists():
        im = Image.open(src)
        im = im.convert("RGBA" if alpha else "RGB")
        im.thumbnail((1920, 1920) if alpha else (2400, 2400))
        if alpha:
            im.save(out, optimize=True)
        else:
            im.save(out, quality=92)
    return str(out.relative_to(PUBLIC))


# Prompt tail every generated ad image gets: clean plates the template can write on.
GEN_STYLE = ("premium commercial advertising photography, vertical 9:16 composition, shallow depth of field, "
             "cinematic lighting, high detail, photorealistic. Keep the top third and the lower-middle "
             "uncluttered for text. Absolutely no text, letters, numbers, logos, watermarks or captions.")


def _image_engines() -> list:
    """The agent's own image chain (image.pipeline first, then playwright/api), as callables."""
    try:
        import lotus_config
        primary = (lotus_config.load().get("image") or {}).get("pipeline") or "playwright"
    except Exception:  # noqa: BLE001
        primary = "playwright"
    primary = os.environ.get("LOTUS_GEN_IMAGE_PIPELINE", primary)
    mods = {"playwright": "gemini_bot", "flow": "flow_video", "api": "gemini_api", "human": "gemini_bot_human"}
    order = [primary] + [e for e in ("playwright", "api") if e != primary]
    out = []
    for e in order:
        if e not in mods:
            continue
        try:
            mod = __import__(mods[e])
        except Exception as ex:  # noqa: BLE001
            log("generate", f"engine {e} unavailable: {ex}")
            continue
        if e == "api" and hasattr(mod, "is_available") and not mod.is_available():
            continue
        out.append((e, mod.create_image_and_download))
    return out


def generate_image(prompt: str, assets: Path, style: str = "") -> Path:
    """Make (once) an ad image for a scene prompt; cached by prompt in <brief dir>/<id>_assets/."""
    full = f"{prompt.strip().rstrip('.')}. {style or GEN_STYLE}"
    out = assets / f"gen_{key_of(full)}.png"
    if out.exists() and out.stat().st_size > 0:
        return out
    assets.mkdir(parents=True, exist_ok=True)
    for name, fn in _image_engines():
        log("generate", f"{name}: {prompt[:70]}...")
        try:
            got = fn(full, str(out), verbose=False)
        except Exception as ex:  # noqa: BLE001
            log("generate", f"{name} failed: {type(ex).__name__}: {ex}")
            continue
        if got and Path(got).exists() and Path(got).stat().st_size > 0:
            if Path(got) != out:
                shutil.move(str(got), out)
            return out
    raise RuntimeError(f"no image engine could generate: {prompt[:80]}")


def scene_media(s: dict, dur: float, job_dir: Path, bases: list[Path], assets: Path | None = None,
                style: str = "") -> dict:
    """A brief scene has "clip" (video), "image" (photo), "generate" (an image prompt
    LOTUS renders once with its image engine) or none of these (studio backdrop)."""
    if s.get("clip"):
        return {"kind": "video", "src": ingest_clip(resolve(s["clip"], bases), float(s.get("in", 0)), dur, job_dir),
                "fit": "cover"}
    if s.get("generate") and not s.get("image") and assets is not None and not os.environ.get("LOTUS_ADS_NO_GENERATE"):
        try:
            img = generate_image(s["generate"], assets, style)
            return {"kind": "image", "src": ingest_image(img, "cover", job_dir), "fit": "cover"}
        except Exception as ex:  # noqa: BLE001 - a failed image falls back to the studio look
            log("generate", f"falling back to studio backdrop: {ex}")
    if s.get("image"):
        fit = s.get("fit", "cover")
        return {"kind": "image", "src": ingest_image(resolve(s["image"], bases), fit, job_dir), "fit": fit}
    return {"kind": "studio", "src": None, "fit": "cover"}


def scene_card(card: dict | None, job_dir: Path, bases: list[Path], dur: float = 3.0) -> dict | None:
    """Creative card for a scene; a before/after split needs its "before" photo ingested."""
    if not card:
        return None
    card = dict(card)
    if card.get("type") == "split":
        card["before"] = ingest_image(resolve(card["before"], bases), "cover", job_dir)
    if card.get("type") == "formats":  # tiles play finished ads: trim each to the scene length
        card["items"] = [{**it, "src": ingest_clip(resolve(it["src"], bases), float(it.get("in", 0)), dur, job_dir)}
                         for it in card["items"]]
    return card


# ---------------------------------------------------------------- 1b. sound effects
#
# Short one-shots in lotus-ads/assets/sfx/<role>.wav (Pixabay, see SOURCES.json
# there). build_props places them on the beats the template already animates:
# a whoosh into every cut, pops on card items, a tick under the countdown, a
# hit on "agitate", a swipe on the before/after slider, typing under the review
# quote, a ding when the offer sticker lands and an impact on the end card.
# Levels sit ~2-4 dB under the music bed (see SFX_LEVEL); the whole mix is gain-normalised to
# -14 LUFS afterwards, so these are relative. Brief knobs: "sfx": false turns
# the layer off, "sfxVolume": 0.5 scales it.

SFX_DIR = ROOT / "assets" / "sfx"
# Tuned on the beverage smoke render 2026-11-02: these put each effect ~2-4 dB
# under the music bed it lands on (first 0.3 s RMS vs bed RMS). The first
# guess (~0.3) left them 9-14 dB under, i.e. masked.
SFX_LEVEL = {"whoosh": 0.60, "pop": 0.65, "tick": 0.45, "hit": 0.85, "swipe": 0.45,
             "type": 0.40, "ding": 0.70, "impact": 0.70}
# Seconds from file start to its loudest moment (measured 2026-11-02 after
# trimming lead silence). A sound is started this much early so its peak, not
# its first sample, lands on the visual beat.
SFX_PEAK = {"whoosh": 0.09, "pop": 0.0, "tick": 0.0, "hit": 0.14, "swipe": 0.14,
            "type": 0.0, "ding": 0.33, "impact": 0.33}


def ingest_sfx(role: str, job_dir: Path) -> str | None:
    srcs = sorted(SFX_DIR.glob(f"{role}.*"))
    if not srcs:
        return None
    s = srcs[0]
    out = job_dir / f"sfx_{role}_{key_of(str(s), s.stat().st_mtime)}.wav"
    if not out.exists():
        run([FF, "-v", "error", "-y", "-i", str(s), "-vn", "-ac", "2", "-ar", "48000",
             "-c:a", "pcm_s16le", str(out)])
    return str(out.relative_to(PUBLIC))


def schedule_sfx(brief: dict, scenes: list[dict], offer: dict, cta_start: float,
                 total: float, job_dir: Path, lint: list) -> list[dict]:
    if brief.get("sfx") is False:
        return []
    gain = float(brief.get("sfxVolume", 1.0))
    f = 1 / FPS
    hits: list[tuple[str, float, float | None, float]] = []  # role, at, dur, level scale
    for i, sc in enumerate(scenes):
        t0 = sc["startSec"]
        if i > 0:
            hits.append(("whoosh", t0, 0.7, 1.0))
        card = sc.get("card") or {}
        kind = card.get("type")
        items = card.get("items") or []
        if kind == "review":
            hits += [("pop", t0 + (4 + 3 * k) * f, 0.4, 0.6) for k in range(5)]
            q = card.get("quote") or ""
            if q:
                hits.append(("type", t0 + 10 * f, round(min(len(q) * 0.9 * f, sc["durationSec"] - 0.4), 2), 1.0))
        elif kind == "callouts":
            hits += [("pop", t0 + (6 + 9 * k) * f, 0.4, 1.0) for k in range(len(items))]
        elif kind == "checklist":
            hits += [("pop", t0 + (8 + 8 * k) * f, 0.4, 1.0) for k in range(len(items))]
        elif kind == "formats":
            hits += [("pop", t0 + (4 + 6 * k) * f, 0.4, 0.6) for k in range(len(items))]
        elif kind == "split":
            hits.append(("swipe", t0 + 0.45, 1.2, 1.0))
        elif kind == "countdown":
            hits.append(("tick", t0, round(sc["durationSec"], 2), 1.0))
        elif kind == "agitate":
            hits.append(("hit", t0, 1.2, 1.0))
    if offer.get("fromSec") is not None:
        hits.append(("ding", offer["fromSec"] + 0.4, 1.5, 1.0))  # after the cut whoosh, not stacked on it
    hits.append(("whoosh", cta_start, 0.7, 1.0))
    hits.append(("impact", cta_start + 0.1, 2.5, 1.0))
    out, missing = [], set()
    for role, beat, dur, scale in hits:
        at = beat - SFX_PEAK.get(role, 0.0)
        if at < 0 or at >= total - 0.05:
            continue
        rel = ingest_sfx(role, job_dir)
        if rel is None:
            missing.add(role)
            continue
        out.append({"src": rel, "at": round(at, 3), "volume": round(SFX_LEVEL[role] * scale * gain, 3),
                    "dur": dur})
    if missing:
        lint.append(f"sfx: no file for {', '.join(sorted(missing))} in {SFX_DIR}")
    return out


def ingest_music(src: Path, start: float, length: float, job_dir: Path) -> str:
    k = key_of(str(src), src.stat().st_mtime, start, round(length, 2))
    out = job_dir / f"music_{k}.wav"
    if not out.exists():
        run([FF, "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{length + 0.5:.3f}",
             "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(out)])
    return str(out.relative_to(PUBLIC))


# ---------------------------------------------------------------- 2. voice

def _gemini_key() -> str | None:
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"]
    f = Path.home() / ".lotus_auth" / "gemini_api_key.txt"
    if f.exists():
        for line in f.read_text().splitlines():
            if line.strip() and not line.strip().startswith("#"):
                return line.strip()
    return None


def tts(text: str, voice: dict, out_wav: Path) -> str:
    """Synthesize one line to a 48 kHz mono wav. Returns the provider actually used."""
    prov = voice.get("provider", "none")
    tmp = out_wav.with_suffix(".raw")
    try:
        if prov == "gemini":
            key = _gemini_key()
            if not key:
                raise RuntimeError("no Gemini API key")
            body = {
                "contents": [{"parts": [{"text": f"{voice.get('style', 'Read as a confident, upbeat ad voiceover')}: {text}"}]}],
                "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice.get("voice", "Charon")}}}},
            }
            model = voice.get("model", "gemini-3.8-flash-tts")
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                data=json.dumps(body).encode(), headers={"x-goog-api-key": key, "Content-Type": "application/json"})
            d = json.load(urllib.request.urlopen(req, timeout=120))
            tmp.write_bytes(base64.b64decode(d["candidates"][0]["content"]["parts"][0]["inlineData"]["data"]))
            run([FF, "-v", "error", "-y", "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", str(tmp), "-ar", "48000", str(out_wav)])
        elif prov == "elevenlabs":
            key = os.environ.get("ELEVENLABS_API_KEY")
            if not key:
                raise RuntimeError("ELEVENLABS_API_KEY not set")
            req = urllib.request.Request(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice['voice']}?output_format=mp3_44100_128",
                data=json.dumps({"text": text, "model_id": voice.get("model", "eleven_multilingual_v2")}).encode(),
                headers={"xi-api-key": key, "Content-Type": "application/json"})
            tmp.write_bytes(urllib.request.urlopen(req, timeout=120).read())
            run([FF, "-v", "error", "-y", "-i", str(tmp), "-ac", "1", "-ar", "48000", str(out_wav)])
        elif prov == "say":
            if sys.platform != "darwin":
                raise RuntimeError("the 'say' voice is macOS-only")
            run(["say", "-v", voice.get("voice", "Daniel"), "-r", str(voice.get("rate", 185)),
                 "--file-format=WAVE", "--data-format=LEI16@48000", "-o", str(out_wav), text])
        else:
            raise ValueError(f"unknown voice provider {prov!r}")
        return prov
    except Exception as e:  # noqa: BLE001 - any provider failure falls back to the offline voice
        if prov == "say" or not voice.get("fallback", True):
            raise
        log("voice", f"{prov} failed ({str(e)[:120]}); falling back to macOS say")
        return tts(text, {"provider": "say", "voice": voice.get("fallbackVoice", "Daniel")}, out_wav)
    finally:
        tmp.unlink(missing_ok=True)


def whisper_words(wav: Path) -> list[dict] | None:
    """Word timestamps from local whisper (LOTUS venv). None if unavailable."""
    py = os.environ.get("LOTUS_ADS_WHISPER_PY", PYTHON)
    if not Path(py).exists():
        return None
    code = (
        "import sys,json,whisper,numpy as np,wave\n"
        "w=wave.open(sys.argv[1]);a=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768\n"
        "m=whisper.load_model('small');r=m.transcribe(a,language='en',word_timestamps=True,fp16=False)\n"
        "print(json.dumps([{'w':x['word'].strip(),'s':x['start'],'e':x['end']} for s in r['segments'] for x in s['words']]))\n"
    )
    wav16 = wav.with_name(wav.stem + "_16k.wav")
    run([FF, "-v", "error", "-y", "-i", str(wav), "-ac", "1", "-ar", "16000", str(wav16)])
    try:
        r = subprocess.run([py, "-c", code, str(wav16)], capture_output=True, text=True, timeout=600)
        return json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else None
    finally:
        wav16.unlink(missing_ok=True)


# ---------------------------------------------------------------- 3. timing

def tokens(text: str) -> list[dict]:
    """'Tokyo to *Kyoto*' -> [{text, emphasis}]"""
    out = []
    for w in text.split():
        emph = w.startswith("*") or w.endswith("*") or w.rstrip(".,!?").endswith("*")
        out.append({"text": w.replace("*", ""), "emphasis": emph})
    return out


def chunk(words: list[dict], max_words: int = 3) -> list[list[dict]]:
    """Caption cards: up to 3 words, break after punctuation."""
    weak = {"a", "an", "the", "to", "for", "of", "in", "on", "at", "and", "or", "with", "your", "my", "by"}
    cards, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        end_here = len(cur) >= max_words or re.search(r"[.,!?:;—]$", w["text"])
        # never strand "for" / "the" at the end of a card: carry it to the next one
        if end_here and len(cur) > 1 and w["text"].lower() in weak and i + 1 < len(words):
            cards.append(cur[:-1])
            cur = [w]
            continue
        if end_here:
            cards.append(cur)
            cur = []
    if cur:
        cards.append(cur)
    return cards


def time_cards(words: list[dict], t0: float, t1: float) -> list[dict]:
    """Spread cards over [t0, t1] by word count; stagger words inside each card."""
    cards = chunk(words)
    weights = [len(c) + 0.6 for c in cards]
    span, t, out = t1 - t0, t0, []
    for c, wt in zip(cards, weights):
        d = span * wt / sum(weights)
        step = min(0.11, d / (len(c) + 1))
        out.append({"start": round(t, 3), "end": round(t + d, 3),
                    "words": [{**w, "start": round(t + i * step, 3), "end": round(t + d, 3)} for i, w in enumerate(c)]})
        t += d
    return out


def cards_from_whisper(line_words: list[dict], ww: list[dict], offset: float, line_end: float) -> list[dict]:
    """Use whisper word starts for the brief's words (matched by order)."""
    cards = chunk(line_words)
    starts = [offset + x["s"] for x in ww]
    out, k = [], 0
    for c in cards:
        ws = []
        for w in c:
            s = starts[k] if k < len(starts) else (ws[-1]["start"] + 0.25 if ws else offset)
            ws.append({**w, "start": round(s, 3)})
            k += 1
        out.append({"words": ws, "start": ws[0]["start"]})
    for i, c in enumerate(out):
        c["end"] = round(out[i + 1]["start"] if i + 1 < len(out) else line_end, 3)
        for w in c["words"]:
            w["end"] = c["end"]
    return out


# ---------------------------------------------------------------- 4/5. render + finish

def _peak_limit(x, ceiling: float, sr: int = 48000):
    """Look-ahead brickwall limiter on float samples (n, ch). Gain only dips
    where |x| would exceed `ceiling`: 5 ms attack (look-ahead), 80 ms release.
    Needed because SFX transients (whoosh + ding on a cut) otherwise set the
    true peak and hold the whole ad 1-2 dB under the LUFS target."""
    import numpy as np
    from scipy.ndimage import minimum_filter1d
    from scipy.signal import lfilter
    peak = np.abs(x).max(axis=1)
    need = np.minimum(1.0, ceiling / np.maximum(peak, 1e-9))
    la = int(sr * 0.005)
    g = minimum_filter1d(need, size=2 * la + 1, mode="nearest")
    # release: one-pole smoothing upward only (min with the instant need keeps attack exact)
    a = np.exp(-1.0 / (sr * 0.080))
    sm = lfilter([1 - a], [1, -a], g, zi=[g[0] * a])[0]
    g = np.minimum(g, sm)
    return x * g[:, None]


def loudnorm(src: Path, dst: Path) -> dict:
    """Gain to the LUFS target with a peak limiter so the true-peak ceiling holds.
    (ffmpeg's loudnorm drops into dynamic mode on short ads and misses the target;
    plain linear gain capped by true peak let a single SFX transient hold whole ads
    at -15/-16 LUFS. The bundled ffmpeg has no limiter filter, so it is numpy.)"""
    import numpy as np
    import wave
    t = LOUDNESS
    m = measure(src)
    gain = t["I"] - m["lufs"]
    tmp = dst.with_suffix(".lim.wav")
    run([FF, "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(tmp)])
    with wave.open(str(tmp)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).reshape(-1, 2).astype(np.float64) / 32768
    x *= 10 ** (gain / 20)
    ceiling = 10 ** ((t["TP"] - 0.7) / 20)  # sample-peak ceiling with headroom for inter-sample peaks
    y = _peak_limit(x, ceiling)
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype(np.int16).tobytes())
    run([FF, "-v", "error", "-y", "-i", str(src), "-i", str(tmp), "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dst)])
    tmp.unlink(missing_ok=True)
    out = measure(dst)
    out["gain_db"] = round(gain, 2)
    return out


def measure(path: Path) -> dict:
    p = subprocess.run([FF, "-hide_banner", "-i", str(path), "-vn", "-af", "loudnorm=print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True, env=FF_ENV)
    m = json.loads(re.findall(r"\{[^{}]*\}", p.stderr)[-1])
    return {"lufs": float(m["input_i"]), "true_peak": float(m["input_tp"])}


def qc(path: Path, fmt: str, want_dur: float) -> dict:
    r = run([FP, "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate",
             "-show_entries", "format=duration,size", "-of", "json", str(path)])
    d = json.loads(r.stdout)
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    a = next((s for s in d["streams"] if s["codec_type"] == "audio"), None)
    W, H = {"9x16": (1080, 1920), "1x1": (1080, 1080), "4x5": (1080, 1350), "16x9": (1920, 1080)}[fmt]
    dur = float(d["format"]["duration"])
    issues = []
    if (v["width"], v["height"]) != (W, H):
        issues.append(f"size {v['width']}x{v['height']} != {W}x{H}")
    if abs(dur - want_dur) > 0.1:
        issues.append(f"duration {dur:.2f}s != {want_dur:.2f}s")
    if v["codec_name"] != "h264":
        issues.append(f"video codec {v['codec_name']}")
    if not a or a["codec_name"] != "aac":
        issues.append("no AAC audio")
    return {"width": v["width"], "height": v["height"], "duration": round(dur, 2), "fps": v["r_frame_rate"],
            "size_mb": round(int(d["format"]["size"]) / 1e6, 2), "issues": issues}


def poster(path: Path, at: float, out: Path) -> None:
    run([FF, "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1", "-vf", "scale=-2:480", str(out)])


# ---------------------------------------------------------------- main

def build_props(brief: dict, variant: dict, fmt: str, job_dir: Path, voice_cache: dict, lint: list,
                bases: list[Path], assets: Path | None = None) -> dict:
    scenes_in = brief["scenes"]
    texts = variant.get("scenes_text") or [s.get("text", "") for s in scenes_in]
    voice = {**brief.get("voice", {"provider": "none"}), **variant.get("voice", {})}
    use_vo = voice.get("provider", "none") != "none"
    hook_text = variant.get("hook", brief.get("hook", ""))
    end_sec = brief.get("endCardSec", 3.0)

    # VO lines (scene 0 speaks the hook). Cached per (line, voice) across formats.
    vo_lines = []
    if use_vo:
        for i, s in enumerate(scenes_in):
            line = (hook_text if i == 0 else texts[i]).replace("*", "")
            if not line.strip():
                vo_lines.append(None)
                continue
            k = key_of(line, voice)
            if k not in voice_cache:
                wav = job_dir / f"vo_{k}.wav"
                used = tts(line, voice, wav) if not wav.exists() else voice.get("provider")
                voice_cache[k] = {"wav": wav, "dur": probe_duration(wav), "provider": used,
                                  "words": None}
            vo_lines.append(voice_cache[k])

    # Scene timeline. With VO a scene stretches to fit its line.
    t, scenes, captions, vo_segments = 0.0, [], [], []
    for i, s in enumerate(scenes_in):
        dur = float(s["dur"])
        if use_vo and vo_lines[i]:
            dur = max(dur, vo_lines[i]["dur"] + 0.35)
        last = i == len(scenes_in) - 1
        clip_dur = dur + (end_sec if last else 0)
        scenes.append({**scene_media(s, clip_dur, job_dir, bases, assets, brief.get("imageStyle", "")),
                       "big": s.get("big"), "motion": s.get("motion"), "card": scene_card(s.get("card"), job_dir, bases, clip_dur),
                       "startSec": round(t, 3), "durationSec": round(clip_dur, 3),
                       "focusX": s.get("focusX", 0.5), "focusY": s.get("focusY", 0.5)})
        words = tokens(texts[i]) if i > 0 else []
        if words:
            if use_vo and vo_lines[i]:
                vl = vo_lines[i]
                if vl["words"] is None:
                    vl["words"] = whisper_words(vl["wav"]) or []
                if vl["words"]:
                    captions += cards_from_whisper(words, vl["words"], t + 0.1, t + dur - 0.05)
                else:
                    captions += time_cards(words, t + 0.1, t + 0.1 + vl["dur"])
            else:
                captions += time_cards(words, t + 0.15, t + dur - 0.1)
            wps = len(words) / max(dur - 0.25, 0.1)
            if wps > MAX_WPS:
                lint.append(f"{variant['id']}: scene {i + 1} has {len(words)} words in {dur:.1f}s "
                            f"({wps:.1f} w/s > {MAX_WPS}) - shorten the line or lengthen the shot")
        if use_vo and vo_lines[i]:
            vo_segments.append([round(t + 0.1, 3), round(t + 0.1 + vo_lines[i]["dur"], 3)])
        t += dur
    total = t + end_sec

    # One VO track: lines placed at their scene start + 0.1 s.
    vo_rel = None
    if use_vo:
        k = key_of([str(v["wav"]) if v else None for v in vo_lines], [x[0] for x in vo_segments])
        vo_mix = job_dir / f"vo_mix_{k}.wav"
        if not vo_mix.exists():
            ins, filt, n = [], [], 0
            for (seg, v) in zip(vo_segments, [v for v in vo_lines if v]):
                ins += ["-i", str(v["wav"])]
                filt.append(f"[{n}:a]adelay={int(seg[0] * 1000)}:all=1[a{n}]")
                n += 1
            filt.append("".join(f"[a{j}]" for j in range(n)) + f"amix=inputs={n}:normalize=0,apad=whole_dur={total:.3f}[out]")
            run([FF, "-v", "error", "-y", *ins, "-filter_complex", ";".join(filt), "-map", "[out]", "-ar", "48000", str(vo_mix)])
        vo_rel = str(vo_mix.relative_to(PUBLIC))

    music = brief.get("music") or {}
    music_rel = ingest_music(resolve(music["src"], bases), float(music.get("start", 0)), total, job_dir) if music.get("src") else None
    cta = {**brief["cta"], **variant.get("cta", {})}
    offer = {**(brief.get("offer") or {}), **(variant.get("offer") or {})}
    offer.setdefault("chips", [])
    if any(offer.get(x) for x in ("price", "badge", "rating")) and len(scenes) > 1:
        # the offer sticker rides the last body scene unless the brief says which scene
        at = int(offer.pop("fromScene", len(scenes) - 1))
        offer["fromSec"] = scenes[max(1, min(at, len(scenes) - 1))]["startSec"]
    offer.pop("fromScene", None)
    template = brief.get("template", "bold")
    if template not in TEMPLATES:
        raise ValueError(f"template {template!r}: pick one of {', '.join(TEMPLATES)}")
    sfx = schedule_sfx(brief, scenes, offer, round(total - end_sec, 3), total, job_dir, lint)
    hook_dur = scenes[0]["durationSec"] if len(scenes) > 1 else min(2.5, total)
    if len(hook_text.split()) / max(hook_dur, 0.1) > MAX_WPS:
        lint.append(f"{variant['id']}: hook is {len(hook_text.split())} words in {hook_dur:.1f}s - too long to read")
    return {
        "format": fmt, "fps": FPS, "template": template, "panelShape": brief.get("panelShape", "phone"),
        "brand": {"text": "#FFFFFF", **brief["brand"], "headlineFont": brief["brand"].get("headlineFont"),
                  "logo": ingest_image(resolve(brief["brand"]["logo"], bases), "contain", job_dir)
                  if brief["brand"].get("logo") else None},
        "offer": offer,
        "hook": {"text": hook_text, "kicker": variant.get("kicker", brief.get("kicker")), "durationSec": hook_dur},
        "scenes": scenes, "captions": captions,
        "cta": {"headline": cta["headline"], "button": cta["button"], "sub": cta.get("sub"), "startSec": round(total - end_sec, 3)},
        "audio": {"music": music_rel, "musicVolume": music.get("volume", 0.6), "vo": vo_rel,
                  "duckVolume": music.get("duckVolume", 0.16), "voSegments": vo_segments,
                  "sfx": sfx},
        "durationSec": round(total, 3),
        "showSafeZones": False,
    }


def write_review(run_dir: Path, brief: dict, results: list[dict], lint: list[str]) -> None:
    rows = []
    for r in results:
        q = r["qc"]
        bad = q["issues"] or abs(r["loudness"]["lufs"] - LOUDNESS["I"]) > 1
        rows.append(f"""<figure class="ad f{r['format']}"><video src="{r['file']}" poster="{r['poster']}" controls preload="none" playsinline></video>
<figcaption><b>{r['variant']}</b> · {r['format'].replace('x', ':')}<br>{q['width']}×{q['height']} · {q['duration']}s · {r['loudness']['lufs']:.1f} LUFS · {q['size_mb']} MB
<br><span class="pl">{' · '.join(r['placements'])}</span>{'<br><span class="bad">' + '; '.join(q['issues']) + '</span>' if bad else ''}</figcaption></figure>""")
    lint_html = "".join(f"<li>{x}</li>" for x in lint) or "<li>none</li>"
    (run_dir / "index.html").write_text(f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{brief['brand']['name']} ads</title>
<style>body{{margin:0;padding:24px;background:#0d0f12;color:#e8eaed;font:15px/1.45 -apple-system,system-ui,sans-serif}}
h1{{margin:0 0 4px}}.grid{{display:flex;flex-wrap:wrap;gap:22px;align-items:flex-start}}figure{{margin:0;background:#171a1f;border-radius:12px;padding:10px}}
video{{display:block;border-radius:8px;background:#000;height:420px;max-width:100%}}.f16x9 video{{height:auto;width:560px}}.f1x1 video{{width:420px;height:420px}}
figcaption{{margin-top:8px;font-size:13px;color:#aab}}.pl{{color:#7c8}}.bad{{color:#f66}}</style>
<h1>{brief['brand']['name']}</h1><p>{len(results)} creatives · rendered {time.strftime('%Y-%m-%d %H:%M')} · loudness target {LOUDNESS['I']} LUFS</p>
<p><b>Copy-fit warnings</b></p><ul>{lint_html}</ul><div class="grid">{''.join(rows)}</div>""")


def run_brief(brief_path: Path, *, formats: list[str] | None = None, variants: list[str] | None = None,
              safe_zones: bool = False, dry_run: bool = False, out_dir: Path | None = None,
              on_event=None, should_cancel=None) -> dict:
    """Render every variant x format of a brief. Returns the manifest dict.

    on_event(dict) receives every log line plus progress events; should_cancel() is
    polled between stages and while rendering (the renderer is killed on cancel)."""
    brief_path = Path(brief_path).expanduser().resolve()
    brief = json.loads(brief_path.read_text())
    bid = brief["id"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", bid):
        raise ValueError(f"brief id {bid!r}: use letters, digits, - and _ only")
    # Relative paths: the brief's folder, the LOTUS project folder above an Ads/ dir, then lotus-ads/.
    bases = [brief_path.parent, brief_path.parent.parent, ROOT]
    formats = formats or brief.get("formats", ["9x16", "1x1", "16x9"])
    vlist = brief.get("variants") or [{"id": "main"}]
    if variants:
        vlist = [v for v in vlist if v["id"] in variants]
    if out_dir is None:
        out_dir = ROOT / "out" / bid if ROOT in brief_path.parents else brief_path.parent / bid
    run_dir = Path(out_dir)
    job_dir = PUBLIC / "jobs" / bid
    job_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "_raw").mkdir(parents=True, exist_ok=True)
    cancelled = should_cancel or (lambda: False)
    if on_event:
        _listeners.append(on_event)
    try:
        return _run(brief, bid, formats, vlist, bases, run_dir, job_dir, safe_zones, dry_run, cancelled)
    finally:
        if on_event:
            _listeners.remove(on_event)


def _run(brief, bid, formats, vlist, bases, run_dir, job_dir, safe_zones, dry_run, cancelled) -> dict:
    total_ads = len(vlist) * len(formats)
    log("brief", f"{bid}: {len(vlist)} variant(s) x {len(formats)} format(s) = {total_ads} ads", total=total_ads)
    jobs, lint, voice_cache = [], [], {}
    for v in vlist:
        for fmt in formats:
            if cancelled():
                raise Cancelled()
            props = build_props(brief, v, fmt, job_dir, voice_cache, lint if fmt == formats[0] else [], bases,
                                bases[0] / f"{bid}_assets")
            props["showSafeZones"] = safe_zones
            name = f"{bid}_{v['id']}_{fmt}"
            (run_dir / "_raw" / f"{name}.props.json").write_text(json.dumps(props, indent=1))
            jobs.append({"props": props, "out": str(run_dir / "_raw" / f"{name}.mp4"), "name": name,
                         "variant": v["id"], "format": fmt})
    log("timing", f"props built; {len(lint)} copy-fit warning(s)", lint=lint)
    for x in lint:
        log("lint", x)
    if dry_run:
        return {"brief": bid, "dry_run": True, "lint": lint, "ads": [j["name"] for j in jobs]}

    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js not found on PATH - install Node 20+ to render ads")
    if not (ROOT / "node_modules").exists():
        raise RuntimeError(f"run `npm install` in {ROOT} first")
    jobs_file = run_dir / "_raw" / "jobs.json"
    jobs_file.write_text(json.dumps({"jobs": [{"props": j["props"], "out": j["out"]} for j in jobs]}))
    p = subprocess.Popen([node, str(ROOT / "pipeline/render.mjs"), str(jobs_file)], cwd=ROOT,
                         stdout=subprocess.PIPE, text=True)
    try:
        for line in p.stdout:  # type: ignore[union-attr]
            if cancelled():
                raise Cancelled()
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e["event"] == "bundled":
                log("render", f"bundled in {e['ms'] / 1000:.1f}s")
            elif e["event"] == "progress":
                for cb in list(_listeners):
                    cb({"stage": "progress", "job": e["job"], "name": jobs[e["job"]]["name"], "pct": e["pct"]})
            elif e["event"] == "rendered":
                log("render", f"{jobs[e['job']]['name']} done in {e['ms'] / 1000:.1f}s", rendered=e["job"])
            elif e["event"] == "retry":
                log("render", f"{jobs[e['job']]['name']} attempt {e['attempt']} failed: {e['error'][:140]}")
            elif e["event"] == "failed":
                jobs[e["job"]]["failed"] = True
                log("render", f"{jobs[e['job']]['name']} FAILED after 3 attempts")
    finally:
        if p.poll() is None and cancelled():
            p.kill()
    code = p.wait()
    if code not in (0, 2):
        raise RuntimeError(f"renderer crashed (exit {code})")
    failed = [j["name"] for j in jobs if j.get("failed")]
    jobs = [j for j in jobs if not j.get("failed")]

    results = []
    for j in jobs:
        if cancelled():
            raise Cancelled()
        final = run_dir / f"{j['name']}.mp4"
        loud = loudnorm(Path(j["out"]), final)
        q = qc(final, j["format"], j["props"]["durationSec"])
        post = run_dir / f"{j['name']}.jpg"
        poster(final, min(1.2, j["props"]["durationSec"] / 3), post)
        results.append({"name": j["name"], "variant": j["variant"], "format": j["format"], "file": final.name,
                        "poster": post.name, "placements": PLACEMENTS[j["format"]], "loudness": loud, "qc": q})
        log("finish", f"{final.name}: {q['width']}x{q['height']} {q['duration']}s {loud['lufs']:.1f} LUFS "
                      f"TP {loud['true_peak']:.1f}" + (f"  ISSUES: {q['issues']}" if q["issues"] else ""))
    # A partial re-render (some variants/formats) keeps the other ads already on disk.
    order = {f"{bid}_{v['id']}_{f}": i for i, (v, f) in enumerate(
        (v, f) for v in (brief.get("variants") or [{"id": "main"}]) for f in brief.get("formats", ["9x16", "1x1", "16x9"]))}
    mf_path = run_dir / "manifest.json"
    if mf_path.exists():
        try:
            fresh = {r["name"] for r in results}
            kept = [a for a in json.loads(mf_path.read_text()).get("ads", [])
                    if a["name"] not in fresh and a["name"] in order and (run_dir / a["file"]).exists()]
            results = sorted(results + kept, key=lambda a: order.get(a["name"], 999))
        except (OSError, json.JSONDecodeError, KeyError):
            pass
    manifest = {"brief": bid, "brand": brief["brand"]["name"], "rendered": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "loudness_target": LOUDNESS, "lint": lint, "failed": failed, "ads": results}
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=1))
    write_review(run_dir, brief, results, lint)
    log("done", f"{len(results)} ads -> {run_dir}" + (f"; FAILED: {failed}" if failed else ""), out=str(run_dir))
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("brief", type=Path)
    ap.add_argument("--formats", help="comma list, default from brief")
    ap.add_argument("--variants", help="comma list of variant ids, default all")
    ap.add_argument("--out", type=Path, help="output folder (default: <brief dir>/<id>, or lotus-ads/out/<id>)")
    ap.add_argument("--safe-zones", action="store_true", help="draw the platform safe zone (review renders)")
    ap.add_argument("--dry-run", action="store_true", help="build props + lint, don't render")
    a = ap.parse_args()
    m = run_brief(a.brief, formats=a.formats.split(",") if a.formats else None,
                  variants=a.variants.split(",") if a.variants else None,
                  safe_zones=a.safe_zones, dry_run=a.dry_run, out_dir=a.out)
    return 2 if m.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())

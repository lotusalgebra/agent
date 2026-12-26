"""Offline test for lotus_film (phase 3): gates, voice guard, file serving, Publish hand-off.
Stubs claude -p and the skill scripts, so it needs nothing running and spends nothing.
    venv/bin/python tests/test_film.py
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lotus_film as lf          # noqa: E402
import lotus_publish as pub      # noqa: E402

ok = fail = 0


def check(name, cond):
    global ok, fail
    ok, fail = ok + bool(cond), fail + (not cond)
    print(("PASS " if cond else "FAIL ") + name)


def wait(proj, until, t=10):
    end = time.time() + t
    while time.time() < end:
        if proj.name not in lf._running and until(lf.load(proj)):
            return lf.load(proj)
        time.sleep(0.05)
    return lf.load(proj)


tmp = Path(tempfile.mkdtemp())
lf.root = lambda: tmp
calls, claude_prompts = [], []
SCRIPT = {"title": "Test", "takes": [{"take": "T01_open", "lines": [{"id": 1, "text": "क", "spoken": "क", "hero": "x", "typed": ""}]},
                                     {"take": "T02_end", "lines": [{"id": 2, "text": "ख", "spoken": "ख", "hero": "y", "typed": ""}]}]}


def fake_run(proj, script, *args, py=True):
    calls.append(script)
    proj = Path(proj)
    if script == "new_project.py":
        d = Path(args[0]); d.mkdir(parents=True)
        (d / "script.json").write_text("{}"); (d / "map.json").write_text("{}")
        return "created"
    if script == "make_beats.py":
        (proj / "beats.md").write_text("# beats\n| 1 | क |")
        return "beats.md: 2 beats, 0 warning(s)"
    if script == "tts_say.py":
        t = proj / "audio" / "takes"; t.mkdir(parents=True, exist_ok=True)
        only = args[args.index("--only") + 1].split(",") if "--only" in args else ["T01_open", "T02_end"]
        for k in only:
            (t / f"{k}.wav").write_bytes(b"scratch-" + k.encode())
    if script == "build_narration.py":
        (proj / "audio" / "timing.json").write_text(json.dumps({"total_duration": 6, "segments": [{"start": 1, "end": 2}, {"start": 3, "end": 4}]}))
    if script == "render.py" and "--probe" in args:
        p = proj / "out" / "probe"; p.mkdir(parents=True, exist_ok=True)
        from PIL import Image
        for ts in args[args.index("--probe") + 1].split(","):
            Image.new("RGB", (72, 128)).save(p / f"t{float(ts):07.2f}.png")
    if script == "render.py" and "--out" in args:
        out = proj / args[args.index("--out") + 1]; out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(b"mp4")
    return "ok"


def fake_claude(proj, prompt):
    claude_prompts.append(prompt)
    if "scene.py" in prompt:
        (proj / "scene.py").write_text("# scene")
    else:
        (proj / "script.json").write_text(json.dumps(SCRIPT, ensure_ascii=False))
    return "done"


lf._run, lf._claude_write = fake_run, fake_claude
prepared = []
pub_prepare_real = pub.prepare
pub.prepare = lambda v: prepared.append(v) or {"id": 42}

# 1. create → writing → beats gate
f = lf.create("How the S-400 works", title="S400 Test")
proj = Path(f["folder"])
check("slug from title", f["slug"] == "S400Test" and proj.name == "S400Test_Film")
st = wait(proj, lambda s: s.get("gate") == "beats")
check("reaches beats gate", st.get("gate") == "beats" and not st.get("error"))
check("template map removed", not (proj / "map.json").exists())
check("script prompt asks for Hindi + sources", "Devanagari" in claude_prompts[0] and "source" in claude_prompts[0])
check("summary carries beats.md", "beats" in lf.summary(proj).get("beats_md", ""))
try:
    lf.create("How the S-400 works", title="S400 Test"); check("duplicate film refused", False)
except ValueError:
    check("duplicate film refused", True)

# 2. revise beats with notes
lf.revise("S400Test", "shorter hook")
st = wait(proj, lambda s: s.get("gate") == "beats")
check("revise passes notes to claude", "shorter hook" in claude_prompts[-1] and st.get("gate") == "beats")

# 2b. upload your own take at the beats gate (real audio through ffmpeg)
import io, wave  # noqa: E402
buf = io.BytesIO()
with wave.open(buf, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100); w.writeframes(b"\x01\x00" * 4410)
my_take = buf.getvalue()
st = lf.upload_take("S400Test", "T01_open", "my take.wav", my_take)
check("upload at beats → own", [t["state"] for t in st["takes"]] == ["own", "missing"])
check("takes carry the lines to read", st["takes"][0]["spoken"] == ["क"])
for bad_take, name, data in (("T09_nope", "a.wav", my_take), ("T01_open", "a.exe", my_take),
                             ("T01_open", "a.wav", b""), ("T01_open", "a.wav", b"not audio")):
    try:
        lf.upload_take("S400Test", bad_take, name, data); check(f"upload refused: {bad_take} {name} {len(data)}", False)
    except ValueError:
        check(f"upload refused: {bad_take} {name} {len(data)}", True)
uploaded = lf._sha(proj / "audio" / "takes" / "T01_open.wav")

# 3. approve beats → build → look gate
lf.approve("S400Test")
st = wait(proj, lambda s: s.get("gate") == "look" or s.get("error"))
check("reaches look gate", st.get("gate") == "look" and not st.get("error"))
check("scratch only for the missing take", st.get("voice") == "scratch" and len(lf.load(proj)["scratch_hashes"]) == 1)
check("uploaded take not overwritten", lf._sha(proj / "audio" / "takes" / "T01_open.wav") == uploaded)
check("look sheet + draft made", (proj / st["look_sheet"]).is_file() and (proj / st["draft"]).is_file())
check("build order", calls.index("tts_say.py") < calls.index("split_takes.py") < calls.index("build_narration.py"))
check("no map → make_map skipped", "make_map.py" not in calls)

# 4. approve look → voice gate; scratch takes refused
lf.approve("S400Test")
st = lf.summary(proj)
check("voice gate + recording script", st["gate"] == "voice" and (proj / "RECORDING_SCRIPT.md").is_file())
check("takes read own + scratch", [t["state"] for t in st["takes"]] == ["own", "scratch"])
try:
    lf.approve("S400Test"); check("scratch voice refused", False)
except ValueError:
    check("scratch voice refused", True)

# 5. user records one take; the other still scratch → refused; then both → final
(proj / "audio" / "takes" / "T01_open.wav").write_bytes(b"my-voice-1")
check("one own, one scratch", [t["state"] for t in lf.voice_status(proj)] == ["own", "scratch"])
try:
    lf.approve("S400Test"); check("partial voice refused (early)", False)
except ValueError:
    check("partial voice refused (early)", True)
try:
    lf.approve("S400Test"); check("partial voice refused", False)
except ValueError:
    check("partial voice refused", True)
(proj / "audio" / "takes" / "T02_end.wav").write_bytes(b"my-voice-2")
lf.approve("S400Test")
st = wait(proj, lambda s: s.get("gate") == "final" or s.get("error"))
check("reaches final gate with own voice", st.get("gate") == "final" and st.get("voice") == "own")
check("final mp4 + mix", (proj / st["final"]).is_file() and "mix_soundtrack.py" in calls)

# 6. file serving stays inside the film
check("serves the final", lf.file_path("S400Test", st["final"]).is_file())
for bad in ("../../etc/passwd", "lotus_film.py", "/etc/hosts", "audio/takes/T01_open.wav"):
    try:
        lf.file_path("S400Test", bad); check(f"refuses {bad}", False)
    except ValueError:
        check(f"refuses {bad}", True)

# 7. approve final → Publish queue
lf.approve("S400Test")
st = lf.load(proj)
check("sent to Publish", prepared == [str(proj / "out" / "S400Test.mp4")] and st.get("post_id") == 42)

# 8. lotus_publish.prepare refuses a film still on the scratch voice
pub.prepare = pub_prepare_real
lf._save(proj, voice="scratch")
try:
    pub.prepare(str(proj / "out" / "S400Test.mp4"), draft_copy=False); check("publish guard on scratch film", False)
except ValueError as e:
    check("publish guard on scratch film", "scratch" in str(e))

# 9. claude writes are confined to the film folder
seen = {}
lf._claude_write = lf.__dict__["_claude_write"]
import importlib  # noqa: E402
lf2 = importlib.reload(lf)
lf2._pub._claude = lambda prompt, allowed, timeout, cwd: seen.update(allowed=allowed) or [{"type": "result", "result": "ok"}]
lf2._claude_write(proj, "x")
check("writes scoped to folder", f"Write(/{proj}/**)" in seen["allowed"] and "Write" not in seen["allowed"] and "Bash" not in " ".join(seen["allowed"]))

print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)

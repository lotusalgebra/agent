"""Offline test for phase 2: credits ledger + cap, stats checkpoints, vidIQ YouTube comment replies.

    venv/bin/python tests/test_publish_phase2.py

No Claude, no vidIQ, no LLM: everything external is stubbed; DBs are temp files.
"""
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lotus_publish as lp   # noqa: E402
import lotus_social as ls    # noqa: E402

tmp = Path(tempfile.mkdtemp())
lp.DB_PATH = tmp / "publish.db"
lp.CONFIG_PATH = tmp / "cfg.json"
lp.CONFIG_PATH.write_text(json.dumps({"publish": {"youtube_account_id": "UCX", "instagram_account_id": "IG1"}}))
ls.DB_PATH = tmp / "social.db"
ls.Path = type('P', (), {'home': staticmethod(lambda: tmp)})  # keep the raw dump in tmp
ok = 0


def check(cond, what):
    global ok
    assert cond, what
    ok += 1
    print("PASS", what)


# ── ledger + cap (exercise the real reserve path, stub only the Claude run) ──
ran = []
lp._claude = lambda prompt, allowed, timeout=0, cwd=None: (ran.append(allowed) or [
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": allowed[0] if allowed else "",
                                                    "input": json.loads(prompt.split("\n")[1])}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": '{"ok": true}'}]}}])
check(lp.settings()["stats_enabled"] is False and lp.settings()["monthly_credit_cap"] == 150, "defaults: stats off, cap 150")
lp.vidiq_call("vidiq_video_stats", {"videoId": "abc", "granularity": "daily"}, purpose="t")
check(lp.credits_used_this_month() == 5, "paid call booked 5 credits")
lp.vidiq_call("vidiq_social_post_status", {"postId": "x"})
check(lp.credits_used_this_month() == 5, "free call books nothing")
lp.set_settings({"monthly_credit_cap": 8})
try:
    lp.vidiq_call("vidiq_video_stats", {"videoId": "abc", "granularity": "daily"}); check(False, "cap refuses")
except RuntimeError as e:
    check("cap reached" in str(e) and len(ran) == 2, "cap refuses before the call runs")
try:
    lp.vidiq_call("vidiq_generate_video", {}); check(False, "unknown tool refused")
except ValueError:
    check(True, "tool off the allowlist refused")
lp.set_settings({"monthly_credit_cap": 150})

# ── ID extraction from a post status ──
st = {"destinations": [{"platform": "YOUTUBE", "status": "published", "url": "https://youtube.com/shorts/AbCdEfGhIjK"},
                       {"platform": "INSTAGRAM", "status": "published", "platformPostId": "17999"}]}
check(lp._extract_ids(st) == {"yt_video_id": "AbCdEfGhIjK", "ig_media_id": "17999"}, "ids from status")

# ── stats checkpoints ──
video = tmp / "v.mp4"; video.write_bytes(b"x")
lp._probe = lambda v: {"width": 1080, "height": 1920, "duration_s": 60.0}
p = lp.prepare(str(video), draft_copy=False)
pub = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat(timespec="seconds")
lp._set(p["id"], status="published", published_at=pub, yt_video_id="AbCdEfGhIjK", ig_media_id="17999", yt_title="T")
check(lp._due_stats() == [], "stats off -> nothing due")
lp.set_settings({"stats_enabled": True})
check(lp._due_stats() == [(p["id"], 24)], "24h checkpoint due at 25h, 7d not yet")
calls = []
real_call = lp.vidiq_call
lp.vidiq_call = lambda tool, args, timeout=0, purpose="": calls.append((tool, args)) or {"views": 100}
lp._summarise = lambda *a: "doing fine"
lp.tick()
check([c[0] for c in calls] == ["vidiq_video_stats", "vidiq_instagram_my_post_analytics"], "tick takes YT + IG stats")
check(calls[1][1] == {"platformPostIds": ["17999"], "platformAccountId": "IG1"}, "IG stats args")
s0 = lp.stats_for(p["id"])
check(len(s0) == 1 and s0[0]["summary"] == "doing fine" and s0[0]["youtube"] == {"views": 100}, "checkpoint stored")
calls.clear(); lp.tick()
check(calls == [], "checkpoint not taken twice")

# ── YouTube comments via vidIQ ──
ls.lotus_mcp.configured = lambda name: False
check(ls._via_vidiq("youtube") and not ls._via_vidiq("instagram"), "YouTube routes via vidIQ when MCP unset")
# real vidiq_video_comments shape (captured 2026-12-12)
threads = {"channelId": "UCX", "comments": [
    {"commentId": "c1", "videoId": "AbCdEfGhIjK", "videoTitle": "TAC-50", "replyCount": 0,
     "topComment": {"author": "@a", "text": "How far was it?", "publishedAt": "2026-12-12T10:00:00Z", "byChannelOwner": False}},
    {"commentId": "c2", "videoId": "AbCdEfGhIjK", "videoTitle": "TAC-50",
     "topComment": {"author": "@techenginelab", "text": "ours", "byChannelOwner": True}},
    {"commentId": "c3", "videoId": "AbCdEfGhIjK", "videoTitle": "TAC-50", "replyCount": 1,
     "topComment": {"author": "@b", "text": "nice", "byChannelOwner": False},
     "replies": [{"commentId": "c3.r1", "author": "@techenginelab", "text": "thanks", "byChannelOwner": True}]},
    {"commentId": "c4", "videoId": "ZZZZZZZZZZZ", "videoTitle": "Other",
     "topComment": {"author": "@spam", "text": "buy followers http://x", "byChannelOwner": False}}]}
calls.clear()
lp.vidiq_call = lambda tool, args, timeout=0, purpose="": calls.append((tool, args)) or (
    threads if tool == "vidiq_video_comments" else {"replyId": "R9"})
ls._draft_batch = lambda platform, media, comments: {
    c["id"]: {"reply": None if "http" in c["text"] else "3,540 metres!", "why": "spam"} for c in comments}
r = ls.fetch_and_draft("youtube")
check(r["new_comments"] == 2 and r["drafted"] == 1 and r["skipped"] == 1, f"fetch: own + answered skipped, spam skipped ({r})")
check(calls[0] == ("vidiq_video_comments", {"channelId": "UCX", "order": "time", "maxResult": 50}), "one channel-wide fetch")
pend = ls.list_drafts("pending")
check(len(pend) == 1 and pend[0]["comment_id"] == "c1" and pend[0]["media_id"] == "AbCdEfGhIjK", "draft queued for c1")
calls.clear()
r2 = ls.fetch_and_draft("youtube")
check(r2["new_comments"] == 0, "same comments not drafted twice")
d = ls.approve(pend[0]["id"])
check(d["status"] == "posted" and d["reply_id"] == "R9", "approve posts via vidIQ")
check(calls[-1] == ("vidiq_reply_to_comment", {"channelId": "UCX", "videoId": "AbCdEfGhIjK",
                                               "parentCommentId": "c1", "text": "3,540 metres!"}), "reply args")
try:
    ls.approve(pend[0]["id"])
    check(ls.get_draft(pend[0]["id"])["status"] == "posted" and sum(c[0] == "vidiq_reply_to_comment" for c in calls) == 1,
          "second approve does not post again")
except ValueError:
    check(True, "second approve does not post again")

# ── combined audit: one vidIQ audit call + yt-audit on Claude ──
calls.clear()
def _audit_stub(tool, args, timeout=0, purpose=""):
    calls.append((tool, args))
    if tool == "vidiq_youtube_channel_audit":
        return {"answer": 'Call vidiq_job_poll with mcpJobId "job_06984d3f-5fbb-4217-9632-21ccc1ba004a" now'}
    polls = sum(c[0] == "vidiq_job_poll" for c in calls)
    return {"status": "inprogress"} if polls < 2 else {"status": "completed", "result": {"last30": {"views": 9000}}}
lp.vidiq_call = _audit_stub
import threading as _th; _th.Event.wait = lambda self, t=None: True   # no real sleeping in the poll loop
seen = {}
lp._claude = lambda prompt, allowed, timeout=0, cwd=None: (seen.update(prompt=prompt, allowed=allowed) or
                                                           [{"type": "result", "result": "## Snapshot\nONE fix: hooks"}])
ls.REPORTS_DIR = tmp / "reports"
a = ls.audit("youtube")
check(calls[0] == ("vidiq_youtube_channel_audit", {"channelId": "UCX"}) and
      sum(c[0] == "vidiq_youtube_channel_audit" for c in calls) == 1, "audit: exactly one paid audit call")
check([c[0] for c in calls[1:]] == ["vidiq_job_poll", "vidiq_job_poll"] and
      calls[1][1] == {"mcpJobId": "job_06984d3f-5fbb-4217-9632-21ccc1ba004a"}, "audit: polls the async job until completed")
check(seen["allowed"] == ["Read"] and "yt-audit" in seen["prompt"] and '"views": 9000' in seen["prompt"],
      "audit: yt-audit skill gets the vidIQ data, Read only")
check(Path(a["path"]).read_text().count("ONE fix") == 1 and list((tmp / "reports").glob("*_vidiq.json")),
      "audit: report + raw data saved")
check(lp.PAID_TOOLS["vidiq_youtube_channel_audit"] == 10, "audit priced at 10 credits in the ledger")

print(f"\n{ok} checks passed")

"""
Gemini web-app automation via Playwright ASYNC API.

Why async: the mother process runs an asyncio WebSocket server, and
Playwright's sync API refuses to run anywhere in a process that has an
asyncio loop. Async API works cleanly under our own asyncio.run_until_complete.

Public surface matches gemini.py / gemini_api.py so agent_phase1.py's
`_gen_image` router needs no changes:

    create_image_and_download(prompt: str, save_to: str) -> Optional[str]

Setup:
  - First run opens a persistent Chromium window. Log into your Pro
    Google account in it. Cookies persist in ~/.lotus_auth/chrome_profile/
    forever after.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import time
import threading
from pathlib import Path
from typing import Optional

_PROFILE_DIR = Path(os.path.expanduser("~/.lotus_auth/chrome_profile"))
def _authuser() -> int:
    """Google account index for this profile (see lotus_config.google_authuser).
    Read at import; change the config and restart to switch accounts."""
    try:
        import lotus_config
        return lotus_config.google_authuser()
    except Exception:
        return 0


# Account-pinned Gemini URL. The bare /app path resolves to whichever account
# signed in first, which may not be the one holding the paid plan.
GEMINI_URL = f"https://gemini.google.com/u/{_authuser()}/app"

# JS expression → true iff a REAL, visible "Stop generating" button is
# present. We deliberately avoid `aria-label*="Stop"` because that fuzzy
# match also hits "More options for <prompt>" buttons on previous chat
# bubbles whenever an old prompt contained the word "stop".
# Seconds a Stop button may stay "stuck" before we treat the chat as wedged
# and bail to a fresh chat (instead of re-clicking Stop for the full deadline).
_WEDGED_CHAT_SEC = 40.0

_JS_STOP_BTN_PRESENT = """
    (() => Array.from(document.querySelectorAll(
        'button[aria-label], button[data-testid]'
    )).some(b => {
        const a = (b.getAttribute('aria-label')||'').toLowerCase().trim();
        const t = (b.getAttribute('data-testid')||'').toLowerCase().trim();
        const labelMatch = a === 'stop' || a.startsWith('stop ') ||
                           a === 'stop response' || a === 'stop generating';
        const testidMatch = t === 'stop-button' || t === 'stop_button' ||
                            t.endsWith('-stop') || t.endsWith('_stop');
        if (!labelMatch && !testidMatch) return false;
        const r = b.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    }))()
"""

# A single persistent browser + page, owned by its own asyncio loop in a
# dedicated thread. All `create_image_and_download` calls go through a
# command queue so exactly one call is in flight at a time and the
# Playwright objects never cross loops.
_worker_thread: Optional[threading.Thread] = None
_worker_loop:   Optional[asyncio.AbstractEventLoop] = None
_worker_ready:  threading.Event = threading.Event()
_worker_lock:   threading.Lock  = threading.Lock()


def _run_worker_loop():
    """Thread target — owns an asyncio loop forever."""
    global _worker_loop
    _worker_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_worker_loop)
    _worker_ready.set()
    try:
        _worker_loop.run_forever()
    finally:
        _worker_loop.close()


def _ensure_worker():
    """Spin up the worker thread + loop once, lazily."""
    global _worker_thread
    if _worker_thread is None or not _worker_thread.is_alive():
        _worker_ready.clear()
        _worker_thread = threading.Thread(target=_run_worker_loop,
                                          name="gemini-bot-worker",
                                          daemon=True)
        _worker_thread.start()
        _worker_ready.wait(timeout=5.0)


def _submit(coro, timeout: float = 600.0):
    """Run an async coroutine on the worker loop (from any thread) and
    block until it finishes. Caller is whatever thread the pipeline
    worker runs on; Playwright objects live inside the worker loop only."""
    _ensure_worker()
    fut = asyncio.run_coroutine_threadsafe(coro, _worker_loop)
    return fut.result(timeout=timeout)


# ── Async Playwright internals ──────────────────────────────────────

_pw = None
_context = None
_page = None


async def _connect_cdp_with_retry(pw, cdp_url: str, *, verbose: bool = True):
    """Connect to a real Chrome via CDP with up to 5 attempts.

    Real Chrome can be unreachable on :9222 for several reasons:
      - target churn (tab opening/closing the moment we connect)
      - user closed Chrome and the preflight relaunched it (~5–10 s)
      - laptop just woke from sleep / network stack stalled
    Exponential backoff (1, 2, 4, 8, 16 s) covers up to ~31 s of
    downtime before giving up — long enough to ride out a Chrome
    relaunch without killing the in-flight render.
    """
    last_err = None
    delays = [1.0, 2.0, 4.0, 8.0, 16.0]   # 5 attempts, 4 sleeps between
    total_attempts = len(delays)
    for attempt in range(1, total_attempts + 1):
        try:
            return await pw.chromium.connect_over_cdp(cdp_url)
        except Exception as e:
            last_err = e
            if verbose:
                print(f"[bot] CDP attach attempt {attempt}/{total_attempts} "
                      f"failed: {e!r}")
            if attempt < total_attempts:
                await asyncio.sleep(delays[attempt - 1])
    raise last_err


async def _grant_download_behavior(browser, verbose: bool = True) -> bool:
    """Re-arm Chrome's download behavior after a CDP attach.

    `connect_over_cdp` issues `Browser.setDownloadBehavior` to route downloads
    into Playwright's own artifacts dir and surface them as download events.
    Real Chrome returns a protocol error there, and `lotus_preflight` patches
    the call to swallow it — without that patch the attach fails outright.

    The swallowed failure leaves download interception HALF-ARMED: Chrome
    believes a CDP client owns downloads, but no subscriber exists. The file
    is then silently dropped — no download event reaches Playwright AND
    nothing is written to disk. That is the "no active CDP download
    subscriber" trap documented in CLAUDE.md, and it is why every strategy in
    `_download_image` fell through to scraping the 1024px on-screen preview.

    Re-issuing the command ourselves on a browser-level session restores plain
    "just write it to this folder" behavior, which `_recover_from_staging`
    already knows how to pick up.

    Verified live 2026-08-18 on Playwright 1.62 + Chrome 151: clicking
    "Download full-sized image" produced NO file anywhere; after this call the
    identical click produced the full-res 1856x2304 asset in staging.
    """
    try:
        _STAGING_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    # Browser-level session first — setDownloadBehavior is a browser domain
    # command, and a browser-scoped grant covers every tab the burst opens
    # (Gemini starts a fresh conversation per slide).
    try:
        session = await browser.new_browser_cdp_session()
        await session.send("Browser.setDownloadBehavior", {
            "behavior": "allow",
            "downloadPath": str(_STAGING_DIR),
        })
        if verbose:
            print(f"[bot] download behavior granted → {_STAGING_DIR}")
        return True
    except Exception as e:
        if verbose:
            print(f"[bot] browser-level download grant failed: {e}")
    return False


async def _ensure_browser(headless: bool = False, verbose: bool = True):
    global _pw, _context, _page
    if _page is not None:
        try:
            await _page.evaluate("1")
            return _page
        except Exception:
            _page = None
            _context = None
            try: await _pw.stop()
            except Exception: pass
            _pw = None
    from playwright.async_api import async_playwright
    _PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    _pw = await async_playwright().start()

    cdp_url = os.environ.get("LOTUS_CDP_URL")
    if cdp_url:
        # Attach to an already-running Chrome via DevTools Protocol. Used
        # to recover chats from a Google account that Gemini blocks when
        # signed-in via the Playwright-bundled Chromium for Testing — a
        # stealth-detection mismatch. The user launches their real Chrome
        # with --remote-debugging-port=9222 and a non-default profile; we
        # attach to the first context/page there.
        if verbose:
            print(f"[bot] connecting to Chrome via CDP at {cdp_url}")
        _browser = await _connect_cdp_with_retry(_pw, cdp_url, verbose=verbose)
        # MUST run before the first download click — see the docstring. Without
        # it Chrome drops every downloaded file on the floor, silently.
        await _grant_download_behavior(_browser, verbose=verbose)
        if _browser.contexts:
            _context = _browser.contexts[0]
        else:
            _context = await _browser.new_context(accept_downloads=True)
        # Re-use an existing tab if there is one, or open a new one.
        if _context.pages:
            # Prefer a tab already on gemini.google.com if any.
            _page = None
            for p in _context.pages:
                try:
                    if "gemini.google.com" in (p.url or ""):
                        _page = p; break
                except Exception: pass
            if _page is None:
                _page = _context.pages[0]
        else:
            _page = await _context.new_page()
        _page.set_default_timeout(30_000)
        return _page

    if verbose:
        print(f"[bot] launching Chromium with profile {_PROFILE_DIR}")
    _context = await _pw.chromium.launch_persistent_context(
        user_data_dir=str(_PROFILE_DIR),
        headless=headless,
        accept_downloads=True,
        viewport={"width": 1440, "height": 900},
        ignore_default_args=["--enable-automation"],
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ],
    )
    # Stealth — patches navigator.webdriver, plugin list, WebGL fingerprint,
    # codec strings etc. so Google is less likely to flag us as a bot and
    # throw a captcha / rate-limit. Required after repeated same-account
    # runs started tripping Google's anti-automation detection.
    try:
        from playwright_stealth import Stealth
        await Stealth().apply_stealth_async(_context)
        if verbose: print("[bot] stealth applied to browser context")
    except Exception as e:
        if verbose: print(f"[bot] stealth unavailable ({e}) — continuing without")
    if _context.pages:
        _page = _context.pages[0]
    else:
        _page = await _context.new_page()
    _page.set_default_timeout(30_000)
    return _page


async def _dismiss_modals(page, verbose: bool = True):
    for _ in range(3):
        try: await page.keyboard.press("Escape")
        except Exception: pass
        await page.wait_for_timeout(150)
    for label in ["Got it", "Continue", "OK", "Dismiss", "Close", "Not now", "No thanks"]:
        try:
            btn = page.locator(f'button:has-text("{label}")').first
            if await btn.count() > 0 and await btn.is_visible():
                await btn.click(timeout=2000)
                if verbose: print(f"[bot] dismissed modal: {label}")
                await page.wait_for_timeout(300)
        except Exception:
            pass


async def _goto_chat(page, verbose: bool = True) -> bool:
    try:
        await page.goto(GEMINI_URL, wait_until="domcontentloaded", timeout=45_000)
    except Exception as e:
        if verbose: print(f"[bot] goto failed: {e}")
        return False
    try:
        await page.wait_for_selector(
            'rich-textarea [contenteditable="true"], '
            'div[contenteditable="true"][role="textbox"], '
            'textarea', timeout=20_000)
        return True
    except Exception:
        if await page.locator('a:has-text("Sign in"), button:has-text("Sign in")').count() > 0:
            if verbose:
                print("[bot] NOT LOGGED IN — sign into Gemini in the window, then retry.")
        return False


async def _find_input(page):
    for sel in (
        'rich-textarea [contenteditable="true"]',
        'div[contenteditable="true"][aria-label*="prompt" i]',
        'div[contenteditable="true"][aria-label*="message" i]',
        'div[contenteditable="true"][role="textbox"]',
        'textarea[aria-label*="prompt" i]',
        'textarea',
    ):
        loc = page.locator(sel).first
        try:
            if await loc.count() > 0 and await loc.is_visible():
                return loc
        except Exception:
            continue
    return None


# Explicit pixel sizes in a prompt ("aspect": "4:5 — 1080x1350") make Gemini
# render AT that size: 1080x1350 instead of its native 2K 1817x2272. Verified
# 2026-12-12 on the same slide prompt, same chat setup: with the size ->
# 1080x1350 (rejected by the full-res gate, every Post1 frame failed); with
# only "4:5" -> 1817x2272. The aspect ratio alone carries the intent, so drop
# WxH tokens (both numbers 3-5 digits, so "4x4 grid" / "x2" are untouched)
# together with a dash/comma joining them to the ratio. Set
# LOTUS_KEEP_PIXEL_DIMS=1 to send prompts verbatim.
_PIXEL_DIMS_RE = re.compile(
    r"\s*[—–,-]?\s*\b\d{3,5}\s*[x×X]\s*\d{3,5}\b(?:\s*(?:px|pixels)\b)?")


def _strip_pixel_dims(prompt: str, verbose: bool = True) -> str:
    if os.environ.get("LOTUS_KEEP_PIXEL_DIMS") == "1":
        return prompt
    out = _PIXEL_DIMS_RE.sub("", prompt)
    out = re.sub(r"\(\s*\)", "", out)          # "(1080x1350)" -> ""
    if out != prompt and verbose:
        found = sorted(set(m.group(0).strip(" —–,-")
                           for m in _PIXEL_DIMS_RE.finditer(prompt)))
        print(f"[bot] stripped pixel size(s) {found} from prompt — Gemini "
              f"renders at the named size instead of full-res")
    return out


async def _send_prompt(page, prompt: str, verbose: bool = True) -> bool:
    prompt = _strip_pixel_dims(prompt, verbose)

    async def _try() -> bool:
        inp = await _find_input(page)
        if not inp: return False
        try:
            await inp.scroll_into_view_if_needed(timeout=3000)
            await inp.click(timeout=6000)
            await page.keyboard.press("Meta+A")
            await page.wait_for_timeout(80)
            await page.keyboard.press("Delete")
            await page.wait_for_timeout(120)
            # PASTE, don't fill(). `fill()` writes text straight into the
            # element and produces no paste/beforeinput/keydown events at all,
            # which is the ONE remaining difference between a hand-run prompt
            # (~30s to an image) and this bot's (~150s) on the identical
            # prompt, browser, account and model. A real Cmd+V from the system
            # clipboard reproduces what a person does. Falls back to fill() if
            # the paste doesn't land.
            pasted = False
            try:
                import pyperclip
                pyperclip.copy(prompt)
                await page.keyboard.press("Meta+V")
                await page.wait_for_timeout(600)
                got = (await inp.inner_text() or "").strip()
                pasted = len(got) >= max(20, int(len(prompt) * 0.5))
                if verbose:
                    print(f"[bot] clipboard paste {'OK' if pasted else 'FAILED'} "
                          f"({len(got)}/{len(prompt)} chars in composer)")
            except Exception as e:
                if verbose:
                    print(f"[bot] clipboard paste error: {type(e).__name__}: {e}")
            if not pasted:
                try:
                    await inp.fill(prompt, timeout=8000)
                except Exception:
                    await page.keyboard.insert_text(prompt)
            await page.wait_for_timeout(350)
            await page.keyboard.press("Enter")
            if verbose: print(f"[bot] prompt sent ({len(prompt)} chars)")
            return True
        except Exception as e:
            if verbose:
                print(f"[bot]   send attempt failed: {type(e).__name__}: {str(e)[:160]}")
            return False

    if await _try(): return True
    if verbose: print("[bot] send stuck — dismissing modals + retrying")
    await _dismiss_modals(page, verbose=verbose)
    try:
        await page.wait_for_selector(
            'rich-textarea [contenteditable="true"], '
            'div[contenteditable="true"][role="textbox"], '
            'textarea', timeout=8000)
    except Exception: pass
    if await _try(): return True
    if verbose: print("[bot] still stuck — reloading tab + retrying")
    try:
        await page.goto(GEMINI_URL, wait_until="domcontentloaded", timeout=30_000)
        await page.wait_for_timeout(2000)
        await _dismiss_modals(page, verbose=False)
        try:
            await page.wait_for_selector(
                'rich-textarea [contenteditable="true"], '
                'div[contenteditable="true"][role="textbox"], '
                'textarea', timeout=15_000)
        except Exception: pass
    except Exception as e:
        if verbose: print(f"[bot] reload failed: {e}")
        return False
    return await _try()


# How long a finished image may sit in the DOM while Gemini keeps streaming
# prose before we interrupt and take it. Short, because the bytes are
# already rendered — this is pure commentary latency.
_POST_IMAGE_GRACE_S = 2.5


async def _wait_for_image_element(page, timeout_s: float = 240.0, verbose: bool = True):
    """Poll the DOM for a rendered image. Returns the largest qualifying
    <img> locator, or None on timeout.

    Adaptive patience — `timeout_s` is the IDLE timeout (how long we wait
    without any progress). While Gemini is actively "thinking" (streaming
    indicator visible), the idle clock is reset every poll. This lets the
    bot ride out traffic spikes where a frame takes 5-8 minutes.

    A hard cap of 15 minutes per frame prevents a permanently stuck tab
    from blocking the pipeline.
    """
    HARD_CAP_S = 900.0   # 15 min absolute max, no matter what
    hard_deadline = time.time() + HARD_CAP_S
    idle_deadline = time.time() + timeout_s
    if verbose:
        print(f"[bot] waiting (idle≤{timeout_s:.0f}s, hard≤{HARD_CAP_S:.0f}s) for image...")
    last_count = -1
    last_streaming = False
    img_seen_at: Optional[float] = None   # when a full-size image first appeared
    redos = 0
    while time.time() < hard_deadline and time.time() < idle_deadline:
        try:
            # Returns {count, biggest_w, biggest_h, has_data, has_blob, has_http}
            info = await page.evaluate("""
                () => {
                    const imgs = [...document.querySelectorAll('img')];
                    let best = null, bestArea = 0;
                    for (const i of imgs) {
                        const r = i.getBoundingClientRect();
                        const area = r.width * r.height;
                        const src = i.src || '';
                        if (!src) continue;
                        if (src.startsWith('chrome-') || src.startsWith('chrome://')) continue;
                        // Gemini's OWN UI art lives on gstatic (template
                        // thumbnails, placeholders, sparkle icons). A 167x140
                        // gstatic template webp was being picked as "the
                        // generated image" whenever a prompt produced no image
                        // at all, and then downloaded — which surfaced as a
                        // confusing download failure instead of "no image".
                        if (src.includes('gstatic.com')) continue;
                        // Filter clearly-avatar-sized elements (< 100x100).
                        if (r.width < 100 || r.height < 100) continue;
                        if (area > bestArea) { best = i; bestArea = area; }
                    }
                    if (!best) return {count: 0};
                    const r = best.getBoundingClientRect();
                    return {
                        count: imgs.length,
                        biggest_w: r.width, biggest_h: r.height,
                        src_kind: best.src.startsWith('data:') ? 'data'
                                : best.src.startsWith('blob:') ? 'blob'
                                : best.src.startsWith('http')  ? 'http' : 'other',
                    };
                }
            """)
            area = (info.get("biggest_w") or 0) * (info.get("biggest_h") or 0)
            # Is Gemini actively generating? (Stop button / thinking / streaming)
            streaming = await page.evaluate("""
                () => {
                    if (document.querySelector('[data-is-streaming="true"]')) return true;
                    if (""" + _JS_STOP_BTN_PRESENT + """) return true;
                    return false;
                }
            """)
            if verbose and (info.get("count") != last_count or streaming != last_streaming):
                print(f"[bot]   dom has {info.get('count')} img(s), "
                      f"biggest {info.get('biggest_w')}x{info.get('biggest_h')} "
                      f"kind={info.get('src_kind')} streaming={streaming}")
                last_count = info.get("count")
                last_streaming = streaming
            # Reset the idle deadline while Gemini is still working.
            if streaming:
                idle_deadline = time.time() + timeout_s
            elif area < 150 * 150 and redos < 2 and await page.evaluate("""
                () => [...document.querySelectorAll('model-response')].pop()
                        ?.innerText.includes('encountering an error') || false
            """):
                # Gemini gave up ("I seem to be encountering an error"); waiting
                # out the idle budget never helps, Redo usually does.
                print(f"[bot] Gemini returned an error - Redo {redos + 1}/2")
                if await _click_regenerate(page, verbose):
                    redos += 1   # the button can appear after the text does
                    idle_deadline = time.time() + timeout_s
                await page.wait_for_timeout(5000)  # let the old reply clear
                continue
            # The image is DONE the moment it's in the DOM at full size —
            # everything Gemini streams after that is prose commentary we
            # throw away. Waiting for natural idle meant paying for that
            # chatter on every single frame (the dominant cost of a "why is
            # the app slower than doing it by hand" render). Once a
            # qualifying image has been present for _POST_IMAGE_GRACE_S
            # while Gemini is still talking, interrupt with Stop and
            # proceed — the same trick the sequential path already uses at
            # the `image present mid-stream` branch below.
            if area >= 150 * 150 and streaming:
                if img_seen_at is None:
                    img_seen_at = time.time()
                elif (time.time() - img_seen_at) >= _POST_IMAGE_GRACE_S:
                    if verbose:
                        print("[bot] image present mid-stream — interrupting "
                              "commentary to proceed")
                    try:
                        await _click_stop_response(page, verbose=False)
                    except Exception:
                        pass
                    streaming = False   # fall through to the accept path
            elif area < 150 * 150:
                img_seen_at = None
            # Consider "ready" when we have a >= 150px image AND Gemini is
            # NOT currently streaming more content.
            if area >= 150 * 150 and not streaming:
                await page.wait_for_timeout(800)  # settle
                # Pick the biggest <img> as our target
                imgs = await page.locator("img").all()
                best, best_area = None, 0
                for img in imgs:
                    try:
                        box = await img.bounding_box()
                        if not box: continue
                        a = box["width"] * box["height"]
                        if a >= 150 * 150 and a > best_area:
                            best, best_area = img, a
                    except Exception: continue
                if best:
                    return best
        except Exception: pass
        # 1s poll rather than 2s — at 2s we routinely spent an extra second
        # after the image was already on screen, on every frame.
        await asyncio.sleep(1.0)
    if verbose: print("[bot] timed out waiting for image")
    return None


import lotus_imgutil


def _accept_fullres(save_path, label: str, verbose: bool) -> bool:
    """A file has just been written to save_path. Accept it only if it's a
    real full-resolution asset; otherwise delete it and return False so the
    download cascade falls through to the next strategy. Centralises the
    preview-vs-fullres guard that every download tier shares. Resolution is
    judged by `lotus_imgutil` (format-agnostic — handles PNG and JPEG), so a
    downscaled preview is rejected no matter which format Gemini served."""
    try:
        w, h = lotus_imgutil.image_size(save_path)
    except Exception:
        w, h = 0, 0
    edge = max(w, h)
    if lotus_imgutil.is_fullres(save_path):
        if verbose:
            size = save_path.stat().st_size
            print(f"[bot] {label} → {save_path} "
                  f"({w}x{h}, {size // 1024} KB)")
        return True
    # Low-res preview (or unreadable) — discard so we don't ship a thumbnail.
    try:
        save_path.unlink()
    except Exception:
        pass
    if verbose:
        print(f"[bot] {label} returned low-res image ({w}x{h}; full-res "
              f"needs long edge >= {lotus_imgutil.MIN_FULLRES_LONG_EDGE} and "
              f"short edge >= {lotus_imgutil.MIN_FULLRES_SHORT_EDGE}) — "
              f"rejecting, will try next strategy")
    return False


_STAGING_DIR = Path(os.path.expanduser("~/.lotus_auth/download_staging"))

# How long to wait for Chrome to finish writing a natively-handled download
# into staging. Generous enough for a ~10 MB full-res PNG on a slow disk,
# but bounded so a frame Chrome never took can't stall the pipeline.
_STAGING_WAIT_S = 20.0
# How long _cdp_click keeps its CDP session (and therefore the
# download-behaviour grant) alive after clicking, waiting for Chrome
# to actually start and finish writing the file.
_DOWNLOAD_HOLD_S = 45.0
# Chrome can take a beat after the click before it even creates the
# .crdownload. Never conclude "Chrome never took this one" before this
# much has elapsed, or the file lands in staging/Downloads a moment
# after we gave up — the "saved to the wrong place" bug.
_STAGING_GRACE_S = 5.0

# Playwright's download event is UNRELIABLE on a real-Chrome CDP attach:
# lotus_preflight patches Browser.setDownloadBehavior (incl. its
# `eventsEnabled: true`) to swallow the error real Chrome returns, because
# raising there breaks connect_over_cdp entirely. Chrome consequently owns
# the download and `expect_download` may simply never fire — so treat it as
# a fast optional signal, not the primary route. The old 60 s value meant
# every frame paid up to 120 s of dead waiting (two tiers) before the
# staging recovery below, which is where the file actually is, ever ran.
_DOWNLOAD_EVENT_TIMEOUT_MS = 8_000
# How long to let Gemini swap its blob: preview for the full-res
# http asset before attempting a download. See _download_image.
_FINALISE_WAIT_S = 40.0

# Learned once per session: does Playwright's download event actually fire
# here? On a real-Chrome CDP attach it does not (see above), and paying the
# timeout on EVERY frame is pure waste — 12 slides x 2 tiers x 8 s = ~3 min
# of a run spent waiting for an event that structurally cannot arrive. The
# first frame probes it; after that we click and go straight to watching
# the filesystem. Left as None (unknown) on other platforms / bundled
# Chromium, where the event does work and is the better route.
_DL_EVENT_WORKS: Optional[bool] = None


async def _cdp_click(page, locator, wait_for_file: bool = True) -> None:
    """Click `locator` with RAW CDP input events instead of Playwright's
    `.click()`, after re-granting download behavior on the same session.

    Why this exists (measured 2026-08-18, Playwright 1.62 + Chrome 151, on a
    clean single-account profile so the account was not a variable):

        Playwright .click() + download grant  → NO file, anywhere
        raw Input.dispatchMouseEvent + grant  → 1856x2304 full-res in staging

    Same page, same button, same grant, seconds apart. A download started by a
    Playwright-driven click is swallowed by Playwright's own (half-initialised)
    download interception — `lotus_preflight` has to patch
    `Browser.setDownloadBehavior` to swallow the protocol error real Chrome
    returns, and what survives is an interception that captures the download
    and delivers it nowhere: no `download` event AND no file on disk.

    Dispatching the click over a plain CDP session sidesteps that path, so
    Chrome handles the download natively and writes it to `downloadPath`,
    where `_recover_from_staging` finds it.

    Pass `wait_for_file=False` for clicks that don't start a download (opening
    a menu); otherwise this sits in the 45 s hold with the menu open.

    NOTE: CLAUDE.md warns "don't replace expect_download with raw CDP clicks —
    Chrome silently drops the file when there's no active CDP download
    subscriber". That observation was made WITHOUT granting download behavior
    first. The grant is what makes Chrome the subscriber; with it, this is the
    only mechanism that produces a file. Keep the grant and the click together
    — dropping either one reproduces the silent-failure bug.
    """
    try:
        await locator.scroll_into_view_if_needed(timeout=4000)
    except Exception:
        pass
    box = await locator.bounding_box(timeout=8000)
    if not box:
        raise RuntimeError("download button has no bounding box")
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2

    # The click MUST go over a CDP socket that Playwright does not own.
    # `page.context.new_cdp_session(page)` is still Playwright's connection and
    # the download is swallowed exactly as with `.click()` (measured). Opening
    # our own WebSocket straight to the tab is what actually produces a file.
    import json as _json
    import urllib.request as _urlreq
    import websockets as _ws

    cdp_http = (os.environ.get("LOTUS_CDP_URL") or "http://127.0.0.1:9222").rstrip("/")
    targets = _json.loads(
        _urlreq.urlopen(f"{cdp_http}/json/list", timeout=8).read().decode())
    page_url = (page.url or "")
    tgt = next((t for t in targets
                if t.get("type") == "page" and t.get("url") == page_url), None)
    if tgt is None:   # fall back to any Gemini tab
        tgt = next((t for t in targets
                    if t.get("type") == "page"
                    and "gemini.google.com" in t.get("url", "")), None)
    if tgt is None or not tgt.get("webSocketDebuggerUrl"):
        raise RuntimeError("could not locate a CDP target for the Gemini tab")

    async with _ws.connect(tgt["webSocketDebuggerUrl"],
                           max_size=40_000_000) as sock:
        mid = 0

        async def send(method, params):
            nonlocal mid
            mid += 1
            await sock.send(_json.dumps(
                {"id": mid, "method": method, "params": params}))
            while True:
                reply = _json.loads(await sock.recv())
                if reply.get("id") == mid:
                    return reply

        for method in ("Browser.setDownloadBehavior", "Page.setDownloadBehavior"):
            r = await send(method, {"behavior": "allow",
                                    "downloadPath": str(_STAGING_DIR)})
            if "error" not in r:
                break
        # Hover FIRST, let the hover toolbar materialise, then re-read the
        # box. Gemini only renders the Share/Copy/Download controls while the
        # pointer is over the image, so coordinates captured beforehand can
        # point at a control that is not hit-testable yet — the press then
        # lands on nothing and no download starts. This is precisely the
        # difference between our click and a human's: the human hovers.
        await send("Input.dispatchMouseEvent",
                   {"type": "mouseMoved", "x": x, "y": y})
        await asyncio.sleep(0.45)
        try:
            box2 = await locator.bounding_box(timeout=3000)
            if box2:
                x = box2["x"] + box2["width"] / 2
                y = box2["y"] + box2["height"] / 2
                await send("Input.dispatchMouseEvent",
                           {"type": "mouseMoved", "x": x, "y": y})
                await asyncio.sleep(0.15)
        except Exception:
            pass
        # Snapshot BEFORE the press: a fast file would otherwise count as old
        # and cost the full hold below.
        try:
            _seen_before = {f.name for f in _STAGING_DIR.iterdir()} \
                           if _STAGING_DIR.exists() else set()
        except Exception:
            _seen_before = set()
        await send("Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": x, "y": y,
                    "button": "left", "clickCount": 1, "buttons": 1})
        await send("Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": x, "y": y,
                    "button": "left", "clickCount": 1, "buttons": 0})
        if not wait_for_file:
            return

        # HOLD THE SESSION OPEN UNTIL THE FILE LANDS.
        #
        # `Browser.setDownloadBehavior` is scoped to THIS CDP session. Chrome
        # starts the download asynchronously, after the click returns. The old
        # code left the `async with` block immediately, closing the socket
        # within milliseconds — so whenever Chrome began the download after
        # that close there was no subscriber holding the grant and the file was
        # dropped silently: no error, no download event, nothing on disk.
        #
        # That is why downloads worked all evening and then stopped dead at
        # 23:18 with no code change: as Gemini's responses slowed from ~20s to
        # ~130s, download initiation slipped past the socket close. A human
        # click never had this problem because it does not depend on a CDP
        # session at all.
        #
        # Wait here, inside the session, until a new file appears (or the
        # deadline passes). Cheap when the download is quick, decisive when
        # it is not.
        _hold_deadline = time.time() + _DOWNLOAD_HOLD_S
        while time.time() < _hold_deadline:
            await asyncio.sleep(0.5)
            try:
                now = {f.name for f in _STAGING_DIR.iterdir()}
            except Exception:
                continue
            fresh = [n for n in (now - _seen_before)
                     if not n.endswith(".crdownload")]
            if fresh:
                # Give the write a moment to finish before releasing the grant.
                await asyncio.sleep(1.0)
                break


async def _click_and_capture(page, clickable, save_path: Path,
                             verbose: bool, label: str) -> bool:
    """Click a download control and get the resulting file to `save_path`.

    Uses Playwright's download event when it's known to work, otherwise
    clicks bare and recovers from whichever directory Chrome wrote into.
    Either way the click happens exactly ONCE — re-clicking on a missing
    event is what produced the duplicate `... (1).png` files.
    """
    global _DL_EVENT_WORKS
    _t0 = time.time()

    if _DL_EVENT_WORKS is False:
        # Known-dead event: don't wait for it at all.
        try:
            await clickable()
        except Exception as e:
            if verbose:
                print(f"[bot] {label}: click failed: {e}")
            return False
        return await _recover_from_staging(save_path, _t0, verbose)

    try:
        async with page.expect_download(
                timeout=_DOWNLOAD_EVENT_TIMEOUT_MS) as dl_info:
            await clickable()
        dl = await dl_info.value
        if _DL_EVENT_WORKS is None:
            _DL_EVENT_WORKS = True
            if verbose:
                print("[bot] download event works here — using it")
        return await _materialize_download(dl, save_path, _t0, verbose)
    except Exception as e:
        if _DL_EVENT_WORKS is None:
            _DL_EVENT_WORKS = False
            if verbose:
                print(f"[bot] download event never fires here "
                      f"({type(e).__name__}) — skipping the wait from now on")
        elif verbose:
            print(f"[bot] {label}: no download event ({type(e).__name__})")
        # The click landed regardless — go find what Chrome saved.
        return await _recover_from_staging(save_path, _t0, verbose)


def _download_dirs() -> list:
    """Every directory Chrome might have written a download into, most
    likely first.

    Watching ONLY the staging dir was the bug that made "the app doesn't
    save images" look like a generation failure. Gemini's "Download
    full-sized image" goes through Chrome's **Save-As** path, which obeys
    `savefile.default_directory` — a DIFFERENT preference from
    `download.default_directory`, and one Chrome rewrites at runtime to
    whatever folder the user last saved into. `_ensure_download_prefs`
    pins both at launch, but the savefile one drifts the moment anyone
    does a manual Save-As, and it drifts permanently. Observed live: full
    -res Frame1-10.jpeg landing in ~/Desktop/InstgramPost/Raw/Tech/EV2.0
    while LOTUS watched an empty staging folder and marked every frame
    failed.

    So: read the profile's CURRENT prefs each call rather than trusting
    what we wrote at launch, and scan every plausible target.
    """
    dirs: list = [_STAGING_DIR]
    # Check BOTH profiles: `_PROFILE_DIR` here is the bundled-Chromium
    # fallback profile, but the live session is normally the real Chrome
    # that lotus_preflight launched on its own CDP profile — that's the
    # one whose prefs actually govern where downloads land.
    profiles = []
    try:
        import lotus_preflight
        profiles.append(Path(lotus_preflight.DEFAULT_PROFILE_DIR))
    except Exception:
        profiles.append(Path(os.path.expanduser(
            "~/.lotus_auth/chrome_cdp_profile")))
    profiles.append(_PROFILE_DIR)
    for prof in profiles:
        try:
            import json
            prefs_path = prof / "Default" / "Preferences"
            if not prefs_path.exists():
                continue
            prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
            for key in ("savefile", "download"):
                d = (prefs.get(key) or {}).get("default_directory")
                if d:
                    dirs.append(Path(d))
        except Exception:
            continue
    dirs.append(Path(os.path.expanduser("~/Downloads")))
    seen, out = set(), []
    for d in dirs:
        try:
            rd = d.resolve()
        except Exception:
            rd = d
        if rd in seen:
            continue
        seen.add(rd)
        if d.is_dir():
            out.append(d)
    return out


def _answer_native_save_dialog(timeout_s: float = 6.0,
                               verbose: bool = True) -> bool:
    """Accept a native macOS Save panel if Chrome put one on screen.

    Gemini's full-res download now goes through the File System Access API
    (`showSaveFilePicker`). That ALWAYS opens a native save panel — Chrome's
    `prompt_for_download: false` cannot suppress it — and Playwright cannot
    complete it, because it is an OS window, not page content. The click
    therefore produced no file, no download event, and a modal blocking the
    run: the exact signature of every failed frame.

    The panel already defaults to ~/.lotus_auth/download_staging (pinned by
    lotus_preflight._ensure_download_prefs via savefile.default_directory), so
    pressing Return accepts it and _recover_from_staging then claims the file.

    macOS-only and best-effort — never raises, returns False if no panel
    appeared. Requires the launching terminal to hold Accessibility permission.
    """
    if sys.platform != "darwin":
        return False
    probe = ('tell application "System Events" to tell process "Google Chrome" '
             'to return (exists sheet 1 of window 1)')
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = subprocess.run(["osascript", "-e", probe],
                               capture_output=True, text=True, timeout=4)
            if "true" in (r.stdout or "").lower():
                subprocess.run(
                    ["osascript", "-e",
                     'tell application "System Events" to keystroke return'],
                    capture_output=True, text=True, timeout=4)
                if verbose:
                    print("[bot] native Save panel detected (showSaveFilePicker) "
                          "— accepted default location (staging)")
                return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


async def _recover_from_staging(save_path: Path, since_ts: float,
                                verbose: bool = True,
                                wait_s: float | None = None) -> bool:
    """Claim a natively-handled Chrome download, wherever Chrome put it.

    Split out of `_materialize_download` because it must ALSO run when
    `expect_download` never fires. The click still happened in that case and
    Chrome still saved the file — the old code just fell straight through to
    the next strategy, which re-clicked Download and produced the duplicate
    `... (1).png` pairs found stranded in staging.
    """
    watch_start = time.time()
    deadline = watch_start + (wait_s if wait_s is not None else _STAGING_WAIT_S)
    last_size = -1
    stable_since = 0.0
    dirs = _download_dirs()
    if verbose:
        print(f"[bot] watching {len(dirs)} download dir(s): "
              + ", ".join(str(d) for d in dirs))
    try:
        while time.time() < deadline:
            entries = []
            for d in dirs:
                try:
                    entries.extend(
                        p for p in d.iterdir()
                        if p.is_file() and not p.name.startswith(".")
                        and p.stat().st_mtime >= since_ts - 2)
                except Exception:
                    continue
            pending = [p for p in entries if p.name.endswith(".crdownload")]
            fresh = [p for p in entries
                     if not p.name.endswith(".crdownload")
                     and p.stat().st_size > 4096]
            if fresh:
                newest = max(fresh, key=lambda p: p.stat().st_mtime)
                size = newest.stat().st_size
                # Require the size to hold steady before moving — Chrome
                # renames .crdownload → final before the last block is
                # necessarily flushed.
                if size == last_size and size > 0:
                    if stable_since and (time.time() - stable_since) >= 0.4:
                        save_path.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(newest), str(save_path))
                        if verbose:
                            print(f"[bot] recovered native download from staging "
                                  f"({newest.name}, {size // 1024} KB)")
                        return True
                    if not stable_since:
                        stable_since = time.time()
                else:
                    last_size, stable_since = size, 0.0
            elif not pending and (time.time() - watch_start) >= _STAGING_GRACE_S:
                # Nothing landed and nothing is in flight — Chrome never took
                # this one; don't burn the rest of the budget. Only after the
                # grace period, though: bailing on the first poll is what left
                # full-res files stranded in staging/Downloads.
                break
            await asyncio.sleep(0.4)
    except Exception as e:
        if verbose:
            print(f"[bot] staging recovery failed: {e}")
    return False


async def _materialize_download(dl, save_path: Path, since_ts: float,
                                verbose: bool = True) -> bool:
    """Move a completed Playwright download to `save_path`, recovering when
    Playwright's own artifact is missing.

    Attaching to a REAL Chrome over CDP means Playwright often can't take
    ownership of downloads: `Browser.setDownloadBehavior` fails and preflight
    deliberately swallows that error (`.catch(() => {})`) because raising
    would break CDP attach entirely. Chrome then saves the file **itself**,
    into the `download.default_directory` that `lotus_preflight.
    _ensure_download_prefs` pins at ~/.lotus_auth/download_staging. The
    download event still fires, so `expect_download` returns — but
    `dl.path()` names an artifact under /var/folders/.../playwright-artifacts-*
    that was never created, and moving it raised FileNotFoundError. Every
    later strategy then failed too (blob: src already revoked, canvas tainted
    or 1024px), so the frame was marked FAILED while the real full-res file
    sat in staging. That is the bug this repairs.

    Order: dl.path() → dl.save_as() → newest matching file in staging.
    """
    # 1. The normal path — works whenever Playwright did own the download.
    try:
        tmp = await dl.path()
        if tmp and os.path.exists(tmp):
            shutil.move(str(tmp), str(save_path))
            return True
    except Exception:
        pass

    # 2. save_as() re-reads from Playwright's side; sometimes succeeds where
    #    path() doesn't hand us a usable file.
    try:
        await dl.save_as(str(save_path))
        if save_path.exists() and save_path.stat().st_size > 4096:
            return True
    except Exception:
        pass

    # 3. Chrome kept it. Pick the newest file that appeared in staging since
    #    just before the click — matching on mtime rather than name because
    #    Chrome appends " (1)", " (2)" on collisions.
    #
    #    Polls for completion — see `_recover_from_staging`.
    return await _recover_from_staging(save_path, since_ts, verbose)


# Gemini's DownloadGeneratedImage RPC (batchexecute rpcid "c8o8Fe") takes an
# optional 5th field: the download resolution. Since 2026-09-22 the web UI
# no longer sends it — the old <download-generated-image-button> is flag-gated
# off and the surviving "Download image" button omits the field — so the server
# returns a 1K preview (928x1152 / 1024x1024) that _accept_fullres rightly
# rejects. The server still honours the field; verified live 2026-09-23:
#   (absent) -> 1K preview   1 -> 2K (1856x2304, what the old full-size button
#   gave)   2 -> 4K (3712x4608, ~8 MB)   3 -> not a size; don't use.
# So we rewrite the page's own request in flight and let the normal click →
# staging → full-res gate path carry on unchanged.
_DOWNLOAD_RES = int(os.environ.get("LOTUS_GEMINI_DOWNLOAD_RES", "1"))


async def _ensure_fullres_download_route(page, verbose: bool = True) -> None:
    """Install (once per page) a route that adds the resolution field to
    Gemini's c8o8Fe download RPC. Harmless if the page already sends one."""
    if getattr(page, "_lotus_fullres_route", False):
        return
    import json
    from urllib.parse import parse_qs, urlencode

    async def _rewrite(route):
        req = route.request
        try:
            post = parse_qs(req.post_data or "", keep_blank_values=True)
            freq = json.loads(post["f.req"][0])
            call = freq[0][0]
            inner = json.loads(call[1])
            if call[0] == "c8o8Fe" and len(inner) == 4:
                inner.append(_DOWNLOAD_RES)
                call[1] = json.dumps(inner)
                post["f.req"] = [json.dumps(freq)]
                if verbose:
                    print(f"[bot] full-res route: requesting download "
                          f"resolution={_DOWNLOAD_RES} from Gemini")
                await route.continue_(post_data=urlencode(post, doseq=True))
                return
            if call[0] == "c8o8Fe" and verbose:
                # Since ~2026-12 the restored "Download full-sized image"
                # button sends the field itself (value 1 = 2K). Leave it; a
                # low-res file now means the image was RENDERED small (see
                # _strip_pixel_dims), not that the download dropped the size.
                print(f"[bot] full-res route: page already sends "
                      f"{len(inner)} fields (resolution={inner[4] if len(inner) > 4 else '?'})"
                      f" — sending unmodified")
        except Exception as e:
            if verbose:
                print(f"[bot] full-res route: could not rewrite c8o8Fe ({e}) — "
                      f"sending unmodified")
        await route.continue_()

    await page.route(lambda url: "batchexecute" in url and "rpcids=c8o8Fe" in url,
                     _rewrite)
    page._lotus_fullres_route = True


async def _download_image(page, img_loc, save_to: str, verbose: bool = True) -> Optional[str]:
    """Save the rendered image to disk.

    PRIMARY: hover the image's message bubble and click the toolbar
    Download button. This is the only path that gives us the *real,
    full-size* generated image — Gemini's inline <img> src often points
    at a shared blob that resolves to a preview/thumbnail; every slide's
    preview-blob deserialises to the same bytes as the first one, which
    is how we got 70 identical PNGs on earlier runs.

    FALLBACK: read <img src> and fetch directly (handles data:, blob:,
    http:). Used only if the Download button isn't available.
    """

    # At most ONE Download click per frame — see the legacy tier below.
    _already_clicked = False
    _click_ts = time.time()

    save_path = Path(save_to)
    save_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        await _ensure_fullres_download_route(page, verbose)
    except Exception as e:
        if verbose:
            print(f"[bot] full-res route install failed: {e}")

    # PRIMARY — SCOPED hover & click. Walk up from THIS img to its
    # message-bubble container, then click the Download button that
    # lives inside THAT bubble. Without scoping, a page-wide Download
    # selector always clicks the FIRST message's Download and every
    # save ends up as the same image.
    try:
        # Use a JS-driven scroll that centers the element in the viewport
        # (Playwright's scroll_into_view_if_needed aligns to top which
        # often leaves the img partly obscured by a sticky header, and
        # hover() then refuses to fire).
        await img_loc.evaluate(
            "el => el.scrollIntoView({block: 'center', inline: 'center', "
            "behavior: 'instant'})"
        )
        await page.wait_for_timeout(500)
        # Dismiss any lingering hover state.
        await page.mouse.move(10, 10)
        await page.wait_for_timeout(200)
        # Move the mouse to the image's bounding-box center manually —
        # this gives the toolbar the hover event even if Playwright's
        # Locator.hover() fails visibility heuristics on a re-rendered
        # response.
        box = None
        try:
            box = await img_loc.bounding_box(timeout=3000)
        except Exception: pass
        if box and box.get("width", 0) > 10 and box.get("height", 0) > 10:
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            try:
                await page.mouse.move(cx, cy)
            except Exception: pass
        else:
            try:
                await img_loc.hover(timeout=8000)
            except Exception: pass
        await page.wait_for_timeout(900)

        # PRIMARY (validated live 2026-06-27): click the explicit full-res
        # download button via a real Playwright locator SCOPED to THIS image's
        # <generated-image> host. A clean .click() auto-waits for visibility +
        # actionability and reliably fires the CDP download event. The legacy
        # JS-mark path below instead marks the button via getBoundingClientRect
        # then does a force=True click — force bypasses actionability, so a
        # transient hover/tooltip overlay swallowed the click and the download
        # leaked to a NATIVE Save-As with no download event (the regression
        # this repairs). Keep the legacy walk-up as a fallback for older/other
        # Gemini UIs that don't use <generated-image>.
        try:
            scoped_dl = (img_loc
                .locator("xpath=ancestor-or-self::generated-image[1]")
                .locator('download-generated-image-button button, '
                         'button[aria-label="Download full-sized image"]')
                .first)
            if not await scoped_dl.count():
                # Do NOT fail silently here. When Gemini moves this button the
                # PRIMARY tier vanishes and we drop to the legacy force-click,
                # which leaks the save into a native Save-As dialog — with no
                # log line explaining why. That silence cost a full debugging
                # session on 2026-08-19.
                # Expected since 2026-09-22: the button is flag-gated off and
                # the legacy "Download image" click below gets full-res only
                # because _ensure_fullres_download_route adds the resolution.
                if verbose:
                    print("[bot] no <download-generated-image-button> on this "
                          "image (expected since 2026-09-22) — using the "
                          "'Download image' button + full-res route")
            if await scoped_dl.count():
                try:
                    await scoped_dl.scroll_into_view_if_needed(timeout=4000)
                except Exception:
                    pass
                # Reveal the hover toolbar the way a person does.
                try:
                    await img_loc.hover(timeout=4000)
                    await asyncio.sleep(0.4)
                except Exception:
                    pass
                # Raw CDP click — a Playwright .click() here yields no file at
                # all on a CDP-attached Chrome. See _cdp_click's docstring.
                _click_ts = time.time()
                _already_clicked = True
                got = await _click_and_capture(
                    page, lambda: _cdp_click(page, scoped_dl),
                    save_path, verbose, "scoped button")
                if got and _accept_fullres(save_path, "downloaded via scoped button", verbose):
                    return str(save_path)
        except Exception as e:
            if verbose:
                print(f"[bot] scoped-locator download failed: {e} — trying legacy path")

        # MENU tier (Gemini UI 2026-12-21): the image toolbar shows only
        # "Edit image" + "More options"; Download is a mat-menu item inside
        # that overlay menu. Same raw-CDP click + staging + full-res route.
        if not _already_clicked:
            try:
                gi = img_loc.locator("xpath=ancestor-or-self::generated-image[1]")
                more = gi.locator('button[aria-label="More options"]').first
                if await more.count():
                    item = page.locator('.cdk-overlay-container [mat-menu-item]',
                                        has_text="Download").first
                    # The click sometimes misses while the page settles.
                    for attempt in range(3):
                        await _cdp_click(page, more, wait_for_file=False)
                        try:
                            await item.wait_for(state="visible", timeout=4000)
                            break
                        except Exception:
                            if attempt == 2:
                                raise
                    _click_ts = time.time()
                    _already_clicked = True
                    got = await _click_and_capture(
                        page, lambda: _cdp_click(page, item),
                        save_path, verbose, "More options → Download")
                    if got and _accept_fullres(save_path, "downloaded via More options menu", verbose):
                        return str(save_path)
            except Exception as e:
                if verbose:
                    print(f"[bot] More-options menu download failed: {e}")
                try: await page.keyboard.press("Escape")
                except Exception: pass

        # Resolve the Download button that is inside the same bubble as
        # this exact img element. We use a JS path that walks up the DOM
        # from the hovered <img> looking for a descendant with a
        # Download-ish aria-label — on each ancestor level.
        clicked = await img_loc.evaluate("""
            (img) => {
                const mark = (b) => {
                    const r = b.getBoundingClientRect();
                    if (r.width < 1 || r.height < 1) return false;
                    b.setAttribute('data-lotus-picked', '1');
                    return true;
                };
                // PRIMARY (Gemini UI as of 2026-06): the full-res download is an
                // explicit <download-generated-image-button> inside this image's
                // <generated-image> host. aria-label is "Download full-sized
                // image". This replaced the old hover "Download" button; the
                // legacy fuzzy walk-up below no longer reliably matches it, and
                // when it misses, the click leaks to a NATIVE Chrome download
                // (Gemini_Generated_Image_*.png) + a Save-As prompt. Target the
                // element explicitly and let expect_download capture it.
                let gi = img;
                while (gi && gi.tagName !== 'GENERATED-IMAGE') gi = gi.parentElement;
                if (gi) {
                    const explicit = gi.querySelector(
                        'download-generated-image-button button, ' +
                        'button[aria-label="Download full-sized image"]'
                    );
                    if (explicit && mark(explicit)) return true;
                }
                // FALLBACK (legacy/other UI): walk up from the <img> looking for
                // a Download-ish aria-label on each ancestor level.
                const isDl = (el) => {
                    const a = (el.getAttribute('aria-label')||'').toLowerCase();
                    const d = (el.getAttribute('data-test-id')||'').toLowerCase();
                    const t = (el.textContent||'').trim().toLowerCase();
                    return (a === 'download' || a === 'download image' ||
                            a.startsWith('download ') ||
                            d.includes('download') || t === 'download');
                };
                let node = img;
                while (node && node !== document.body) {
                    node = node.parentElement;
                    if (!node) break;
                    const btns = node.querySelectorAll(
                        'button, [role="button"]'
                    );
                    for (const b of btns) {
                        if (!isDl(b)) continue;
                        if (mark(b)) return true;
                    }
                }
                return false;
            }
        """)

        if clicked:
            dl_button = page.locator('[data-lotus-picked="1"]').first
            try:
                await dl_button.wait_for(state="visible", timeout=6000)
            except Exception: pass
            # Hover the button itself to keep the toolbar from collapsing
            # as we focus it.
            try:
                bb = await dl_button.bounding_box(timeout=2000)
                if bb:
                    await page.mouse.move(bb["x"] + bb["width"]/2,
                                          bb["y"] + bb["height"]/2)
                    await page.wait_for_timeout(300)
            except Exception: pass
            if _already_clicked:
                # DO NOT click Download a second time. The scoped tier already
                # clicked; because the download event never fires on a
                # CDP-attached Chrome we simply could not confirm it in time.
                # Re-clicking is what produced the stranded `... (1).png`
                # duplicate pairs in staging — two files, two Gemini requests,
                # one image. Give the first click's file longer to land instead.
                if verbose:
                    print("[bot] legacy tier: NOT re-clicking (scoped tier "
                          "already did) — waiting longer for that file")
                got = await _recover_from_staging(
                    save_path, _click_ts, verbose, wait_s=_STAGING_WAIT_S * 2)
            else:
                _click_ts = time.time()
                _already_clicked = True
                got = await _click_and_capture(
                    page, lambda: _cdp_click(page, dl_button),
                    save_path, verbose, "legacy button")
            # Clear the marker so subsequent slides don't race on it.
            try:
                await page.evaluate(
                    "document.querySelectorAll('[data-lotus-picked]')"
                    ".forEach(el => el.removeAttribute('data-lotus-picked'))"
                )
            except Exception: pass
            if got and _accept_fullres(save_path, "downloaded via legacy button", verbose):
                return str(save_path)
        else:
            if verbose:
                print("[bot] no Download button found within this image's bubble — falling back")
    except Exception as e:
        if verbose: print(f"[bot] scoped-download path failed: {e}")

    # FALLBACK 2 — Playwright APIRequestContext fetch. Uses the browser's
    # cookie jar but runs OUTSIDE the page's JS context, so CORS from
    # lh3.googleusercontent.com doesn't apply. For Google image CDN URLs
    # we request the FULL-SIZE original (`=s0`) rather than the inline
    # thumbnail — the <img src> Gemini serves is a downsized preview
    # (~130 KB). Full-size typically runs several MB.
    try:
        src = await img_loc.get_attribute("src")
        if src and src.startswith("http"):
            # Google photo/image CDN URLs accept a size suffix after "=".
            # Strip any existing suffix and request full-resolution.
            if "googleusercontent.com" in src or "ggpht.com" in src:
                # Everything after a trailing "=..." is a size directive
                # (e.g. "=w540-h675-p-k-no"); replace it with "=s0" to get
                # the original resolution.
                base = src.split("=", 1)[0]
                full_src = base + "=s0"
            else:
                full_src = src
            print(f"[bot] trying request-context fetch: {full_src[:100]}")
            ctx = page.context
            resp = await ctx.request.get(full_src, timeout=45_000)
            if resp.ok:
                body = await resp.body()
                if body:
                    save_path.write_bytes(body)
                    if _accept_fullres(save_path, "request-context fetched", verbose):
                        return str(save_path)
                # =s0 gave a preview/empty body — retry without the size suffix
                # (some URLs reject =s0).
                if full_src != src:
                    resp = await ctx.request.get(src, timeout=30_000)
                    if resp.ok:
                        body = await resp.body()
                        if body:
                            save_path.write_bytes(body)
                            if _accept_fullres(save_path, "request-context (raw)", verbose):
                                return str(save_path)
            else:
                if verbose:
                    print(f"[bot] request-context status {resp.status}")
    except Exception as e:
        if verbose: print(f"[bot] request-context fetch failed: {e}")

    # FALLBACK 3 — direct in-page src fetch (blob:/data: URLs only work here).
    try:
        src = await img_loc.get_attribute("src")
        print(f"[bot] download src (in-page fallback): {str(src)[:100]}")
        if src:
            if src.startswith("data:"):
                import base64
                try:
                    _, b64 = src.split(",", 1)
                    save_path.write_bytes(base64.b64decode(b64))
                    if _accept_fullres(save_path, "saved data-URL", verbose):
                        return str(save_path)
                except Exception as e:
                    if verbose: print(f"[bot] data: parse failed: {e}")
            if src.startswith("blob:") or src.startswith("http"):
                try:
                    b64 = await page.evaluate(
                        """async (u) => {
                            const r = await fetch(u);
                            const buf = await r.arrayBuffer();
                            const bytes = new Uint8Array(buf);
                            let bin = '';
                            for (let i=0; i<bytes.length; i++)
                                bin += String.fromCharCode(bytes[i]);
                            return btoa(bin);
                        }""", src)
                    import base64
                    if b64:
                        save_path.write_bytes(base64.b64decode(b64))
                        if _accept_fullres(save_path, "fetched src", verbose):
                            return str(save_path)
                except Exception as e:
                    if verbose: print(f"[bot] src-fetch path failed: {e}")
    except Exception as e:
        if verbose: print(f"[bot] src lookup failed: {e}")

    # FALLBACK 4 — Canvas capture. If Gemini revoked the blob URL before
    # we got here, the <img> still has the decoded bitmap in memory (blob
    # revocation frees the URL, not the cached image data). Draw it to an
    # offscreen canvas and read as PNG data-URL. Blob-revocation-proof and
    # doesn't depend on a Playwright download event firing.
    try:
        data_url = await img_loc.evaluate("""
            (img) => {
                if (!img || !img.complete || !img.naturalWidth) return null;
                try {
                    const c = document.createElement('canvas');
                    c.width = img.naturalWidth;
                    c.height = img.naturalHeight;
                    c.getContext('2d').drawImage(img, 0, 0);
                    return c.toDataURL('image/png');
                } catch (e) { return 'ERR:' + e.message; }
            }
        """)
        if isinstance(data_url, str) and data_url.startswith("data:image/"):
            import base64
            _, b64 = data_url.split(",", 1)
            save_path.write_bytes(base64.b64decode(b64))
            # Canvas capture reads the *displayed* bitmap (img.naturalWidth),
            # which is the downscaled preview unless Gemini rendered full-res
            # inline — so this almost always fails the full-res gate. That's
            # intended: a ~1024px capture is exactly the low-res junk we refuse
            # to ship (it was the source of the 1024x765 "saved" frames).
            if _accept_fullres(save_path, "canvas-capture", verbose):
                return str(save_path)
        elif isinstance(data_url, str) and data_url.startswith("ERR:"):
            if verbose: print(f"[bot] canvas-capture rejected: {data_url[4:]}")
    except Exception as e:
        if verbose: print(f"[bot] canvas-capture path failed: {e}")

    # NO screenshot fallback — element screenshots at browser DPI
    # include the surrounding UI overlay ("Try again" text, toolbar)
    # and look terrible for demo. Better to leave a gap the user can
    # manually regen than ship a wonky screenshot.
    if verbose:
        print("[bot] ALL proper download strategies failed — leaving a gap for manual regen")
    return None


async def _ensure_page_pool(count: int, verbose: bool = True) -> list:
    """Return a list of `count` Playwright Page objects, all in the same
    persistent context (one Chromium, N tabs). Creates new tabs as needed.
    The first page is the main one (index 0); additional tabs are new_page()."""
    await _ensure_browser(verbose=verbose)
    pages = list(_context.pages)
    while len(pages) < count:
        p = await _context.new_page()
        p.set_default_timeout(30_000)
        pages.append(p)
        if verbose:
            print(f"[bot] opened tab #{len(pages)}/{count}")
    # Navigate all pages that aren't already on Gemini.
    for p in pages[:count]:
        try:
            if "gemini.google.com" not in (p.url or ""):
                await p.goto(GEMINI_URL, wait_until="domcontentloaded", timeout=30_000)
        except Exception:
            pass
    return pages[:count]


async def _render_on_page(page, prompt: str, save_to: str,
                          wait_timeout: float, verbose: bool,
                          label: str = "") -> Optional[str]:
    """One full render on a specific page: navigate fresh → send → wait → download."""
    tag = f"[tab{label}]" if label else "[bot]"
    try:
        await page.goto(GEMINI_URL, wait_until="domcontentloaded", timeout=30_000)
        await page.wait_for_timeout(1500)
        await _dismiss_modals(page, verbose=False)
    except Exception as e:
        if verbose: print(f"{tag} goto failed: {e}")
        return None
    for attempt in (1, 2):
        if not await _send_prompt(page, prompt, verbose=verbose):
            if attempt == 2: return None
            continue
        img = await _wait_for_image_element(
            page, timeout_s=wait_timeout, verbose=verbose)
        if img:
            return await _download_image(page, img, save_to, verbose=verbose)
        if verbose:
            print(f"{tag} attempt {attempt}/2 timed out" +
                  (" — retrying" if attempt == 1 else " — giving up"))
    return None


async def _send_in_same_chat(page, prompt: str, prev_img_count: int,
                             wait_timeout: float, verbose: bool,
                             label: str = "") -> Optional[object]:
    """Send a prompt IN THE CURRENT CONVERSATION (no navigation). Waits
    for a NEW image to appear (img count > prev_img_count). Returns the
    new image locator or None on timeout/failure.

    Used by the post-batch flow where one tab drains all of a post's 10
    prompts in sequence, keeping every slide in the same Gemini chat."""
    tag = f"[tab{label}]" if label else "[bot]"
    if not await _send_prompt(page, prompt, verbose=verbose):
        if verbose: print(f"{tag} send failed")
        return None
    deadline = time.time() + wait_timeout
    while time.time() < deadline:
        try:
            info = await page.evaluate("""
                () => {
                    const imgs = [...document.querySelectorAll('img')]
                        .filter(i => {
                            const r = i.getBoundingClientRect();
                            return r.width >= 150 && r.height >= 150 &&
                                   !!i.src && !i.src.startsWith('chrome-');
                        });
                    return imgs.length;
                }
            """)
            streaming = await page.evaluate("""
                () => !!(document.querySelector('[data-is-streaming="true"]') ||
                         """ + _JS_STOP_BTN_PRESENT + """)
            """)
            if info > prev_img_count and not streaming:
                await page.wait_for_timeout(800)
                imgs = await page.locator("img").all()
                best, best_area = None, 0
                for img in imgs:
                    try:
                        box = await img.bounding_box()
                        if not box: continue
                        a = box["width"] * box["height"]
                        if a >= 150 * 150 and a > best_area:
                            best, best_area = img, a
                    except Exception: continue
                return best
        except Exception: pass
        await asyncio.sleep(2.0)
    if verbose: print(f"{tag} timed out waiting for new image")
    return None


async def _count_images(page) -> int:
    try:
        return await page.evaluate("""
            () => [...document.querySelectorAll('img')]
                .filter(i => {
                    const r = i.getBoundingClientRect();
                    return r.width >= 150 && r.height >= 150 &&
                           !!i.src && !i.src.startsWith('chrome-');
                }).length
        """)
    except Exception:
        return 0


async def _snapshot_image_srcs(page) -> set:
    """Return the set of `src` URLs of every image currently in the DOM
    (no size filter — prior slides may be scrolled off-screen with zero
    bounding-box and would otherwise slip through as 'new'). Used as a
    before-send baseline so we can identify which image is genuinely NEW
    after a prompt."""
    try:
        srcs = await page.evaluate("""
            () => [...document.querySelectorAll('img')]
                .map(i => i.src || i.currentSrc || '')
                .filter(s => !!s && !s.startsWith('chrome-'))
        """)
        return set(srcs or [])
    except Exception:
        return set()


async def _find_new_image_locator(page, seen_srcs: set, verbose: bool = False):
    """Find a Playwright Locator for the LATEST chat-message image.

    Picks the image that is LAST in document order among images whose src
    isn't in `seen_srcs`. Doc-order-last is the most recent message bubble
    — important because Gemini re-allocates blob URLs for PRIOR messages
    too when a new turn arrives, so a simple src-set diff can light up
    multiple candidates. The latest one is always furthest down the DOM.
    Returns None if no new image is present."""
    try:
        info = await page.evaluate("""
            (seen) => {
                const seenSet = new Set(seen || []);
                const all = [...document.querySelectorAll('img')]
                    .map((i, idx) => {
                        const r = i.getBoundingClientRect();
                        const s = i.src || i.currentSrc || '';
                        return {src: s, area: r.width * r.height,
                                w: r.width, h: r.height, dom_idx: idx};
                    })
                    .filter(o => !!o.src && !o.src.startsWith('chrome-'));
                const newOnes = all.filter(o => !seenSet.has(o.src));
                const big = newOnes.filter(o => o.w >= 150 && o.h >= 150);
                // Doc-order LAST = most recently appended = latest message bubble.
                big.sort((a, b) => b.dom_idx - a.dom_idx);
                return {
                    total: all.length,
                    new_total: newOnes.length,
                    new_big: big.length,
                    picked: big.length ? big[0].src : null,
                    picked_area: big.length ? big[0].area : 0,
                    picked_idx: big.length ? big[0].dom_idx : -1,
                };
            }
        """, list(seen_srcs))
        if verbose:
            print(f"[diag] imgs total={info.get('total')} "
                  f"new={info.get('new_total')} new_big={info.get('new_big')} "
                  f"picked_idx={info.get('picked_idx')} "
                  f"picked_area={info.get('picked_area')} "
                  f"picked={(info.get('picked') or '')[:80]}")
        new_src = info.get("picked") if info else None
        if not new_src:
            return None
        # Target THIS specific element by DOM index, not by src — src may
        # mutate again between now and the download.
        locs = page.locator("img")
        try:
            return locs.nth(info["picked_idx"])
        except Exception:
            return page.locator(f'img[src="{new_src}"]').last
    except Exception as e:
        if verbose: print(f"[diag] find-new-image err: {e}")
        return None


async def _find_image_index_for_prompt(page, prompt_text: str,
                                        verbose: bool = False) -> int:
    """Return the index into `document.querySelectorAll('img')` of the
    model-response image that corresponds to the user message containing
    `prompt_text`.

    We anchor on the PROMPT text because it's stable — it renders into
    the user's bubble and stays there for the whole conversation, even
    as Gemini rewrites blob URLs on the model side. For each prompt we
    find the user-turn element, then walk forward through the DOM to
    the next <img> that's large enough to be a generated image.

    Returns -1 if not found.
    """
    try:
        # Anchor on the SUFFIX of the prompt, not the prefix. NB2 prompts
        # share long opening headers (aspect, camera spec, lighting
        # boilerplate, etc.) — 200 chars of prefix isn't enough to
        # disambiguate slides in the same carousel, and even 1000 chars
        # often collides. The BAKED TEXT block at the END of each prompt
        # carries per-slide unique content (specific headlines, numbers,
        # captions). Matching on the trailing 200 chars makes the needle
        # near-globally unique for these prompt templates.
        text = (prompt_text or "").strip()
        if not text:
            return -1
        needle = text[-200:] if len(text) > 200 else text
        idx = await page.evaluate("""
            (needle) => {
                const n = needle.toLowerCase();
                const imgs = Array.from(document.querySelectorAll('img'));
                // All elements whose inner text contains the needle AND
                // whose own text isn't huge (avoid matching <body>).
                const MAX_HOST_LEN = Math.max(n.length * 8, 4000);
                const candidates = [];
                const tw = document.createTreeWalker(
                    document.body, NodeFilter.SHOW_ELEMENT, null);
                let el = tw.nextNode();
                while (el) {
                    const txt = (el.innerText || '').toLowerCase();
                    if (txt.length <= MAX_HOST_LEN && txt.includes(n)) {
                        candidates.push(el);
                    }
                    el = tw.nextNode();
                }
                if (!candidates.length) return -1;
                // The SMALLEST matching element (deepest in the tree) is
                // the user-bubble itself, not an ancestor container.
                candidates.sort((a, b) =>
                    (a.innerText||'').length - (b.innerText||'').length);
                const bubble = candidates[0];
                // Walk forward in document order to find the next <img>
                // with render-worthy dimensions.
                function nextElement(node) {
                    if (node.firstElementChild) return node.firstElementChild;
                    while (node) {
                        if (node.nextElementSibling) return node.nextElementSibling;
                        node = node.parentElement;
                    }
                    return null;
                }
                let cur = nextElement(bubble);
                while (cur) {
                    if (cur.tagName === 'IMG') {
                        const r = cur.getBoundingClientRect();
                        const w = Math.max(r.width, cur.naturalWidth || 0);
                        const h = Math.max(r.height, cur.naturalHeight || 0);
                        const s = cur.src || cur.currentSrc || '';
                        if (w >= 150 && h >= 150 && s && !s.startsWith('chrome-')) {
                            return imgs.indexOf(cur);
                        }
                    }
                    cur = nextElement(cur);
                }
                return -1;
            }
        """, needle)
        if verbose:
            print(f"[prompt-match] suffix={needle[-40:]!r} → img_idx={idx}")
        return int(idx) if idx is not None else -1
    except Exception as e:
        if verbose: print(f"[prompt-match] err: {e}")
        return -1


async def _current_mode_label(page) -> str:
    """Return Gemini's currently-selected model/level as shown on the mode
    picker, without opening or changing anything.

    The picker button's aria-label is "Open mode picker, currently <Model>
    <Level>" (suffix added ~2026-06). We only read it, so this is safe to
    call on every batch — it's what makes "why was this run slow?"
    answerable from the log instead of guessable."""
    try:
        return await page.evaluate("""
            () => {
                const b = Array.from(document.querySelectorAll('button, [role="button"]'))
                    .find(e => (e.getAttribute('aria-label') || '')
                        .toLowerCase().trim().startsWith('open mode picker'));
                if (!b) return '';
                const a = (b.getAttribute('aria-label') || '').trim();
                const i = a.toLowerCase().indexOf('currently');
                return i >= 0 ? a.slice(i + 'currently'.length).trim() : a;
            }
        """) or ""
    except Exception:
        return ""


async def _enable_thinking_mode(page, verbose: bool = False,
                                thinking_level: str = "Extended",
                                model: str = "3.1 Pro") -> bool:
    """Set Gemini's model + thinking level via the composer's mode picker.

    `model` is any part of the menu label. Live menu as of 2026-12-24:
    "Auto", "4 Hydrogen", "Neon", "Carbon", plus a "Thinking level" submenu
    with "Low" / "Medium" / "High".
    Pass a falsy `thinking_level` to set the model only and leave the
    thinking level untouched. Callers that want to leave the picker alone
    entirely should simply not call this — see `_current_mode_label`.

    `thinking_level` is matched case-insensitively against the start of the
    submenu items ("High Extra thorough"). Older menus used "Standard" /
    "Extended". Call sites can downgrade to
    Standard for long prompts where Extended tends to hang (observed:
    prompts ≥ ~1800 chars on Extended frequently produce no response).

    UI shape (verified 2026-05-19):
      • the model/mode button next to the prompt input has
        aria-label="Open mode picker, currently <Model> <Level>" (the
        suffix was added ~2026-06; match by prefix) and shows the current
        model name as its textContent ("Flash-Lite", "3.1 Pro", …)
      • clicking it opens a menu of <gem-menu-item role="menuitem">
        entries with EMPTY aria-label — match by textContent:
          - "3.1 Pro Advanced maths and code"   (model)
          - "Thinking level Extended"           (thinking level)
        plus other model variants ("3.1 Flash-Lite Fastest answers", …)
      • the menu closes on each item click, so we reopen between selections
    Returns True if both selections succeed or were already set; False if
    the picker can't be opened or either item is missing.
    """
    # Empty/None means "leave the thinking level alone" — don't coerce it
    # back to a default, or model-only callers silently get Extended.
    wanted_level = (thinking_level or "").strip()
    # Already right (e.g. "Carbon High") - leave the menu closed.
    if (await _current_mode_label(page)).lower() == f"{model} {wanted_level}".strip().lower():
        if verbose: print(f"[bot] thinking-mode: already {model} {wanted_level}".rstrip())
        return True
    try:
        await _dismiss_modals(page, verbose=False)
    except Exception: pass

    async def _open_mode_picker() -> bool:
        try:
            return bool(await page.evaluate("""
                () => {
                    const b = Array.from(document.querySelectorAll('button, [role="button"]'))
                        .find(e => {
                            const a = (e.getAttribute('aria-label') || '').toLowerCase().trim();
                            // Gemini now appends the current model/level to the
                            // label, e.g. "open mode picker, currently pro extended"
                            // — match by prefix, not exact equality (2026-06-13).
                            if (!a.startsWith('open mode picker')) return false;
                            const r = e.getBoundingClientRect();
                            return r.width > 0 && r.height > 0;
                        });
                    if (!b) return false;
                    b.click();
                    return true;
                }
            """))
        except Exception as e:
            if verbose: print(f"[bot] thinking-mode: open picker err: {e}")
            return False

    async def _pick_menu_item(needle: str) -> dict:
        """Click the first <gem-menu-item> whose textContent contains
        `needle` (case-insensitive). Returns {picked, alreadyOn, seen?}."""
        try:
            return await page.evaluate("""
                (needle) => {
                    needle = needle.toLowerCase();
                    const items = Array.from(document.querySelectorAll(
                        '[role="menuitem"], [role="menuitemradio"], gem-menu-item'
                    ));
                    const visible = items.filter(e => {
                        const r = e.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    });
                    const target = visible.find(e =>
                        (e.textContent || '').toLowerCase().includes(needle)
                    );
                    if (!target) {
                        return {
                            picked: false,
                            seen: visible.slice(0, 25).map(e =>
                                (e.textContent || '').trim().slice(0, 60)
                            ).filter(Boolean),
                        };
                    }
                    const checked = (target.getAttribute('aria-checked') || '').toLowerCase() === 'true';
                    if (!checked) target.click();
                    return {picked: true, alreadyOn: checked,
                            label: (target.textContent || '').trim().slice(0, 80)};
                }
            """, needle)
        except Exception as e:
            if verbose: print(f"[bot] thinking-mode: pick {needle!r} err: {e}")
            return {"picked": False}

    # Step 1 — pick the requested model.
    wanted_model = (model or "3.1 Pro").strip()
    if not await _open_mode_picker():
        if verbose: print("[bot] thinking-mode: 'Open mode picker' button not found")
        return False
    await page.wait_for_timeout(600)
    model_pick = await _pick_menu_item(wanted_model.lower())
    if not model_pick.get("picked"):
        if verbose:
            print(f"[bot] thinking-mode: {wanted_model!r} item not in menu. "
                  f"Seen: {model_pick.get('seen')}")
        try: await page.keyboard.press("Escape")
        except Exception: pass
        return False
    if verbose:
        state = "already on" if model_pick.get("alreadyOn") else "selected"
        print(f"[bot] thinking-mode: model {state} ({model_pick.get('label')!r})")
    await page.wait_for_timeout(500)

    # Model-only mode — caller doesn't want the thinking level touched.
    if not wanted_level:
        try: await page.keyboard.press("Escape")
        except Exception: pass
        return True

    # Step 2 — set thinking level to Extended. Reopen the picker (menu
    # closes after the model click). "Thinking level X" is a submenu
    # trigger (aria-haspopup="true"): X is the *current* level, so the
    # label changes per model — match by text prefix instead. Clicking
    # it opens a submenu containing:
    #   "Standard Best for most questions"
    #   "Extended Complex problem solving"
    # SUPERSEDED 2026-08-19: Gemini flattened this menu. "Extended thinking
    # Complex problem solving" is now a TOP-LEVEL sibling of the models, and
    # the "Thinking level …" submenu trigger no longer exists. The flat-menu
    # branch above handles the current UI; this submenu walk is kept only as a
    # fallback for older builds.
    # An already-selected model isn't clicked, so the menu is still open and
    # another click on the picker would close it.
    if not model_pick.get("alreadyOn") and not await _open_mode_picker():
        if verbose: print("[bot] thinking-mode: couldn't reopen picker for thinking level")
        return False
    await page.wait_for_timeout(600)

    # Gemini FLATTENED this menu (observed live 2026-08-19): "Extended
    # thinking Complex problem solving" is now a TOP-LEVEL item sitting
    # beside the models, not behind a "Thinking level …" submenu trigger.
    # The submenu walk below therefore never found its trigger and returned
    # False, so the level was silently never applied — the model got set and
    # thinking did not. Try the flat layout first, fall back to the submenu.
    try:
        flat = await page.evaluate(r"""
            (want) => {
                const items = Array.from(document.querySelectorAll('[role="menuitem"], gem-menu-item'))
                    .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
                const norm = s => (s || '').toLowerCase().replace(/\s+/g, ' ').trim();
                const target = items.find(e => norm(e.textContent).startsWith(want));
                if (!target) return {found: false};
                // Do NOT click a toggle that is already on — that would turn
                // Extended thinking back OFF.
                const state = target.getAttribute('aria-checked')
                           || target.getAttribute('aria-selected');
                const label = (target.textContent || '').trim().slice(0, 60);
                if (state === 'true') return {found: true, already: true, label};
                target.dispatchEvent(new MouseEvent('mouseenter', {bubbles: true}));
                target.click();
                return {found: true, already: false, label};
            }
        """, wanted_level.lower())
    except Exception as e:
        if verbose: print(f"[bot] thinking-mode: flat-menu probe err: {e}")
        flat = {"found": False}
    if flat.get("found"):
        if verbose:
            verb = "already set" if flat.get("already") else "selected"
            print(f"[bot] thinking-mode: {verb} {flat.get('label')!r} (flat menu)")
        await page.wait_for_timeout(400)
        for _ in range(2):
            try: await page.keyboard.press("Escape")
            except Exception: pass
        return True

    try:
        trigger = await page.evaluate("""
            () => {
                const items = Array.from(document.querySelectorAll('[role="menuitem"], gem-menu-item'))
                    .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
                const target = items.find(e =>
                    (e.textContent || '').toLowerCase().includes('thinking level')
                );
                if (!target) {
                    return {found: false, seen: items.slice(0, 20).map(e =>
                        (e.textContent || '').trim().slice(0, 60)).filter(Boolean)};
                }
                target.dispatchEvent(new MouseEvent('mouseenter', {bubbles: true}));
                target.dispatchEvent(new MouseEvent('mouseover', {bubbles: true}));
                target.click();
                return {found: true,
                        label: (target.textContent || '').trim().slice(0, 60)};
            }
        """)
    except Exception as e:
        if verbose: print(f"[bot] thinking-mode: open submenu err: {e}")
        trigger = {"found": False}

    if not trigger.get("found"):
        if verbose:
            print("[bot] thinking-mode: 'Thinking level …' submenu trigger not found. "
                  f"Seen: {trigger.get('seen')}")
        try: await page.keyboard.press("Escape")
        except Exception: pass
        return False
    if verbose:
        print(f"[bot] thinking-mode: opened submenu via {trigger.get('label')!r}")
    await page.wait_for_timeout(700)

    # If the current label already matches the wanted level, the submenu
    # is just confirming the active state — close it and call it done.
    if wanted_level.lower() in (trigger.get("label") or "").lower():
        if verbose: print(f"[bot] thinking-mode: thinking level already {wanted_level}")
        try: await page.keyboard.press("Escape")
        except Exception: pass
        try: await page.keyboard.press("Escape")
        except Exception: pass
        return True

    try:
        ext_pick = await page.evaluate("""
            (wanted) => {
                const items = Array.from(document.querySelectorAll('[role="menuitem"], gem-menu-item'))
                    .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
                // The submenu's "<level> …" item lives to the right of
                // the parent — pick the rightmost match to avoid the
                // parent trigger if its label also ends up containing
                // the same word.
                const re = new RegExp('^\\\\s*' + wanted.toLowerCase() + '\\\\b', 'i');
                const matches = items.filter(e => re.test(e.textContent || ''));
                if (!matches.length) {
                    return {picked: false, seen: items.slice(0, 25).map(e =>
                        (e.textContent || '').trim().slice(0, 60)).filter(Boolean)};
                }
                matches.sort((a, b) => b.getBoundingClientRect().x - a.getBoundingClientRect().x);
                const target = matches[0];
                target.click();
                return {picked: true,
                        label: (target.textContent || '').trim().slice(0, 80)};
            }
        """, wanted_level)
    except Exception as e:
        if verbose: print(f"[bot] thinking-mode: submenu pick err: {e}")
        ext_pick = {"picked": False}

    try: await page.keyboard.press("Escape")
    except Exception: pass
    try: await page.keyboard.press("Escape")
    except Exception: pass
    await page.wait_for_timeout(300)

    if not ext_pick.get("picked"):
        if verbose:
            print(f"[bot] thinking-mode: {wanted_level!r} option not in submenu. "
                  f"Seen: {ext_pick.get('seen')}")
        return False
    if verbose:
        print(f"[bot] thinking-mode: thinking level selected ({ext_pick.get('label')!r})")
    return True


# Budget for waiting on Gemini's "Upload and tools" menu to finish painting
# after a new chat: _CREATE_IMAGE_POLL_TRIES x _CREATE_IMAGE_POLL_MS per
# attempt (~6 s), x3 attempts. Generous on purpose — losing this race silently
# costs an entire batch, while an extra second here costs nothing.
_CREATE_IMAGE_POLL_TRIES = 12
_CREATE_IMAGE_POLL_MS = 500


async def _select_create_image_tool(page, verbose: bool = False) -> bool:
    """ALWAYS enable Gemini's "Create image" tool for the current conversation.

    Gemini moved image generation into the "Upload and tools" (`+`) menu —
    without selecting it, Gemini replies with a TEXT description instead of an
    image. This runs a retry loop that, on EACH attempt:
      1. dismisses any modal / popup window that opened over the composer
         (feature announcements, banners, or a leftover-open menu),
      2. opens the "Upload and tools" menu (aria-label prefix "upload and tools"),
      3. clicks the "Create image" item (role menuitem/checkbox/option, matched
         by text; skips the click if it's already checked),
      4. re-opens the menu to VERIFY "Create image" ended up checked.

    Returns True only once the tool is confirmed selected (or already on).
    Never raises.
    """
    _OPEN_JS = """
        () => {
            const b = Array.from(document.querySelectorAll('button, [role="button"]'))
                .find(e => {
                    const a = (e.getAttribute('aria-label') || '').toLowerCase().trim();
                    if (!a.startsWith('upload and tools')) return false;
                    const r = e.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                });
            if (!b) return {opened: false};
            b.click();
            return {opened: true};
        }
    """
    # Match "Create image" across the menu-item roles Gemini uses; tolerate a
    # trailing "New" badge and extra whitespace. Returns checked-state too.
    _PICK_JS = """
        (doClick) => {
            const items = Array.from(document.querySelectorAll(
                '[role="menuitemcheckbox"], [role="menuitem"], [role="option"], gem-menu-item, button'
            )).filter(e => { const r = e.getBoundingClientRect();
                             return r.width > 0 && r.height > 0; });
            const norm = e => (e.textContent || '').replace(/\\s+/g, ' ')
                                 .replace(/\\bnew\\b/i, '').trim().toLowerCase();
            const target = items.find(e => norm(e) === 'create image' ||
                                           norm(e).startsWith('create image'));
            if (!target) {
                return {found: false, seen: [...new Set(items.map(e =>
                    (e.textContent||'').replace(/\\s+/g,' ').trim().slice(0,32))
                    .filter(Boolean))].slice(0, 20)};
            }
            const checked = (target.getAttribute('aria-checked') || '')
                              .toLowerCase() === 'true';
            if (doClick && !checked) target.click();
            return {found: true, checked};
        }
    """

    for attempt in range(1, 4):
        try:
            await _dismiss_modals(page, verbose=False)
        except Exception:
            pass

        try:
            opened = await page.evaluate(_OPEN_JS)
        except Exception as e:
            if verbose: print(f"[bot] create-image open err (try {attempt}): {e}")
            opened = {"opened": False}
        if not opened or not opened.get("opened"):
            if verbose:
                print(f"[bot] create-image: 'Upload and tools' not found (try {attempt})")
            await page.wait_for_timeout(600)
            continue

        # Poll until the menu has finished rendering, instead of sampling it
        # once after a flat 500 ms. Right after _start_new_chat, Gemini paints
        # this menu in three stages: nothing (the click registers but no menu
        # yet) -> a compact form carrying only 'Upload files' / 'Add from
        # Drive' / 'More uploads' -> the full list, where 'Create image' first
        # exists as a menuitemcheckbox. A single 500 ms sample lands on that
        # boundary, so with only 3 attempts whether the tool got enabled was a
        # coin flip — and when it lost, Gemini answered every prompt of the
        # batch with prose instead of an image.
        #
        # We do NOT click 'More uploads' to force the compact form open: that
        # is an upload-source submenu, not where the Create* items live, and
        # clicking it can raise a file picker. The menu fills in on its own.
        pick = {"found": False}
        for probe_i in range(_CREATE_IMAGE_POLL_TRIES):
            try:
                probe = await page.evaluate(_PICK_JS, False)
            except Exception as e:
                if verbose: print(f"[bot] create-image probe err (try {attempt}): {e}")
                probe = {"found": False}
            if probe and probe.get("found"):
                # Menu is ready — now re-run with doClick so the checkbox is
                # actually ticked (skipped internally when already checked).
                try:
                    pick = await page.evaluate(_PICK_JS, True)
                except Exception as e:
                    if verbose: print(f"[bot] create-image pick err (try {attempt}): {e}")
                    pick = {"found": False}
                break
            # Half-way through the budget, re-issue the open click once — this
            # covers the case where the first click was swallowed outright
            # rather than the menu merely being slow to paint.
            if probe_i == _CREATE_IMAGE_POLL_TRIES // 2:
                try:
                    await page.evaluate(_OPEN_JS)
                except Exception:
                    pass
            await page.wait_for_timeout(_CREATE_IMAGE_POLL_MS)
        try: await page.keyboard.press("Escape")
        except Exception: pass
        await page.wait_for_timeout(400)

        if not pick or not pick.get("found"):
            if verbose:
                print(f"[bot] create-image: item not in menu (try {attempt}). "
                      f"Seen: {pick.get('seen') if pick else 'n/a'}")
            continue
        if pick.get("checked"):
            if verbose: print(f"[bot] create-image: already enabled (try {attempt})")
            return True

        # We just clicked it — VERIFY it's now checked by reopening the menu.
        try:
            await _dismiss_modals(page, verbose=False)
            reopen = await page.evaluate(_OPEN_JS)
            if reopen and reopen.get("opened"):
                await page.wait_for_timeout(400)
                verify = await page.evaluate(_PICK_JS, False)
                try: await page.keyboard.press("Escape")
                except Exception: pass
                await page.wait_for_timeout(300)
                if verify and verify.get("found") and verify.get("checked"):
                    if verbose: print(f"[bot] create-image: enabled + verified (try {attempt})")
                    return True
        except Exception:
            pass
        if verbose:
            print(f"[bot] create-image: clicked but not verified (try {attempt}) — retrying")
        await page.wait_for_timeout(600)

    if verbose:
        print("[bot] create-image: FAILED to enable after 3 attempts")
    return False


async def _start_new_chat(page, verbose: bool = False) -> bool:
    """Open a fresh Gemini conversation so the caller gets an empty chat
    history. Tries the sidebar "New chat" control first; falls back to a
    cache-busting navigation that forces a new thread."""
    # 1) Try clicking the sidebar "New chat" button.
    try:
        clicked = await page.evaluate("""
            () => {
                const btn = Array.from(document.querySelectorAll(
                    'button, a'
                )).find(el => {
                    const a = (el.getAttribute('aria-label')||'').toLowerCase().trim();
                    const d = (el.getAttribute('data-test-id')||'').toLowerCase().trim();
                    const tt = (el.getAttribute('mattooltip')||'').toLowerCase().trim();
                    return a === 'new chat' || a === 'start new chat' ||
                           a === 'new conversation' ||
                           d === 'new-chat-button' ||
                           tt === 'new chat';
                });
                if (!btn) return false;
                const r = btn.getBoundingClientRect();
                if (r.width < 1 || r.height < 1) return false;
                btn.click();
                return true;
            }
        """)
        if clicked:
            await page.wait_for_timeout(1200)
            if verbose: print("[bot] new chat opened via sidebar button")
            return True
    except Exception:
        pass
    # 2) Fallback — goto /app with a cache-busting hash so Gemini treats it
    # as a fresh load (most reliable way to clear conversation state).
    try:
        await page.goto(GEMINI_URL, wait_until="domcontentloaded", timeout=30_000)
        await page.wait_for_timeout(1200)
        if verbose: print("[bot] new chat via page.goto reload")
        return True
    except Exception as e:
        if verbose: print(f"[bot] new-chat fallback failed: {e}")
        return False


async def _click_regenerate(page, verbose: bool = False) -> bool:
    """Click Gemini's 'Regenerate' / 'Redo' / 'Try again' button on the
    most recent assistant response. Used when a prompt comes back as a
    text-only answer instead of an image — Gemini's Thinking model often
    does research/report instead of gen on the first try, and clicking
    regenerate kicks it into image mode."""
    try:
        # Look for the button among model-response action buttons. The
        # aria-label is typically "Regenerate response" or similar; the
        # text or tooltip is "Regenerate". Match all three ways.
        clicked = await page.evaluate("""
            () => {
                const wantsRegen = (s) => {
                    s = (s||'').toLowerCase().trim();
                    return s === 'regenerate' ||
                           s.startsWith('regenerate ') ||
                           s === 'regenerate response' ||
                           s === 'redo' ||
                           s.startsWith('redo ') ||
                           s === 'try again' ||
                           s === 'rewrite';
                };
                // Find ALL candidate buttons, then pick the one furthest
                // down in the DOM (most recent response).
                const all = Array.from(document.querySelectorAll(
                    'button, [role="button"], [role="menuitem"]'
                )).filter(b => {
                    const a = b.getAttribute('aria-label') || '';
                    const t = b.textContent || '';
                    const tt = b.getAttribute('mattooltip') || '';
                    if (!(wantsRegen(a) || wantsRegen(t) || wantsRegen(tt))) return false;
                    const r = b.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                });
                if (!all.length) {
                    // Alternate path — the regenerate control may be
                    // hidden inside a "More options" overflow menu that
                    // pops up on hover. Try clicking that first, then
                    // requery.
                    const more = Array.from(document.querySelectorAll(
                        'button[aria-label*="more" i], button[aria-label*="options" i]'
                    )).filter(b => {
                        const r = b.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    });
                    if (more.length) {
                        more[more.length - 1].click();
                    }
                    return false;
                }
                all[all.length - 1].click();
                return true;
            }
        """)
        if clicked:
            if verbose: print("[bot] clicked Regenerate on last response")
            await page.wait_for_timeout(500)
            # Since 2026-12 "Redo" opens a menu (Personalise / Try again).
            await page.evaluate("""
                () => [...document.querySelectorAll('[role="menuitem"]')]
                    .find(e => e.getBoundingClientRect().width > 0 &&
                               (e.textContent || '').trim().toLowerCase() === 'try again')
                    ?.click()
            """)
            return True
        # Second pass — if an overflow menu was opened by the first try,
        # the Regenerate item may now be visible as a menuitem.
        clicked2 = await page.evaluate("""
            () => {
                const items = Array.from(document.querySelectorAll(
                    '[role="menuitem"], [role="menuitemradio"]'
                )).filter(el => {
                    const a = (el.getAttribute('aria-label') || '').toLowerCase();
                    const t = (el.textContent || '').toLowerCase();
                    return a.includes('regenerate') || a.includes('redo') ||
                           t.includes('regenerate') || t.includes('redo');
                });
                if (items.length) {
                    items[items.length - 1].click();
                    return true;
                }
                return false;
            }
        """)
        if clicked2:
            if verbose: print("[bot] clicked Regenerate from overflow menu")
            await page.wait_for_timeout(500)
            return True
    except Exception as e:
        if verbose: print(f"[bot] regenerate click err: {e}")
    if verbose: print("[bot] no Regenerate button found")
    return False


async def _click_stop_response(page, verbose: bool = False) -> bool:
    """Click Gemini's 'Stop response' button to interrupt an in-progress
    generation. Used after the per-slide image wait gives up so the next
    slide doesn't have to burn the full _wait_gemini_idle timeout."""
    try:
        clicked = await page.evaluate("""
            () => {
                const cands = Array.from(document.querySelectorAll(
                    'button[aria-label], button[data-testid]'
                ));
                for (const b of cands) {
                    const a = (b.getAttribute('aria-label')||'').toLowerCase().trim();
                    const t = (b.getAttribute('data-testid')||'').toLowerCase().trim();
                    const labelMatch = a === 'stop' || a.startsWith('stop ') ||
                                       a === 'stop response' || a === 'stop generating';
                    const testidMatch = t === 'stop-button' || t === 'stop_button' ||
                                        t.endsWith('-stop') || t.endsWith('_stop');
                    if (!labelMatch && !testidMatch) continue;
                    const r = b.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    b.click();
                    return (b.getAttribute('aria-label') ||
                            b.getAttribute('data-testid') || '').slice(0, 60);
                }
                return null;
            }
        """)
        if clicked:
            if verbose: print(f"[bot] clicked Stop response ({clicked!r})")
            await page.wait_for_timeout(400)
            return True
        return False
    except Exception as e:
        if verbose: print(f"[bot] stop-response click err: {e}")
        return False


async def _count_new_large_images(page, baseline_srcs) -> int:
    """Count <img> elements whose src is NOT in `baseline_srcs` AND that
    render at >= 150x150 px. Pins success on src identity rather than a
    raw total count — survives Gemini's DOM quirks (image-tag reuse,
    lazy rendering, scrolled-off images with zero bounding box) that
    cause `_count_images` to undercount."""
    try:
        return await page.evaluate("""
            (baseline) => {
                const seen = new Set(baseline);
                let n = 0;
                for (const i of document.querySelectorAll('img')) {
                    const src = i.src || i.currentSrc || '';
                    if (!src || src.startsWith('chrome-')) continue;
                    if (seen.has(src)) continue;
                    const r = i.getBoundingClientRect();
                    if (r.width < 150 || r.height < 150) continue;
                    n++;
                }
                return n;
            }
        """, list(baseline_srcs))
    except Exception:
        return 0


async def _wait_gemini_idle(page, max_wait_s: float = 420.0,
                            verbose: bool = False) -> bool:
    """Block until Gemini is NOT currently generating — i.e. there's no
    Stop / blue-square button and no streaming indicator.

    Note: we do NOT require a Send button to be ENABLED. On a fresh chat
    with an empty input, Gemini's send button is DISABLED by design until
    you type text (the button then flips from a mic icon to an arrow).
    Idle = simply the absence of an in-progress generation.
    """
    deadline = time.time() + max_wait_s
    last_log = 0
    # When Gemini's Stop button stays visible for 15+s, re-click it. After
    # a mid-stream-Stop accept in Phase 1, the button can remain stuck
    # (Gemini auto-resumes thinking, or React ignored the synth click).
    # One Stop click isn't always enough — keep clicking until it sticks.
    last_stop_click = 0.0
    stuck_since: Optional[float] = None
    abandons = 0   # how many times we've bailed to a fresh chat this call
    while time.time() < deadline:
        try:
            # Returns {busy: bool, why: str} — the `why` tells us which
            # selector matched so we can diagnose false positives.
            status = await page.evaluate("""
                () => {
                    // Gemini's REAL stop button's aria-label is exactly
                    // "Stop" or "Stop response" / "Stop generating". Use
                    // exact-or-starts-with matching so we DON'T match the
                    // three-dots "More options for <prompt-that-contains-
                    // -the-word-stop>" buttons on previous chat bubbles.
                    const stopBtn = Array.from(document.querySelectorAll(
                        'button[aria-label], button[data-testid]'
                    )).find(b => {
                        const a = (b.getAttribute('aria-label') || '').trim();
                        const t = (b.getAttribute('data-testid') || '').trim();
                        const al = a.toLowerCase();
                        const tl = t.toLowerCase();
                        // Exact "stop" or starts with "stop " + visible.
                        const labelMatch = al === 'stop' ||
                                           al.startsWith('stop ') ||
                                           al === 'stop response' ||
                                           al === 'stop generating';
                        const testidMatch = tl === 'stop-button' ||
                                            tl === 'stop_button' ||
                                            tl.endsWith('-stop') ||
                                            tl.endsWith('_stop');
                        if (!labelMatch && !testidMatch) return false;
                        const r = b.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    });
                    if (stopBtn) {
                        return {busy: true, why: 'stop-btn:' +
                            (stopBtn.getAttribute('aria-label') || '') +
                            '|testid:' + (stopBtn.getAttribute('data-testid') || '')};
                    }
                    const stream = document.querySelector('[data-is-streaming="true"]');
                    if (stream) {
                        return {busy: true, why: 'streaming-attr:' + (stream.tagName||'')};
                    }
                    return {busy: false, why: ''};
                }
            """)
            busy = bool(status and status.get("busy"))
            if not busy:
                # Settle briefly for post-streaming animations.
                await page.wait_for_timeout(800)
                return True
            why = (status or {}).get("why", "") if status else ""
            if verbose and (time.time() - last_log) > 20:
                print(f"[idle] still busy ({int(deadline - time.time())}s left) — {why[:120]}")
                last_log = time.time()
            # If the busy reason is the Stop button (not a streaming-attr
            # flag), repeatedly click Stop until it goes away. First click
            # after 5 s of stuck-stop, then every 15 s.
            if why.startswith("stop-btn"):
                if stuck_since is None:
                    stuck_since = time.time()
                stuck_for = time.time() - stuck_since
                since_click = time.time() - last_stop_click
                # WEDGED-CHAT ESCAPE: if the Stop button stays stuck past this
                # threshold despite re-clicks, the chat is wedged (Gemini
                # crashed mid-stream / React ignores the click). Re-clicking
                # for the full 7-min deadline just hangs the pipeline — every
                # send then fails with "input never became ready". Abandon the
                # chat and open a FRESH one, which is idle by definition. Try
                # this at most twice before falling through to the timeout.
                if stuck_for >= _WEDGED_CHAT_SEC and abandons < 2:
                    abandons += 1
                    if verbose:
                        print(f"[idle] Stop button wedged {int(stuck_for)}s — "
                              f"abandoning chat, opening a fresh one "
                              f"(attempt {abandons})")
                    try:
                        if await _start_new_chat(page, verbose=verbose):
                            await page.wait_for_timeout(1200)
                            stuck_since = None
                            return True   # fresh chat is idle + ready
                    except Exception as _e:
                        if verbose:
                            print(f"[idle] new-chat escape failed: {_e}")
                    stuck_since = time.time()   # reset window, try once more
                elif stuck_for >= 5.0 and since_click >= 15.0:
                    if verbose:
                        print(f"[idle] Stop button stuck for {int(stuck_for)}s — re-clicking")
                    await _click_stop_response(page, verbose=False)
                    last_stop_click = time.time()
            else:
                stuck_since = None
        except Exception: pass
        await asyncio.sleep(2.0)
    if verbose: print("[idle] still busy at timeout")
    return False


async def _send_same_chat_strict(page, prompt: str,
                                 verbose: bool = True,
                                 max_wait_s: float = 90.0) -> bool:
    """Send a prompt in the CURRENT chat conversation. Does NOT reload
    the tab on failure (which would wipe chat history). Just scrolls to
    the bottom, waits for the input to become enabled, fills, submits.
    Returns True only if the prompt was actually submitted."""
    prompt = _strip_pixel_dims(prompt, verbose)
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        try:
            # Make sure the input is in view (Gemini's chat scrolls past it
            # as history grows).
            await page.evaluate(
                "window.scrollTo(0, document.body.scrollHeight)"
            )
            await page.wait_for_timeout(400)
            # Dismiss any rate-this-response / onboarding modals.
            await _dismiss_modals(page, verbose=False)
            inp = await _find_input(page)
            if not inp:
                await asyncio.sleep(1.5)
                continue
            is_disabled = await page.evaluate("""
                () => {
                    const el = document.querySelector(
                        'rich-textarea [contenteditable="true"], '+
                        'div[contenteditable="true"][role="textbox"], textarea'
                    );
                    if (!el) return true;
                    if (el.getAttribute('aria-disabled') === 'true') return true;
                    if (el.disabled) return true;
                    const r = el.getBoundingClientRect();
                    if (r.width < 50 || r.height < 10) return true;  // off-screen / collapsed
                    return false;
                }
            """)
            if is_disabled:
                await asyncio.sleep(1.5)
                continue
            # Input is enabled — but the send button may still be a MIC
            # icon (empty state) or a SQUARE (streaming). We'll type the
            # text first (mic → arrow transition), THEN wait for the arrow
            # and click it explicitly.
            try:
                await inp.scroll_into_view_if_needed(timeout=3000)
                await inp.click(timeout=4000)
                await page.keyboard.press("Meta+A")
                await page.wait_for_timeout(80)
                await page.keyboard.press("Delete")
                await page.wait_for_timeout(120)
                try:
                    await inp.fill(prompt, timeout=6000)
                except Exception:
                    await page.keyboard.insert_text(prompt)
                # Text is in the input; Gemini should now render the arrow
                # send button. Poll for it (up to 10s) and then click it.
                arrow_deadline = time.time() + 10
                arrow_clicked = False
                while time.time() < arrow_deadline:
                    clicked = await page.evaluate("""
                        () => {
                            // Refuse if the model is still generating.
                            if (""" + _JS_STOP_BTN_PRESENT + """) return false;
                            const send = document.querySelector(
                                'button[aria-label="Send" i], '+
                                'button[aria-label*="Submit" i], '+
                                'button[aria-label*="Send message" i], '+
                                'button[mattooltip*="Send" i], '+
                                'button[data-testid*="send" i]'
                            );
                            if (!send) return false;
                            if (send.disabled) return false;
                            if (send.getAttribute('aria-disabled') === 'true') return false;
                            send.click();
                            return true;
                        }
                    """)
                    if clicked:
                        arrow_clicked = True
                        break
                    await asyncio.sleep(0.4)
                if not arrow_clicked:
                    # Arrow never appeared — fallback to Enter, which also
                    # submits in Gemini's input (but only when the button is
                    # in its send-state, not mic-state).
                    await page.keyboard.press("Enter")
                    if verbose:
                        print(f"[send] arrow didn't appear — fell back to Enter")
                if verbose: print(f"[send] prompt sent ({len(prompt)} chars)")
                return True
            except Exception as e:
                if verbose: print(f"[send]   attempt failed: {type(e).__name__}: {str(e)[:160]}")
                await asyncio.sleep(2.0)
                continue
        except Exception:
            await asyncio.sleep(1.5)
    if verbose: print("[send] input never became ready — giving up on this slide")
    return False


async def _wait_input_ready(page, max_wait_s: float = 45.0) -> bool:
    """Poll for the Gemini input box to be enabled + empty + accepting text.
    Used between sends in the 'burst send' flow so we don't try to paste
    while Gemini is still rendering the previous response."""
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        try:
            inp = await _find_input(page)
            if inp:
                # Check it's focusable and has no text.
                try:
                    content = await inp.evaluate("el => el.innerText || el.value || ''")
                except Exception:
                    content = ""
                is_disabled = await page.evaluate("""
                    () => {
                        const inp = document.querySelector(
                            'rich-textarea [contenteditable="true"], '+
                            'div[contenteditable="true"][role="textbox"], textarea'
                        );
                        if (!inp) return true;
                        if (inp.getAttribute('aria-disabled') === 'true') return true;
                        if (inp.disabled) return true;
                        return false;
                    }
                """)
                if not is_disabled:
                    return True
        except Exception: pass
        await asyncio.sleep(1.0)
    return False


# Empirically Gemini soft-degrades after ~4 consecutive image gens in a
# single chat: the 4th prompt's image often doesn't render uniquely (text
# only, image reuse, or the count check sees a UI element grow), and
# Phase 2 then has fewer real <img>s than slides → wrong-frame mapping.
# 3 per chat is the safe ceiling observed in production runs.
_BATCH_SLIDES_PER_CHAT = 3


async def _do_post_sequential_mode(
    post_group: list, wait_timeout: float, verbose: bool, on_done=None,
) -> list:
    """Drive a single post via one or more Gemini chats, each handling up
    to `_BATCH_SLIDES_PER_CHAT` slides. Delegates each chat-batch to
    `_do_post_sequential_mode_singlechat`. Caller-visible behavior
    (return shape, on_done signature with full-post slide_idx) is
    unchanged when post fits in one batch.
    """
    n = len(post_group)
    if not n:
        return []
    if n <= _BATCH_SLIDES_PER_CHAT:
        return await _do_post_sequential_mode_singlechat(
            post_group, wait_timeout, verbose, on_done
        )
    results: list = [None] * n
    nbatches = (n + _BATCH_SLIDES_PER_CHAT - 1) // _BATCH_SLIDES_PER_CHAT
    for bi in range(nbatches):
        bs = bi * _BATCH_SLIDES_PER_CHAT
        batch = post_group[bs:bs + _BATCH_SLIDES_PER_CHAT]
        if verbose:
            print(f"[seq] chat-batch {bi+1}/{nbatches}: slides "
                  f"{bs+1}-{bs+len(batch)} of {n} (fresh chat)")

        def _wrapped(post_idx, slide_idx, path, _bs=bs, _od=on_done):
            if _od:
                try:
                    _od(post_idx, slide_idx + _bs, path)
                except Exception:
                    pass
        batch_results = await _do_post_sequential_mode_singlechat(
            batch, wait_timeout, verbose, _wrapped
        )
        for i, r in enumerate(batch_results):
            results[bs + i] = r
    return results


async def _do_post_sequential_mode_singlechat(
    post_group: list, wait_timeout: float, verbose: bool, on_done=None,
) -> list:
    """Two-phase single-post flow IN ONE CHAT. Wrapped by
    `_do_post_sequential_mode` which chunks large posts so we don't hit
    Gemini's per-chat soft limit.

    Phase 1 — GENERATE ALL:
      Start a fresh Gemini chat, then for each slide in order:
        a. Wait for idle (no streaming)
        b. Send the prompt
        c. Wait for the next image count to go up (i.e., this slide's
           image has finished rendering) before firing the next prompt.
      We do NOT try to save images during generation — Gemini rewrites
      blob URLs as the chat grows and `<img src>` stops uniquely
      identifying each turn, producing duplicate saves.

    Phase 2 — DOWNLOAD ALL:
      Scroll the chat from the top and, for each model-response image
      in document order, hover to reveal the toolbar and click Download.
      Per-image download via the UI button is the only route that
      returns the CORRECT bytes for each turn.

    `post_group` = list of (prompt, save_to). Returns saved paths (or None).
    """
    page = await _ensure_browser(verbose=verbose)
    n = len(post_group)
    if not n: return []

    try:
        # Force a fresh Gemini conversation so this post's 10 slides own
        # the chat history (not a stale one from a prior run).
        await _start_new_chat(page, verbose=verbose)
        await page.wait_for_timeout(1500)
        await _dismiss_modals(page, verbose=False)
        # Model / thinking level for this chat batch.
        #
        # Default is DON'T TOUCH THE PICKER — inherit whatever the account is
        # on. Forcing 3.1 Pro + Extended (the old unconditional behaviour) is
        # why app renders took minutes while generating the same prompt by
        # hand took seconds: a reasoning model treats an image prompt as
        # something to reason about and answers with prose, which then burns
        # the MAX_REGEN nudge/regenerate loop below (up to 4 x 200 s per
        # slide) before producing anything. Opt back in via
        # `image.gemini_model` / `image.thinking_level` in ~/.lotus_config.json.
        try:
            import lotus_config
            _icfg = lotus_config.load()["image"]
            want_model = (_icfg.get("gemini_model") or "").strip()
            want_level = (_icfg.get("thinking_level") or "").strip()
        except Exception:
            want_model, want_level = "", ""
        if want_model:
            if verbose:
                print(f"[seq] forcing Gemini mode: {want_model}"
                      + (f" / {want_level}" if want_level else ""))
            await _enable_thinking_mode(page, verbose=verbose,
                                        thinking_level=want_level,
                                        model=want_model)
        elif verbose:
            # Read-only — tells us in the log which model actually served
            # the batch, so a slow run is diagnosable after the fact.
            print(f"[seq] Gemini mode left as-is (currently: "
                  f"{await _current_mode_label(page) or 'unknown'})")
        # Select the Create-image tool so Gemini defaults to image gen.
        await _select_create_image_tool(page, verbose=verbose)
    except Exception as e:
        if verbose: print(f"[seq] new-chat failed: {e}")
        return [None] * n

    results: list = [None] * n

    # ── Phase 1: send all N prompts in one conversation ─────────────
    baseline_count = await _count_images(page)
    expected = baseline_count  # grows by ~1 per successful slide
    sent_indices: list = []
    for i, (prompt, _save_to) in enumerate(post_group):
        if verbose: print(f"[seq] phase1 slide {i+1}/{n} — waiting for idle…")
        await _wait_gemini_idle(page, max_wait_s=wait_timeout, verbose=verbose)

        if verbose: print(f"[seq] phase1 slide {i+1}/{n} — sending ({len(prompt)} chars)")
        # Snapshot every image src already in the DOM. After send we look
        # for a NEW large src — robust against `_count_images` undercounting
        # when Gemini reuses tags or images go off-screen.
        baseline_srcs = await _snapshot_image_srcs(page)
        if not await _send_same_chat_strict(page, prompt, verbose=verbose):
            if verbose: print(f"[seq] phase1 slide {i+1} — SEND FAILED, moving on")
            if on_done:
                try: on_done(0, i, None)
                except Exception: pass
            continue

        # Wait until the image count grows past `expected` (+1 for this
        # slide) AND streaming has stopped — so we don't fire slide N+1
        # while slide N is still rendering.
        #
        # If the response stops streaming WITHOUT an image appearing,
        # Gemini gave us a text-only answer (happens a lot in Thinking
        # mode). Click Regenerate and try again — up to MAX_REGEN times.
        expected += 1
        if verbose: print(f"[seq] phase1 slide {i+1}/{n} — waiting for image count ≥ {expected}…")
        grew = False
        MAX_REGEN = 3
        regens = 0
        per_attempt_timeout = max(200.0, wait_timeout / (MAX_REGEN + 1))
        while regens <= MAX_REGEN and not grew:
            attempt_deadline = time.time() + per_attempt_timeout
            stalled_at_idle = False
            while time.time() < attempt_deadline:
                new_imgs = await _count_new_large_images(page, baseline_srcs)
                streaming = await page.evaluate("""
                    () => !!(document.querySelector('[data-is-streaming="true"]') ||
                             """ + _JS_STOP_BTN_PRESENT + """)
                """)
                # Success requires a TRULY NEW large image (src not in
                # baseline). Old code OR'd this with `_count_images >=
                # expected`, but the raw count can grow without a real
                # generation (UI chrome, reused tags), producing Phase 1
                # false positives that misalign Phase 2's slide→image map.
                if new_imgs >= 1 and not streaming:
                    grew = True
                    break
                # Image already in DOM but Gemini is still streaming —
                # likely Thinking-mode post-image commentary. Don't wait
                # for natural idle (can take minutes); interrupt with
                # Stop and accept success so we proceed to the next slide.
                if new_imgs >= 1 and streaming:
                    if verbose:
                        print(f"[seq] phase1 slide {i+1} — image present "
                              f"mid-stream, interrupting to proceed")
                    await _click_stop_response(page, verbose=verbose)
                    grew = True
                    break
                if not streaming and new_imgs < 1:
                    # Gemini finished responding but no image — text-only.
                    stalled_at_idle = True
                    break
                await asyncio.sleep(3.0)
            if grew: break
            if stalled_at_idle and regens < MAX_REGEN:
                regens += 1
                # Text-only recovery alternates two strategies. Clicking
                # Regenerate alone re-runs the IDENTICAL prompt Gemini just
                # chose to answer in text (Thinking mode often writes a report
                # instead of generating), so it frequently comes back text
                # again. On odd attempts we instead send an explicit NUDGE that
                # directly instructs an image — far more likely to flip it out
                # of text mode. Even attempts fall back to the Regenerate button
                # (helps when the nudge itself got a text reply).
                use_nudge = (regens % 2 == 1)
                if verbose:
                    print(f"[seq] phase1 slide {i+1} — text-only response, "
                          f"{'nudging for image' if use_nudge else 'clicking Regenerate'} "
                          f"(attempt {regens}/{MAX_REGEN})")
                try:
                    if use_nudge:
                        await _send_same_chat_strict(
                            page,
                            "Generate the image described in my previous message "
                            "now, as a single image. Do not reply with text.",
                            verbose=verbose, max_wait_s=60.0)
                    else:
                        await _click_regenerate(page, verbose=verbose)
                except Exception: pass
                # Wait briefly for the regenerate/nudge to start streaming again.
                await asyncio.sleep(4.0)
            else:
                break
        if grew:
            sent_indices.append(i)
            if verbose: print(f"[seq] phase1 slide {i+1} — rendered (imgs now ≥ {expected})")
        else:
            # Last-chance src-diff check: maybe an image DID render but
            # `_count_images` undercounted (the common failure mode this
            # patch addresses). If a new large image is in the DOM, treat
            # the slide as a success.
            final_new = await _count_new_large_images(page, baseline_srcs)
            if final_new >= 1:
                sent_indices.append(i)
                if verbose: print(f"[seq] phase1 slide {i+1} — rendered "
                                  f"(src-diff recovered after count check missed)")
            else:
                # Image never appeared — roll the expected counter back so
                # the next slide's count check isn't offset.
                expected -= 1
                if verbose: print(f"[seq] phase1 slide {i+1} — IMAGE TIMEOUT after "
                                  f"{regens} regenerate(s), skipping download")
                if on_done:
                    try: on_done(0, i, None)
                    except Exception: pass
            # Either way: if Gemini is still streaming, click Stop so the
            # next slide doesn't burn the full _wait_gemini_idle timeout.
            await _click_stop_response(page, verbose=verbose)

    if not sent_indices:
        return results

    # ── Phase 2: download each image in order via hover + Download ──
    if verbose: print(f"[seq] phase2 — downloading {len(sent_indices)} image(s) "
                      "via hover+Download button")
    # Scroll to the top of the chat so the first generated image is in
    # view. The page locator queries work regardless, but hovering needs
    # the target to be visible in the viewport.
    try:
        await page.evaluate("window.scrollTo(0, 0)")
        await page.wait_for_timeout(400)
    except Exception: pass

    # Anchor each slide on its own prompt text (which is stable in the
    # user-bubble) and walk forward to that turn's image. Doc-order index
    # fallback is used only if the prompt-text match misses.
    all_indices = await page.evaluate("""
        () => {
            const out = [];
            document.querySelectorAll('img').forEach((i, idx) => {
                const r = i.getBoundingClientRect();
                const s = i.src || i.currentSrc || '';
                if (!s || s.startsWith('chrome-')) return;
                const w = Math.max(r.width, i.naturalWidth || 0);
                const h = Math.max(r.height, i.naturalHeight || 0);
                if (w >= 150 && h >= 150) out.push(idx);
            });
            return out;
        }
    """)
    fallback_indices = all_indices[-len(sent_indices):] if all_indices else []
    if verbose: print(f"[seq] phase2 — {len(all_indices)} generated image(s) in chat, "
                      f"{len(sent_indices)} to download")

    used_idx_set = set()
    for k, slide_idx in enumerate(sent_indices):
        prompt, save_to = post_group[slide_idx]
        # Primary: find the img that belongs to THIS prompt's user bubble.
        img_idx = await _find_image_index_for_prompt(page, prompt, verbose=verbose)
        if img_idx < 0 or img_idx in used_idx_set:
            # Fallback: doc-order position among the trailing generated imgs.
            if k < len(fallback_indices):
                img_idx = fallback_indices[k]
        if img_idx < 0 or img_idx in used_idx_set:
            if verbose: print(f"[seq] phase2 slide {slide_idx+1} — no matching DOM image")
            if on_done:
                try: on_done(0, slide_idx, None)
                except Exception: pass
            continue
        used_idx_set.add(img_idx)
        img_loc = page.locator("img").nth(img_idx)
        path = await _download_image(page, img_loc, save_to, verbose=verbose)
        results[slide_idx] = path
        if verbose:
            print(f"[seq] phase2 slide {slide_idx+1} img#{img_idx} — "
                  f"{'saved → ' + str(path) if path else 'DOWNLOAD FAILED'}")
        if on_done:
            try: on_done(0, slide_idx, path)
            except Exception: pass

    return results


def create_post_burst(post_group: list,
                      wait_timeout: Optional[float] = None,
                      verbose: bool = True, on_done=None) -> list:
    """Public sync entry — one post, sequential same-chat flow.
    Each slide: wait for idle → send → wait for image → save → next.
    `post_group` = list of (prompt, save_to). Returns list of saved paths."""
    if not post_group: return []
    if wait_timeout is None:
        longest = max(len(p) for p, _ in post_group)
        wait_timeout = 300.0 if longest < 1500 else 360.0 if longest < 2500 else 420.0
    with _worker_lock:
        return _submit(
            _do_post_sequential_mode(post_group, wait_timeout, verbose, on_done),
            timeout=wait_timeout * len(post_group) + 300.0,
        )


async def _do_create_post_batches(
    post_groups: list, concurrency: int, wait_timeout: float,
    verbose: bool, on_done=None,
) -> list:
    """Drain `concurrency` posts in parallel — each post's 10 prompts are
    sent SEQUENTIALLY in ONE tab (one Gemini conversation), so chat
    history stays aligned per post.

    `post_groups` is a list of posts, each post is a list of
    (prompt, save_to) tuples (up to 10 per post).

    `on_done(post_idx, slide_idx, path_or_None)` fires as each slide lands.
    Returns a flat [(post_idx, slide_idx, path_or_None)] list.
    """
    pages = await _ensure_page_pool(concurrency, verbose=verbose)
    results: list = []
    sem = asyncio.Semaphore(concurrency)

    async def _do_one_post(post_idx: int, page, post_tasks: list):
        async with sem:
            tag = str(post_idx + 1)
            # Stagger start: first tab at 0s, second at +6s, third +12s…
            if post_idx > 0:
                await asyncio.sleep(6.0 * post_idx)
            if verbose:
                print(f"[tab{tag}] starting post — {len(post_tasks)} slide(s)")
            # Open a fresh chat so this post owns the conversation history.
            try:
                await page.goto(GEMINI_URL, wait_until="domcontentloaded", timeout=30_000)
                await page.wait_for_timeout(1500)
                await _dismiss_modals(page, verbose=False)
            except Exception as e:
                if verbose: print(f"[tab{tag}] initial goto failed: {e}")
                # Fail the whole post cleanly.
                for si, _ in enumerate(post_tasks):
                    if on_done: on_done(post_idx, si, None)
                return

            prev_count = await _count_images(page)
            for slide_idx, (prompt, save_to) in enumerate(post_tasks):
                # Small pause between slides so Google doesn't see a pure burst.
                if slide_idx > 0:
                    await asyncio.sleep(2.5)
                if verbose:
                    print(f"[tab{tag}] slide {slide_idx+1}/{len(post_tasks)} "
                          f"({len(prompt)} chars)")
                img = await _send_in_same_chat(
                    page, prompt, prev_count, wait_timeout, verbose, label=tag)
                if img is None:
                    if on_done: on_done(post_idx, slide_idx, None)
                    results.append((post_idx, slide_idx, None))
                    # Re-count to try to sync anyway
                    prev_count = await _count_images(page)
                    continue
                path = await _download_image(page, img, save_to, verbose=verbose)
                if on_done: on_done(post_idx, slide_idx, path)
                results.append((post_idx, slide_idx, path))
                prev_count = await _count_images(page)

            if verbose:
                print(f"[tab{tag}] post complete")

    coros = [_do_one_post(i, pages[i], g) for i, g in enumerate(post_groups)]
    await asyncio.gather(*coros, return_exceptions=True)
    return results


async def _do_create_images_batch(
    tasks: list, concurrency: int, wait_timeout: float,
    verbose: bool, on_done=None,
) -> list:
    """Run up to `concurrency` image renders in parallel across `concurrency`
    tabs of the persistent Chromium. Returns a list of (prompt_idx, save_path_or_None)
    tuples in the same order as tasks."""
    pages = await _ensure_page_pool(concurrency, verbose=verbose)
    results = [None] * len(tasks)

    # Semaphore so only `concurrency` renders are in flight at once even
    # if `tasks` has more entries than tabs (e.g. batch 20 across 10 tabs).
    sem = asyncio.Semaphore(concurrency)

    async def _one(idx: int, page_slot: int, prompt: str, save_to: str):
        # Stagger-start: each subsequent tab waits N seconds before firing
        # its request. Spreads the burst so Google's anti-automation doesn't
        # see N identical calls at the same millisecond (which triggers the
        # robot-check CAPTCHA on consumer Pro accounts).
        stagger_s = 4.0 + (idx * 3.0)
        if idx > 0:
            await asyncio.sleep(min(stagger_s - 4.0, 30.0))
        async with sem:
            page = pages[page_slot % len(pages)]
            out = await _render_on_page(
                page, prompt, save_to, wait_timeout, verbose,
                label=str(page_slot + 1),
            )
            results[idx] = out
            if on_done:
                try: on_done(idx, out)
                except Exception: pass

    coros = [_one(i, i, p, s) for i, (p, s) in enumerate(tasks)]
    await asyncio.gather(*coros, return_exceptions=True)
    return results


async def _do_create_image(prompt: str, save_to: str,
                           wait_timeout: float, verbose: bool) -> Optional[str]:
    try:
        page = await _ensure_browser(verbose=verbose)
    except Exception as e:
        if verbose: print(f"[bot] browser launch failed: {e}")
        return None

    # Up to 2 attempts per prompt: if the first render times out, reload
    # the tab and re-send. Most Gemini timeouts are transient; a second
    # try usually succeeds and saves the frame.
    for attempt in (1, 2):
        if not await _goto_chat(page, verbose=verbose):
            return None
        # NOTE: _goto_chat already navigated to GEMINI_URL and waited for the
        # composer. A second page.goto() here reloaded the whole app on EVERY
        # frame — pure latency, and it reset the composer's tool state so the
        # Create-image selection below had to be redone against a fresh DOM.
        # Removed 2026-08-19; just let the page settle instead.
        await page.wait_for_timeout(800)
        # Enable Gemini's "Create image" tool BEFORE sending. Gemini moved
        # image generation into the "Upload and tools" menu (2026-08) — without
        # selecting it, Gemini replies with a TEXT description and
        # _wait_for_image_element times out → the frame fails. The burst path
        # (create_post_burst) already does this; the single-frame path
        # (_do_create_image, used by create_image_and_download and the pipeline
        # reroute) was missing it. Must be re-selected after each navigation
        # since goto resets the composer's tool state.
        # Explicitly select model + thinking level. Without this the picker
        # is left on whatever Gemini defaulted the account to (Pro), which is
        # NOT a choice Playwright ever made. The batch path has honoured
        # `image.gemini_model` / `image.thinking_level` for a while; this
        # path — the one `image.pipeline: "playwright"` actually uses — never
        # touched the picker at all. Absent config keys leave it alone.
        try:
            import lotus_config
            _icfg = lotus_config.load().get("image", {})
            _want_model = (_icfg.get("gemini_model") or "").strip()
            _want_level = (_icfg.get("thinking_level") or "").strip()
        except Exception:
            _want_model = _want_level = ""
        if _want_model or _want_level:
            if verbose:
                print(f"[bot] selecting Gemini mode: "
                      f"{_want_model or '(model unchanged)'}"
                      + (f" / {_want_level} thinking" if _want_level else ""))
            try:
                ok = await _enable_thinking_mode(page, verbose=verbose,
                                                 thinking_level=_want_level,
                                                 model=_want_model or "3.1 Pro")
                if verbose and not ok:
                    print("[bot] WARNING: mode picker did not confirm the "
                          "selection — Gemini may still be on its default")
            except Exception as e:
                if verbose:
                    print(f"[bot] mode selection failed: {e}")
        await _select_create_image_tool(page, verbose=verbose)
        # On the retry, append an explicit image instruction. A first-attempt
        # timeout is most often a text-only reply (Thinking mode writes a
        # report instead of generating), so re-running the identical prompt
        # tends to fail the same way. Spelling out "single generated image,
        # not text" nudges Gemini out of text mode.
        send_prompt = prompt if attempt == 1 else (
            prompt + "\n\nReturn the result as a single generated image, "
            "not a text description.")
        if not await _send_prompt(page, send_prompt, verbose=verbose):
            if attempt == 2: return None
            continue
        img = await _wait_for_image_element(
            page, timeout_s=wait_timeout, verbose=verbose)
        if img:
            return await _download_image(page, img, save_to, verbose=verbose)
        if verbose:
            print(f"[bot] attempt {attempt}/2 timed out — "
                  f"{'retrying with fresh tab' if attempt == 1 else 'giving up on this frame'}")
    return None


# ── Public sync API (called from the pipeline worker) ──────────────

def create_image_and_download(prompt: str, save_to: str,
                              wait_timeout: Optional[float] = None,
                              verbose: bool = True) -> Optional[str]:
    if not prompt or not prompt.strip(): return None
    if wait_timeout is None:
        # Bumped from 180s floor → 300s floor. Gemini occasionally takes
        # 3-4 min per frame during busy periods; 180s was too tight and
        # caused false timeouts on otherwise-fine renders.
        L = len(prompt)
        wait_timeout = 300.0 if L < 1500 else 360.0 if L < 2500 else 420.0
    # Serialise calls — one Chromium, one generation at a time.
    # Outer timeout accommodates the 2-attempt retry inside `_do_create_image`
    # plus modest Chromium overhead per attempt.
    with _worker_lock:
        return _submit(
            _do_create_image(prompt, save_to, wait_timeout, verbose),
            timeout=wait_timeout * 2 + 120.0,
        )


def create_post_batches(post_groups: list, concurrency: int = 5,
                        wait_timeout: Optional[float] = None,
                        verbose: bool = True, on_done=None) -> list:
    """Run multiple POSTS in parallel — each post's slides are sent
    sequentially in ONE Gemini chat (one conversation per post, so
    history stays aligned).

    `post_groups[i]` = list of `(prompt, save_to)` for post `i` (up to 10).
    `on_done(post_idx, slide_idx, path)` fires as each slide lands.
    Returns list of `(post_idx, slide_idx, path_or_None)`.
    """
    if not post_groups: return []
    if wait_timeout is None:
        longest = max(
            (len(p) for group in post_groups for p, _ in group),
            default=2000,
        )
        wait_timeout = 300.0 if longest < 1500 else 360.0 if longest < 2500 else 420.0
    with _worker_lock:
        # Outer cap: slowest post = ~10 slides × wait_timeout + overhead.
        max_slides = max(len(g) for g in post_groups)
        outer = wait_timeout * max_slides + 300.0
        return _submit(
            _do_create_post_batches(
                post_groups, concurrency, wait_timeout, verbose, on_done),
            timeout=outer,
        )


async def _do_recover_from_history(save_dir: str, max_recover: int,
                                   verbose: bool) -> list:
    """Iterate Gemini's conversation-history sidebar, open each past chat,
    extract any generated images, and save them.

    Returns list of (conversation_title, saved_path) tuples."""
    page = await _ensure_browser(verbose=verbose)
    if not await _goto_chat(page, verbose=verbose):
        return []
    save_root = Path(save_dir)
    save_root.mkdir(parents=True, exist_ok=True)

    # Open the chat-history sidebar if collapsed. Gemini's menu button
    # varies by version — try several common aria-labels.
    for aria in ("Main menu", "Open side panel", "Menu", "Expand menu"):
        try:
            btn = page.locator(f'button[aria-label*="{aria}" i]').first
            if await btn.count() > 0 and await btn.is_visible():
                await btn.click(timeout=3000)
                await page.wait_for_timeout(400)
                break
        except Exception: pass

    # Sidebar list items typically use role=button inside a <nav>.
    history_items = page.locator(
        'nav a[href*="/app/"], nav button[role="button"]:has-text(""), '
        '[data-test-id*="conversation"], [aria-label*="conversation" i]'
    )
    try:
        count = await history_items.count()
    except Exception:
        count = 0
    if verbose:
        print(f"[recover] sidebar has ~{count} history entries")

    saved: list = []
    max_i = min(count, max(5, max_recover))
    for i in range(max_i):
        if len(saved) >= max_recover: break
        try:
            item = history_items.nth(i)
            title = (await item.text_content() or f"chat_{i+1}").strip()[:60]
            await item.click(timeout=5000)
            await page.wait_for_timeout(2500)
            # Look for the largest visible image on this chat page.
            img = await _wait_for_image_element(page, timeout_s=20.0, verbose=False)
            if not img:
                if verbose: print(f"[recover] {i+1}. {title!r} — no image")
                continue
            safe = re.sub(r"[^A-Za-z0-9_-]+", "_", title)[:40] or f"chat_{i+1}"
            dst = str(save_root / f"recovered_{i+1:02d}_{safe}.png")
            path = await _download_image(page, img, dst, verbose=False)
            if path:
                saved.append((title, path))
                if verbose: print(f"[recover] {i+1}. {title!r} → {path}")
            else:
                if verbose: print(f"[recover] {i+1}. {title!r} — download failed")
        except Exception as e:
            if verbose: print(f"[recover] {i+1}. error: {e}")
            continue
    return saved


async def _do_recover_posts_from_history(
    post_groups: list, save_root: str, verbose: bool,
) -> list:
    """For each post's list of (prompt, save_to), open the matching
    Gemini past conversation and download the 10 images by prompt-match
    + scoped Download button click.

    `post_groups` = list of posts; each post is list of (prompt, save_to).
    We assume the N most recent history chats correspond to the N posts
    in reverse order (latest chat = last post generated). Caller passes
    posts in the SAME order they were originally generated.

    Returns list of saved paths (or None) in the same flat order as the
    concatenation of all posts' slides.
    """
    page = await _ensure_browser(verbose=verbose)
    if not await _goto_chat(page, verbose=verbose):
        return []
    Path(save_root).mkdir(parents=True, exist_ok=True)

    # Snapshot the landing state before we try anything — if Gemini
    # is showing a block/captcha/empty page, at least we have evidence.
    try:
        shot = Path(save_root) / "_recover_landing.png"
        await page.screenshot(path=str(shot), full_page=False)
        if verbose: print(f"[recover] landing screenshot → {shot}")
    except Exception: pass

    # Ensure sidebar is open. Gemini's button labels drift across
    # releases — try every plausible label + a few class heuristics.
    for aria in ("Main menu", "Open side panel", "Menu", "Expand menu",
                 "Show side panel", "Open history", "Show history",
                 "Expand side panel", "Open conversations"):
        try:
            btn = page.locator(f'button[aria-label*="{aria}" i]').first
            if await btn.count() > 0 and await btn.is_visible():
                await btn.click(timeout=3000)
                await page.wait_for_timeout(600)
                if verbose: print(f"[recover] clicked sidebar opener: {aria!r}")
                break
        except Exception: pass
    await page.wait_for_timeout(800)

    # Permissive history-item detection: anything in a sidebar/nav
    # that looks like a conversation row.
    hist_count = 0
    history_items = None
    for selector in (
        'nav a[href*="/app/"]',
        '[data-test-id*="conversation"]',
        '[aria-label*="conversation" i]',
        'side-nav a[href*="/app/"]',
        'div[role="list"] a[href*="/app/"]',
        'a[jslog][href*="/app/"]',
        'button[mat-list-item]',
        '.conversation-title',
        'div[jsname] > a[href*="/app/"]',
    ):
        try:
            loc = page.locator(selector)
            c = await loc.count()
            if c >= len(post_groups):
                history_items = loc
                hist_count = c
                if verbose:
                    print(f"[recover] sidebar matched {c} items with selector "
                          f"{selector!r}")
                break
        except Exception: pass

    if history_items is None:
        if verbose:
            print("[recover] sidebar history selector didn't match — dumping "
                  "visible <a href='/app/…'> hrefs for inspection")
            try:
                hrefs = await page.evaluate("""
                    () => Array.from(document.querySelectorAll('a[href*="/app/"]'))
                        .slice(0, 40).map(a => a.getAttribute('href'))
                """)
                for h in hrefs: print(f"   • {h}")
            except Exception: pass
        return [None] * sum(len(g) for g in post_groups)
    if verbose:
        print(f"[recover] sidebar has {hist_count} history entries; "
              f"need {len(post_groups)} matching the post pattern")

    # Filter sidebar entries by title: anything beginning with
    # "Ultra-photorealistic" is a candidate (Gemini auto-titles chats
    # with the first ~60 chars of the first user message — which in our
    # NB2 pipeline always starts with "Ultra-photorealistic…").
    all_titles = []
    for i in range(hist_count):
        try:
            t = (await history_items.nth(i).text_content() or "").strip()
        except Exception:
            t = ""
        all_titles.append(t)
    if verbose:
        print("[recover] sidebar titles:")
        for i, t in enumerate(all_titles):
            mark = "✓" if t.lower().lstrip().startswith("ultra-photo") else "·"
            print(f"   {mark} [{i}] {t[:80]!r}")

    matching_sidebar_idx = [
        i for i, t in enumerate(all_titles)
        if t.lower().lstrip().startswith("ultra-photo")
    ]
    if verbose:
        print(f"[recover] {len(matching_sidebar_idx)} sidebar entries "
              f"start with 'Ultra-photorealistic'")
    if not matching_sidebar_idx:
        return [None] * sum(len(g) for g in post_groups)

    # NEW SIMPLE STRATEGY — for each matching sidebar chat (title starts
    # with "Ultra-photorealistic"), open it and dump every image in doc
    # order into its own Chat_NN_<slug>/Frame{M}.png folder. User does
    # the final Post{N} assignment manually. This avoids fragile
    # sidebar-index-to-post reverse-mapping.
    results: list = []
    save_root_path = Path(save_root)
    for run_idx, sidebar_idx in enumerate(matching_sidebar_idx):
        try:
            item = history_items.nth(sidebar_idx)
            title = (await item.text_content() or f"chat_{sidebar_idx}").strip()[:80]
            if verbose:
                print(f"[recover] ── chat {sidebar_idx} "
                      f"(match {run_idx+1}/{len(matching_sidebar_idx)}) — {title!r}")
            # Retry the click in case the sidebar re-renders.
            for attempt in range(3):
                try:
                    await item.click(timeout=8000)
                    break
                except Exception:
                    await page.wait_for_timeout(1000)
                    item = history_items.nth(sidebar_idx)
            await page.wait_for_timeout(3000)
            await _dismiss_modals(page, verbose=False)
            # Force lazy images to load by scrolling full chat length.
            try:
                for _ in range(3):
                    await page.evaluate("window.scrollTo(0, 0)")
                    await page.wait_for_timeout(400)
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(800)
                await page.evaluate("window.scrollTo(0, 0)")
                await page.wait_for_timeout(800)
            except Exception: pass
        except Exception as e:
            if verbose: print(f"[recover] chat {sidebar_idx} click failed: {e}")
            continue

        # Find ALL generated images in this chat (doc order).
        try:
            all_indices = await page.evaluate("""
                () => {
                    const out = [];
                    document.querySelectorAll('img').forEach((i, idx) => {
                        const s = i.src || i.currentSrc || '';
                        if (!s || s.startsWith('chrome-')) return;
                        const w = Math.max(
                            i.getBoundingClientRect().width, i.naturalWidth || 0);
                        const h = Math.max(
                            i.getBoundingClientRect().height, i.naturalHeight || 0);
                        if (w >= 150 && h >= 150) out.push(idx);
                    });
                    return out;
                }
            """)
        except Exception:
            all_indices = []

        if verbose:
            print(f"[recover]   {len(all_indices)} img(s) found in this chat")
        if len(all_indices) < 2:
            # Not a post chat. Skip.
            if verbose: print("[recover]   not enough images — skipping")
            continue

        # Per-chat save folder.
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", title)[:40] or f"chat_{sidebar_idx}"
        chat_dir = save_root_path / f"Chat_{run_idx+1:02d}_{slug}"
        chat_dir.mkdir(parents=True, exist_ok=True)

        for local_idx, img_dom_idx in enumerate(all_indices):
            img_loc = page.locator("img").nth(img_dom_idx)
            frame_path = chat_dir / f"Frame{local_idx+1}.png"
            try:
                p = await _download_image(page, img_loc, str(frame_path),
                                          verbose=verbose)
            except Exception as e:
                p = None
                if verbose: print(f"[recover]   slide {local_idx+1} err: {e}")
            results.append(p)
            if verbose:
                print(f"[recover]   slide {local_idx+1} img#{img_dom_idx} — "
                      f"{'saved → ' + str(p) if p else 'FAILED'}")
    return results


def recover_posts_from_history(post_groups: list, save_root: str,
                               verbose: bool = True) -> list:
    """Sync entry for recover_posts_from_history. `post_groups` is a
    list of posts, each post is a list of (prompt, save_to) tuples."""
    n = sum(len(g) for g in post_groups)
    if not n: return []
    with _worker_lock:
        return _submit(
            _do_recover_posts_from_history(post_groups, save_root, verbose),
            timeout=max(600.0, 30.0 * n + 120.0),
        )


def recover_from_history(save_dir: str, max_recover: int = 60,
                         verbose: bool = True) -> list:
    """Recover previously-generated images from Gemini's chat history.
    Saves them to `save_dir` with names `recovered_NN_<title>.png`.
    Returns the list of (title, path) pairs."""
    with _worker_lock:
        return _submit(
            _do_recover_from_history(save_dir, max_recover, verbose),
            timeout=max_recover * 30.0 + 120.0,
        )


def create_images_batch(tasks: list, concurrency: int = 10,
                        wait_timeout: Optional[float] = None,
                        verbose: bool = True, on_done=None) -> list:
    """Render up to `concurrency` images in parallel.

    `tasks` is a list of (prompt: str, save_to: str). Returns a list of
    file paths or None (one per task, same order). `on_done(idx, path)`
    is called as each frame lands so the pipeline can broadcast progress
    in real time instead of waiting for the whole batch.
    """
    if not tasks: return []
    if wait_timeout is None:
        # Pick a timeout based on the longest prompt in the batch.
        longest = max(len(p) for p, _ in tasks)
        wait_timeout = 300.0 if longest < 1500 else 360.0 if longest < 2500 else 420.0
    with _worker_lock:
        return _submit(
            _do_create_images_batch(tasks, concurrency, wait_timeout, verbose, on_done),
            timeout=wait_timeout * 2 + 180.0,
        )


def is_ready(verbose: bool = False) -> bool:
    try:
        import playwright  # noqa
    except Exception:
        return False
    try:
        with _worker_lock:
            page = _submit(_ensure_browser(verbose=verbose), timeout=30.0)
            return _submit(_goto_chat(page, verbose=verbose), timeout=60.0)
    except Exception as e:
        if verbose: print(f"[bot] readiness check failed: {e}")
        return False


def status() -> dict:
    try:
        import playwright
        pw_ok = True
    except Exception:
        pw_ok = False
    return {
        "playwright_installed": pw_ok,
        "profile_dir":          str(_PROFILE_DIR),
        "profile_exists":       _PROFILE_DIR.exists(),
        "session_bytes":        sum(
            (f.stat().st_size for f in _PROFILE_DIR.rglob("*") if f.is_file()),
            0,
        ) if _PROFILE_DIR.exists() else 0,
        "worker_alive":         _worker_thread is not None and _worker_thread.is_alive(),
    }


def close():
    """Tear down the browser + worker loop. Call at process exit."""
    global _worker_loop, _worker_thread
    async def _shut():
        global _pw, _context, _page
        try:
            if _context: await _context.close()
        except Exception: pass
        try:
            if _pw: await _pw.stop()
        except Exception: pass
        _pw = _context = _page = None
    try:
        if _worker_loop and _worker_loop.is_running():
            asyncio.run_coroutine_threadsafe(_shut(), _worker_loop).result(timeout=10)
            _worker_loop.call_soon_threadsafe(_worker_loop.stop)
    except Exception: pass
    _worker_thread = None
    _worker_loop = None


if __name__ == "__main__":
    import json, sys
    print(json.dumps(status(), indent=2))
    if len(sys.argv) >= 3:
        out = create_image_and_download(sys.argv[1], sys.argv[2])
        print(f"result: {out}")
        close()

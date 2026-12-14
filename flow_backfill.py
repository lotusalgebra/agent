"""
Bulk download of an EXISTING Google Flow project's media, upscaled on the way
out, into a local LOTUS project folder.

Companion to flow_video.py / flow_bot.py. Those two GENERATE (and download the
one asset they just made). This module is the backfill direction: point it at a
Flow project you already filled up by hand, and it pulls every tile down at the
upscaled size, sorting stills and clips into `Frames/` and `Videos/`.

    backfill("https://flow.google.com/u/1/project/<uuid>")          # everything
    backfill(url, dest="Vittala 8min", only="video", limit=3)       # subset

Files are named sequentially in grid order using the house prefixes from
~/.lotus_config.json — `Frames/Frame1.jpeg`, `Frame2.jpeg`, … and
`Videos/Clip1.mp4`, … — so the folder matches the rest of the pipeline's
layout. The extension is whatever Flow served (4K stills arrive as .jpeg, not
the config's .png, and are not relabelled). Each asset's Flow caption is kept
in the `.flow_backfill.json` manifest and surfaced by the dashboard grid, so
renaming to Frame<N> loses no information.

Verified Flow UI (2026-09-12, ULTRA account, flow.google.com):

  • Flow MOVED: `labs.google/fx/tools/flow` now 302s to `flow.google.com/u/<N>/`.
    flow_video._FLOW_URL still uses the old host and survives on the redirect —
    this module targets the new host directly.

  • A project page is `/u/<N>/project/<pid>`; the grid is Angular and
    VIRTUALIZED — only ~9 tiles exist in the DOM at a time, so enumeration has
    to scroll and accumulate.

  • Media ids are exposed ASYMMETRICALLY, which shapes this whole module:
      - STILL tiles carry `img[data-media-id]="<uuid>"`. Ids are therefore
        readable without clicking, and a detail view is directly addressable
        as `/project/<pid>/edit/<media-id>` — so stills enumerate first, then
        fetch by URL. No dependence on grid position; resumable.
      - VIDEO tiles carry NO id anywhere in the grid. A clip's id exists only
        once a click has put it in the URL. Clips are therefore found by
        scanning for `img[alt="Generated video thumbnail"]` (caption on the
        enclosing `flow-grid-tile-container[aria-label]`), clicked one at a
        time, and their id harvested from `page.url` afterwards.

  • Kind comes from the All media / Images / Videos FILTER TABS, never from
    the tile tag — a video tile's thumbnail is an `<img>` too.

  • The detail view has a "Download media" split-button. Its menu differs by
    kind, and the difference MATTERS:

        images                videos
        ──────                ──────
        1K Original size      270p Animated GIF
        2K Upscaled           720p Original size
        4K Upscaled           1080p Upscaled
                              4K Upscaled · 50 credits   ⚠️

    Image 4K carries no credit label. Video 4K costs **50 credits per clip**.
    Hence `_pick_size`'s hard rule: never click a menu item whose label
    mentions credits unless the caller explicitly opted in. Defaults are
    image=4K, video=1080p — the best free pair.

  • "Upscaled" is rendered server-side at download time, so the file is
    released noticeably later than a 1K/720p "Original size" download. That is
    why the per-asset timeouts here are minutes, not seconds.

CDP download behavior — note this is the OPPOSITE of the gemini_bot rule.
CLAUDE.md says to re-grant `Browser.setDownloadBehavior` after a CDP attach
because Chrome otherwise drops the file. On Flow that grant is actively
harmful: re-pointing Chrome at the staging dir starves Playwright's
`expect_download` of its bytes and every file saves as **0 bytes, with no
error**. Flow works with `expect_download` alone (as flow_video's production
image path already does), so the grant is OFF here —
`LOTUS_FLOW_BACKFILL_STAGING=1` restores it as a fallback, with
`_recover_from_staging` to pick the file back up. A 0-byte result is always a
failure and never enters the manifest; otherwise resume skips it forever.

Long runs outlive their tab: Chrome discards the heavy Flow page under memory
pressure and every later call raises TargetClosedError. `_ensure_page`
rebuilds the page (and reattaches the browser if needed) and every asset is
retried, so one dead tab can't end a two-hour run — which is exactly what
happened on the first full pass, at asset 23 of 192.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional

_CDP_URL = os.environ.get("LOTUS_CDP_URL", "http://127.0.0.1:9222")
_STAGING_DIR = Path(os.path.expanduser("~/.lotus_auth/download_staging"))
_MANIFEST_NAME = ".flow_backfill.json"

_UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# Upscales render server-side after the click; a 4K still can take a while and
# a 1080p clip longer still. These are ceilings, not expected durations.
_IMAGE_DOWNLOAD_TIMEOUT_MS = 180_000
_VIDEO_DOWNLOAD_TIMEOUT_MS = 300_000

_DEFAULT_IMAGE_SIZE = os.environ.get("LOTUS_FLOW_BACKFILL_IMAGE_SIZE", "4K")
_DEFAULT_VIDEO_SIZE = os.environ.get("LOTUS_FLOW_BACKFILL_VIDEO_SIZE", "1080p")

# Pace of the enumeration scroll. Raise it if Flow's renderer starts dying
# again; it is the throttle that keeps the virtual scroller alive.
_SCROLL_SETTLE_MS = int(os.environ.get("LOTUS_FLOW_BACKFILL_SCROLL_MS", "1800"))


def _authuser() -> int:
    try:
        import lotus_config
        return lotus_config.google_authuser()
    except Exception:
        return 0


def project_id_from(url_or_id: str) -> str:
    """Accept a full Flow project URL, a detail-view URL, or a bare uuid."""
    s = (url_or_id or "").strip()
    m = re.search(rf"/project/({_UUID_RE})", s, re.I)
    if m:
        return m.group(1)
    m = re.fullmatch(_UUID_RE, s, re.I)
    if m:
        return s
    raise ValueError(f"couldn't find a Flow project id in {url_or_id!r}")


def _frame_prefix() -> str:
    """House still prefix — `image.frame_prefix` in ~/.lotus_config.json."""
    try:
        import lotus_config
        return lotus_config.load()["image"].get("frame_prefix", "Frame")
    except Exception:
        return "Frame"


def _clip_prefix() -> str:
    """House clip prefix — `video.clip_prefix` in ~/.lotus_config.json."""
    try:
        import lotus_config
        return lotus_config.load().get("video", {}).get("clip_prefix", "Clip")
    except Exception:
        return "Clip"


def _slug(text: str, fallback: str = "asset") -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    s = re.sub(r"[^A-Za-z0-9 _-]+", "", s).strip().replace(" ", "_")
    s = re.sub(r"_{2,}", "_", s)[:60].strip("_")
    return s or fallback


# ── CDP ─────────────────────────────────────────────────────────────────

async def _connect_cdp_with_retry(pw, verbose: bool = True):
    last_err = None
    for i, delay in enumerate((1.0, 2.0, 4.0, 8.0), start=1):
        try:
            return await pw.chromium.connect_over_cdp(_CDP_URL)
        except Exception as e:
            last_err = e
            if verbose:
                print(f"[flow-backfill] CDP attach {i}/4 failed: {e!r}")
            await asyncio.sleep(delay)
    raise last_err


async def _grant_download_behavior(browser, verbose: bool = True) -> bool:
    """Re-arm Chrome's download behavior after the CDP attach.

    Without this, Chrome believes a CDP client owns downloads but no
    subscriber exists, and every file is dropped silently — no event, nothing
    on disk. Mirrors gemini_bot._grant_download_behavior.
    """
    try:
        _STAGING_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    try:
        session = await browser.new_browser_cdp_session()
        await session.send("Browser.setDownloadBehavior", {
            "behavior": "allow",
            "downloadPath": str(_STAGING_DIR),
        })
        if verbose:
            print(f"[flow-backfill] download behavior granted → {_STAGING_DIR}")
        return True
    except Exception as e:
        if verbose:
            print(f"[flow-backfill] download grant failed: {e}")
        return False


# ── Enumeration ─────────────────────────────────────────────────────────

_COLLECT_JS = """() => {
    const out = [];
    document.querySelectorAll('img[data-media-id]').forEach(img => {
        const id = img.getAttribute('data-media-id');
        if (!id) return;
        // Walk up for the tile component tag (flow-image-tile / flow-video-tile)
        // and the grid container that carries the caption as aria-label.
        let kind = '', caption = '', n = img;
        for (let i = 0; i < 8 && n; i++) {
            const tag = (n.tagName || '').toLowerCase();
            if (!kind && /^flow-(\\w+)-tile$/.test(tag)) kind = tag.replace(/^flow-|-tile$/g, '');
            const al = n.getAttribute && n.getAttribute('aria-label');
            if (!caption && al && al.length > 1) caption = al;
            n = n.parentElement;
        }
        out.push({media_id: id, kind: kind, caption: (caption || '').trim()});
    });
    return out;
}"""


async def _select_filter(page, label: str, verbose: bool = True) -> bool:
    """Click one of the grid's media filters ("All media" / "Images" /
    "Videos"). These tabs are the ONLY trustworthy source of an asset's kind:
    the tile component tag reports `image` for video tiles too (their
    thumbnail is a poster `<img>`), so kind is taken from which filter listed
    the asset, not from the DOM."""
    # POLL for the tab — a one-shot lookup right after page.goto() finds the
    # filter bar unrendered and silently reports "no such filter", which is
    # how the whole video pass once exited without downloading anything.
    find = """(label) => {
        const want = new RegExp('^\\\\s*(?:\\\\w+\\\\s+)?' + label + '\\\\s*$', 'i');
        const el = Array.from(document.querySelectorAll('button,[role=button],[role=tab],div,span'))
            .filter(x => want.test((x.textContent || '').trim()))
            .filter(x => { const r = x.getBoundingClientRect();
                           return r.width > 0 && r.width < 300 && r.height > 0; })
            .sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width)[0];
        if (!el) return null;
        el.scrollIntoView({block: 'center'});
        const r = el.getBoundingClientRect();
        return {x: r.x + r.width / 2, y: r.y + r.height / 2};
    }"""
    rect = None
    deadline = time.time() + 25.0
    while time.time() < deadline:
        try:
            rect = await page.evaluate(find, label)
        except Exception:
            rect = None
        if rect:
            break
        await page.wait_for_timeout(700)
    if not rect:
        if verbose:
            print(f"[flow-backfill] filter {label!r} not found")
        return False
    await page.mouse.click(rect["x"], rect["y"])
    await page.wait_for_timeout(2500)
    if verbose:
        print(f"[flow-backfill] filter → {label}")
    return True


async def _scroll_and_collect(page, kind: str, verbose: bool = True) -> dict:
    """Scroll the virtualized grid until the media-id set stops growing.

    The grid is an Angular virtual scroller: only ~9 tiles exist in the DOM at
    any moment, so this must collect on every step, not once at the end.
    """
    # After a filter switch the grid empties and repopulates. Wait for the
    # first tile before the stagnation counter below is allowed to fire —
    # otherwise an empty-but-still-loading grid looks identical to "done"
    # and the pass returns nothing.
    for _ in range(40):
        try:
            if await page.evaluate("document.querySelectorAll('img[data-media-id]').length") > 0:
                break
        except Exception:
            pass
        await page.wait_for_timeout(750)
    else:
        if verbose:
            print(f"[flow-backfill]   no {kind} tiles appeared")
        return {}

    found: dict = {}
    stagnant = 0
    for _ in range(300):
        before = len(found)
        try:
            for row in await page.evaluate(_COLLECT_JS):
                mid = row.get("media_id")
                if mid and mid not in found:
                    row["kind"] = kind
                    found[mid] = row
        except Exception:
            pass
        await page.evaluate("""() => {
            const s = Array.from(document.querySelectorAll('*'))
                .filter(e => e.scrollHeight > e.clientHeight + 150)
                .sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight))[0];
            if (s) s.scrollBy ? s.scrollBy(0, Math.max(400, s.clientHeight * 0.8))
                              : s.scrollTop += 600;
            else window.scrollBy(0, 800);
        }""")
        # Deliberately unhurried. Hammering the Angular virtual scroller at
        # ~1 Hz for hundreds of iterations crashes Flow's renderer, which
        # closes the page target and surfaces as TargetClosedError — that
        # killed two full runs before the cause was understood.
        await page.wait_for_timeout(_SCROLL_SETTLE_MS)
        stagnant = stagnant + 1 if len(found) == before else 0
        if stagnant >= 6:
            break
        if verbose and len(found) != before:
            print(f"[flow-backfill]   …{len(found)} {kind}(s) so far")
    return found


async def _find_unseen_video_tile(page, seen_captions: set):
    """Scroll the Videos grid looking for a clip tile we haven't handled yet.

    Videos need this scan-and-click dance because — unlike stills — their
    tiles carry NO `data-media-id`; the id only becomes knowable once the
    click has put it in the URL. Identified by the thumbnail's alt text
    ("Generated video thumbnail"), with the caption on the enclosing
    flow-grid-tile-container's aria-label.

    Returns {x, y, caption} for the first unseen tile, else None.
    """
    # The returned point MUST be inside the viewport. The first version just
    # handed back whatever rect the query found, so once the scan had to
    # scroll past the fold the coordinates pointed off-screen and
    # page.mouse.click() fired into nothing — 60 clips in a row reported
    # "no detail view opened" while the tiles were sitting there fine. We now
    # scroll the match to centre and re-read its rect before returning.
    js = """(seen) => {
        const inView = r => r.top >= 0 && r.left >= 0 &&
                            r.bottom <= (window.innerHeight || 0) &&
                            r.right <= (window.innerWidth || 0);
        const tiles = [];
        document.querySelectorAll('img[alt*="video thumbnail" i]').forEach(img => {
            const r = img.getBoundingClientRect();
            if (r.width < 120 || r.height < 80) return;
            let cap = '', n = img;
            for (let i = 0; i < 7 && n; i++) {
                const al = n.getAttribute && n.getAttribute('aria-label');
                if (al && al.length > 1) { cap = al.trim(); break; }
                n = n.parentElement;
            }
            if (cap && !seen.includes(cap)) tiles.push({img, cap});
        });
        if (!tiles.length) return null;
        const t = tiles[0];
        t.img.scrollIntoView({block: 'center', inline: 'nearest'});
        const r2 = t.img.getBoundingClientRect();
        if (!inView(r2)) return null;          // caller scrolls and retries
        return {x: r2.x + r2.width / 2, y: r2.y + r2.height / 2,
                caption: t.cap};
    }"""
    seen = list(seen_captions)
    # look at what's on screen, then walk the scroller top-to-bottom
    hit = await page.evaluate(js, seen)
    if hit:
        return hit
    # scrollIntoView above may have just moved a match into place; re-ask
    await page.wait_for_timeout(400)
    hit = await page.evaluate(js, seen)
    if hit:
        return hit
    await page.evaluate("""() => {
        const s = Array.from(document.querySelectorAll('*'))
            .filter(e => e.scrollHeight > e.clientHeight + 150)
            .sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight))[0];
        if (s) s.scrollTop = 0; else window.scrollTo(0, 0);
    }""")
    await page.wait_for_timeout(1200)
    for _ in range(200):
        hit = await page.evaluate(js, seen)
        if hit:
            return hit
        moved = await page.evaluate("""() => {
            const s = Array.from(document.querySelectorAll('*'))
                .filter(e => e.scrollHeight > e.clientHeight + 150)
                .sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight))[0];
            if (!s) { const y = window.scrollY; window.scrollBy(0, 700); return window.scrollY !== y; }
            const before = s.scrollTop;
            s.scrollTop = before + Math.max(400, s.clientHeight * 0.8);
            return s.scrollTop !== before;
        }""")
        await page.wait_for_timeout(_SCROLL_SETTLE_MS)
        if not moved:
            break
    return await page.evaluate(js, seen)


async def _project_title(page) -> str:
    try:
        t = await page.evaluate("""() => {
            const el = document.querySelector('input[value], [contenteditable] , h1, h2');
            const cands = [];
            document.querySelectorAll('input').forEach(i => { if (i.value) cands.push(i.value); });
            document.querySelectorAll('h1,h2').forEach(h => {
                const t = (h.textContent||'').trim(); if (t) cands.push(t); });
            return cands.find(c => c.length > 2 && c.length < 90) || '';
        }""")
        return (t or "").strip()
    except Exception:
        return ""


# ── Download of one asset ───────────────────────────────────────────────

async def _pick_size(page, wanted: str, *, allow_credits: bool = False,
                     verbose: bool = True) -> Optional[str]:
    """Click the download-menu item matching `wanted` (e.g. '4K', '1080p').

    HARD RULE: never click an item whose label mentions credits unless the
    caller explicitly opted in. Flow's video menu lists '4K Upscaled · 50
    credits' right next to the free '1080p Upscaled', and a loose regex on
    '4K' would spend 50 credits per clip.
    """
    items = await page.evaluate("""() => Array.from(document.querySelectorAll('[role=menuitem]'))
        .map((e, i) => ({i, text: (e.textContent||'').trim().replace(/\\s+/g,' ')}))""")
    if not items:
        return None
    costed = [it for it in items if re.search(r"credit", it["text"], re.I)]
    free = [it for it in items if it not in costed]
    pool = items if allow_credits else free
    if costed and verbose and not allow_credits:
        print(f"[flow-backfill] skipping costed option(s): "
              f"{[c['text'] for c in costed]}")

    match = None
    for it in pool:
        if re.search(rf"(?<![0-9]){re.escape(wanted)}\b", it["text"], re.I):
            match = it
            break
    if match is None:
        # Fall back to the largest free "Upscaled", else the first free item.
        ups = [it for it in pool if re.search(r"upscal", it["text"], re.I)]
        match = (ups[-1] if ups else (pool[0] if pool else None))
        if match and verbose:
            print(f"[flow-backfill] {wanted!r} not offered — using {match['text']!r}")
    if match is None:
        return None

    await page.evaluate("""(idx) => {
        const el = document.querySelectorAll('[role=menuitem]')[idx];
        if (el) el.scrollIntoView({block:'center'});
    }""", match["i"])
    loc = page.get_by_role("menuitem").nth(match["i"])
    await loc.click(timeout=8000)
    return match["text"]


async def _ensure_page(pw, browser, page, verbose: bool = True):
    """Return a live (browser, page), rebuilding whatever died.

    A long backfill outlives its tab: Chrome discards a heavy Flow page under
    memory pressure, and every later `page.goto` then raises TargetClosedError.
    The first full run lost its tab at asset 23 of 192 and took the whole run
    down with it, so nothing here may assume the page survives the loop.
    """
    try:
        if page is not None and not page.is_closed():
            return browser, page
    except Exception:
        pass
    if verbose:
        print("[flow-backfill] page died — reopening")
    try:
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        return browser, await ctx.new_page()
    except Exception as e:
        if verbose:
            print(f"[flow-backfill] context gone ({e}) — reattaching over CDP")
        browser = await _connect_cdp_with_retry(pw, verbose=verbose)
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        return browser, await ctx.new_page()


def _recover_from_staging(out: Path, since: float,
                          verbose: bool = True) -> bool:
    """Move the newest post-`since` file out of the download staging dir onto
    `out`. Staging accumulates orphans from months of runs, so the mtime cut
    is what keeps this from grabbing an unrelated leftover."""
    try:
        cands = [f for f in _STAGING_DIR.iterdir()
                 if f.is_file() and not f.name.endswith(".crdownload")
                 and f.stat().st_mtime >= since and f.stat().st_size > 0]
    except Exception:
        return False
    if not cands:
        return False
    newest = max(cands, key=lambda f: f.stat().st_mtime)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        newest.replace(out)
        if verbose:
            print(f"[flow-backfill] recovered {newest.name} from staging")
        return True
    except Exception as e:
        if verbose:
            print(f"[flow-backfill] staging recovery failed: {e}")
        return False


async def _download_one(page, asset: dict, dest_dir: Path, size: str,
                        timeout_ms: int, *, allow_credits: bool,
                        verbose: bool = True) -> Optional[str]:
    """Navigate straight to the asset's detail view and download it."""
    mid = asset["media_id"]
    _t0 = time.time()
    dl_btn = page.get_by_role("button", name=re.compile(r"download", re.I))
    for _ in range(30):
        if await dl_btn.count() > 0:
            break
        await page.wait_for_timeout(500)
    if await dl_btn.count() == 0:
        if verbose:
            print(f"[flow-backfill] {mid[:8]}: no download button in detail view")
        return None

    dest_dir.mkdir(parents=True, exist_ok=True)
    chosen = None
    try:
        async with page.expect_download(timeout=timeout_ms) as dl_info:
            await dl_btn.first.click(timeout=8000)
            await page.wait_for_timeout(900)
            chosen = await _pick_size(page, size, allow_credits=allow_credits,
                                      verbose=verbose)
            if chosen is None:
                raise RuntimeError("no selectable size in the download menu")
            if verbose:
                print(f"[flow-backfill] {mid[:8]}: picked {chosen!r} — waiting for file…")
        dl = await dl_info.value
        suggested = dl.suggested_filename or f"{mid}.bin"
        ext = (Path(suggested).suffix or "").lower() or ".bin"
        # Sequential house naming (Frame1, Frame2, … / Clip1, Clip2, …) so the
        # folder matches the rest of the pipeline's layout and sorts in grid
        # order. The extension is whatever Flow actually served — a 4K still
        # comes down as .jpeg, and renaming that to .png would be a lie. The
        # human-readable caption is preserved in the manifest instead, and the
        # dashboard grid reads it back from there.
        stem = asset.get("save_name") or f"{_slug(asset.get('caption'), mid[:8])}_{mid[:8]}"
        out = dest_dir / f"{stem}{ext}"
        await dl.save_as(str(out))

        # A 0-byte file is the signature of the CDP download trap: Chrome
        # wrote the bytes somewhere else (or dropped them) and Playwright's
        # artifact is empty. Recover from the staging dir before giving up,
        # and NEVER report an empty file as saved — the manifest would then
        # skip it forever on the next resume.
        if out.exists() and out.stat().st_size == 0:
            if verbose:
                print(f"[flow-backfill] {mid[:8]}: 0-byte artifact — "
                      f"checking {_STAGING_DIR.name}/")
            rescued = _recover_from_staging(out, since=_t0, verbose=verbose)
            if not rescued:
                try:
                    out.unlink()
                except Exception:
                    pass
                return None
        if verbose:
            kb = out.stat().st_size // 1024 if out.exists() else 0
            print(f"[flow-backfill] saved → {out.name} ({kb} KB)")
        return str(out)
    except Exception as e:
        if verbose:
            print(f"[flow-backfill] {mid[:8]}: download failed ({e})")
        return None
    finally:
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass


# ── Orchestration ───────────────────────────────────────────────────────

async def _run(project: str, dest: Optional[str], only: Optional[str],
               limit: Optional[int], image_size: str, video_size: str,
               allow_credits: bool, dry_run: bool, re_enumerate: bool,
               verbose: bool, should_cancel=None) -> dict:
    from playwright.async_api import async_playwright

    pid = project_id_from(project)
    au = _authuser()
    base = f"https://flow.google.com/u/{au}/project/{pid}"
    result = {"project_id": pid, "dest": None, "assets": 0,
              "saved": [], "skipped": [], "failed": [], "cancelled": False}

    def _stop() -> bool:
        """Cooperative cancel, checked between assets — a download in flight
        is allowed to finish so we never leave a half-written file behind."""
        try:
            return bool(should_cancel and should_cancel())
        except Exception:
            return False

    pw = await async_playwright().start()
    page = None
    try:
        browser = await _connect_cdp_with_retry(pw, verbose=verbose)
        # Off by default. flow_video's production image path captures Flow
        # downloads with expect_download alone, and re-pointing Chrome at the
        # staging dir starves that of its bytes — the first smoke test of this
        # module saved a 0-byte .mp4 for exactly that reason. Set
        # LOTUS_FLOW_BACKFILL_STAGING=1 to restore the gemini_bot-style grant
        # if a future Flow build stops emitting download events.
        if os.environ.get("LOTUS_FLOW_BACKFILL_STAGING") == "1":
            await _grant_download_behavior(browser, verbose=verbose)
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await ctx.new_page()

        if verbose:
            print(f"[flow-backfill] opening {base}")
        await page.goto(base, wait_until="domcontentloaded")
        for _ in range(15):
            await page.wait_for_timeout(1500)
            if await page.evaluate("document.querySelectorAll('img[data-media-id]').length") > 0:
                break

        title = await _project_title(page)

        # Destination folder. A dry run must not touch the filesystem, so
        # resolve the path without parent_folder_for_pipeline's mkdir.
        import lotus_config
        folder = dest or _slug(title, f"flow_{pid[:8]}")
        if dry_run:
            root = os.path.expanduser(lotus_config.load()["image"]["projects_root"])
            dest_root = Path(root) / folder
        else:
            dest_root = Path(lotus_config.parent_folder_for_pipeline(folder))
        result["dest"] = str(dest_root)
        if verbose:
            print(f"[flow-backfill] destination: {dest_root}")

        manifest_path = dest_root / _MANIFEST_NAME
        manifest = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text())
            except Exception:
                manifest = {}

        # ── Enumeration is asymmetric, because Flow's DOM is ──────────────
        # Stills expose `img[data-media-id]`, so they can be enumerated up
        # front and then fetched by direct URL. Clips expose no id anywhere
        # in the grid — it only exists once a click has put it in the URL —
        # so they are enumerated by caption and handled scan-and-click.
        # Enumeration is CACHED in the manifest under "_enum". Re-scrolling
        # the whole grid on every resume is both slow and the thing that
        # crashes Flow's renderer, so a restart reuses the previous census
        # unless --re-enumerate is passed.
        cached = manifest.get("_enum") if isinstance(manifest.get("_enum"), dict) else None
        imgs: list = []
        vid_captions: list = []
        if cached and not re_enumerate:
            imgs = [a for a in cached.get("images", []) if only != "video"]
            vid_captions = list(cached.get("videos", [])) if only != "image" else []
            if verbose:
                print(f"[flow-backfill] reusing cached census "
                      f"({len(imgs)} image, {len(vid_captions)} video) "
                      f"— pass --re-enumerate to rescan")
        else:
            if only != "video":
                if await _select_filter(page, "Images", verbose=verbose):
                    imgs = list((await _scroll_and_collect(
                        page, "image", verbose=verbose)).values())

            # NOTE: the video census is deliberately deferred until after the
            # stills have downloaded — see the `_census_videos` call further
            # down. Scanning clips takes minutes (each one needs a scroll-and-
            # match pass), and doing it up front meant the user stared at an
            # empty grid and a 0% bar for ten minutes before the first file
            # appeared, which reads as "broken".
            if not dry_run and not only and not limit:
                manifest["_enum"] = {"images": imgs, "videos": []}
                try:
                    manifest_path.parent.mkdir(parents=True, exist_ok=True)
                    manifest_path.write_text(json.dumps(manifest, indent=2))
                except Exception:
                    pass

        if verbose:
            print(f"[flow-backfill] project {pid[:8]} ({title or 'untitled'}): "
                  f"{len(imgs)} image(s) found — starting downloads"
                  + (f", {len(vid_captions)} video(s) cached" if vid_captions else ""))
        if limit:
            imgs = imgs[:limit]
            vid_captions = vid_captions[:max(0, limit - len(imgs))]
        result["assets"] = len(imgs) + len(vid_captions)


        if dry_run:
            for i, a in enumerate(imgs, start=1):
                print(f"   would save [{image_size:>5}] "
                      f"Frames/{_frame_prefix()}{i}.<ext>"
                      f"   ← {a['media_id'][:8]}  {a.get('caption','')[:44]}")
            for i, cap in enumerate(vid_captions, start=1):
                print(f"   would save [{video_size:>5}] "
                      f"Videos/{_clip_prefix()}{i}.<ext>"
                      f"   ← {cap[:44]}")
            return result

        def _claim(stem: str, mid: str, sub: str) -> str:
            """Return a stem that no OTHER media-id already owns.

            Last line of defence against clobbering: even if index derivation
            regresses, a second asset can never be written over the first —
            it gets its media-id appended instead. A real overwrite destroyed
            a clip before this existed.
            """
            for k, v in manifest.items():
                if k == "_enum" or k == mid or not isinstance(v, dict):
                    continue
                other = os.path.basename(v.get("path") or "")
                if other and os.path.splitext(other)[0] == stem:
                    return f"{stem}_{mid[:8]}"
            return stem

        def _manifest_path_of(entry):
            """Manifest values were bare path strings before sequential naming
            landed; they are dicts now. Read both."""
            if isinstance(entry, str):
                return entry
            if isinstance(entry, dict):
                return entry.get("path") or ""
            return ""

        def _save(mid: str, path: str, caption: str = "", kind: str = "image",
                  index: int = 0):
            manifest[mid] = {"path": path, "caption": caption,
                             "kind": kind, "index": index}
            result["saved"].append(path)
            try:
                manifest_path.write_text(json.dumps(manifest, indent=2))
            except Exception:
                pass

        # ── Stills: direct navigation per media id ───────────────────────
        for n, a in enumerate(imgs, start=1):
            if _stop():
                result["cancelled"] = True
                if verbose:
                    print(f"[flow-backfill] cancelled before image {n}")
                return result
            mid = a["media_id"]
            a = dict(a, save_name=_claim(f"{_frame_prefix()}{n}", mid, "Frames"))
            prev = _manifest_path_of(manifest.get(mid))
            if prev and Path(prev).exists():
                if verbose:
                    print(f"[flow-backfill] [img {n}/{len(imgs)}] {mid[:8]}: "
                          f"have {Path(prev).name} — skip")
                result["skipped"].append(prev)
                continue
            if verbose:
                print(f"[flow-backfill] [img {n}/{len(imgs)}] {mid[:8]} "
                      f"{a.get('caption','')[:48]}")
            saved = None
            for attempt in (1, 2):
                try:
                    browser, page = await _ensure_page(pw, browser, page, verbose=verbose)
                    await page.goto(f"{base}/edit/{mid}", wait_until="domcontentloaded")
                    await page.wait_for_timeout(2500)
                    saved = await _download_one(
                        page, a, dest_root / "Frames", image_size,
                        _IMAGE_DOWNLOAD_TIMEOUT_MS,
                        allow_credits=allow_credits, verbose=verbose)
                    break
                except Exception as e:
                    if verbose:
                        print(f"[flow-backfill] {mid[:8]}: attempt {attempt} "
                              f"errored ({type(e).__name__}) — "
                              f"{'retrying' if attempt == 1 else 'giving up'}")
                    page = None  # force a rebuild on the retry
            if saved:
                _save(mid, saved, caption=a.get("caption", ""),
                      kind="image", index=n)
            else:
                result["failed"].append(mid)

        # ── Clips: census now (deferred from above), then download ───────
        if only != "image" and not vid_captions and not _stop():
            if verbose:
                print("[flow-backfill] stills done — scanning for clips…")
            if await _select_filter(page, "Videos", verbose=verbose):
                seen_caps: set = set()
                for _ in range(500):
                    if _stop():
                        result["cancelled"] = True
                        return result
                    hit = await _find_unseen_video_tile(page, seen_caps)
                    if not hit:
                        break
                    seen_caps.add(hit["caption"])
                    vid_captions.append(hit["caption"])
                    if verbose and len(vid_captions) % 5 == 0:
                        print(f"[flow-backfill]   …{len(vid_captions)} video(s) found")
                if not dry_run and not only and not limit:
                    manifest["_enum"] = {"images": imgs, "videos": vid_captions}
                    try:
                        manifest_path.write_text(json.dumps(manifest, indent=2))
                    except Exception:
                        pass
            result["assets"] = len(imgs) + len(vid_captions)

        if vid_captions:
            done_caps: set = set()
            for n in range(1, len(vid_captions) + 1):
              if _stop():
                  result["cancelled"] = True
                  if verbose:
                      print(f"[flow-backfill] cancelled before video {n}")
                  return result
              try:
                  browser, page = await _ensure_page(pw, browser, page, verbose=verbose)
                  await page.goto(base, wait_until="domcontentloaded")
                  await page.wait_for_timeout(2000)
                  if not await _select_filter(page, "Videos", verbose=verbose):
                      if verbose:
                          print("[flow-backfill] video pass: Videos filter "
                                "unavailable after reload — stopping")
                      break
                  hit = await _find_unseen_video_tile(page, done_caps)
                  if not hit:
                      if verbose:
                          print(f"[flow-backfill] video pass: no unseen tile left "
                                f"({len(done_caps)} handled) — stopping")
                      break
                  done_caps.add(hit["caption"])
                  await page.mouse.click(hit["x"], hit["y"])
                  await page.wait_for_timeout(3500)
                  m = re.search(rf"/edit/({_UUID_RE})", page.url or "", re.I)
                  if not m:
                      # One re-aim before giving up: the grid can reflow under
                      # a virtual-scroll recycle between locating the tile and
                      # clicking it, which lands the click on a gap.
                      again = await _find_unseen_video_tile(
                          page, done_caps - {hit["caption"]})
                      if again:
                          await page.mouse.click(again["x"], again["y"])
                          await page.wait_for_timeout(3500)
                          m = re.search(rf"/edit/({_UUID_RE})",
                                        page.url or "", re.I)
                  if not m:
                      if verbose:
                          print(f"[flow-backfill] [vid {n}/{len(vid_captions)}] "
                                f"{hit['caption'][:40]}: no detail view opened")
                      result["failed"].append(hit["caption"])
                      continue
                  mid = m.group(1)
                  prev = _manifest_path_of(manifest.get(mid))
                  if prev and Path(prev).exists():
                      if verbose:
                          print(f"[flow-backfill] [vid {n}/{len(vid_captions)}] "
                                f"{mid[:8]}: have {Path(prev).name} — skip")
                      result["skipped"].append(prev)
                      continue
                  if verbose:
                      print(f"[flow-backfill] [vid {n}/{len(vid_captions)}] {mid[:8]} "
                            f"{hit['caption'][:48]}")
                  # Number a clip by its position in the CENSUS, never by the
                  # loop counter. `n` counts tiles clicked in this run, and the
                  # scan yields them in whatever order the virtual grid hands
                  # over — so `n` names a different clip every run. That
                  # collided on a retry: a freshly-fetched clip was written as
                  # Clip88 over an existing Clip88, destroying it. The census
                  # is cached and stable, so its index is a real identity.
                  try:
                      slot = vid_captions.index(hit["caption"]) + 1
                  except ValueError:
                      slot = len(vid_captions) + n      # unseen: append, never overwrite
                  saved = await _download_one(
                      page, {"media_id": mid, "caption": hit["caption"],
                             "kind": "video",
                             "save_name": _claim(f"{_clip_prefix()}{slot}",
                                                 mid, "Videos")},
                      dest_root / "Videos", video_size, _VIDEO_DOWNLOAD_TIMEOUT_MS,
                      allow_credits=allow_credits, verbose=verbose)
                  if saved:
                      _save(mid, saved, caption=hit["caption"],
                            kind="video", index=slot)
                  else:
                      result["failed"].append(mid)

              except Exception as e:
                  if verbose:
                      print(f"[flow-backfill] video {n}: iteration errored "
                            f"({type(e).__name__}) — rebuilding page and continuing")
                  result["failed"].append(f"video#{n}")
                  page = None
        return result
    finally:
        try:
            if page:
                await page.close()
        except Exception:
            pass
        try:
            await pw.stop()
        except Exception:
            pass


def backfill(project: str, *, dest: Optional[str] = None,
             only: Optional[str] = None, limit: Optional[int] = None,
             image_size: str = _DEFAULT_IMAGE_SIZE,
             video_size: str = _DEFAULT_VIDEO_SIZE,
             allow_credits: bool = False, dry_run: bool = False,
             re_enumerate: bool = False, verbose: bool = True,
             should_cancel=None) -> dict:
    """Download every asset of an existing Flow project, upscaled, into a
    local LOTUS project folder. Returns a result dict; never raises for a
    single failed asset (it lands in result['failed'])."""
    return asyncio.run(_run(project, dest, only, limit, image_size,
                            video_size, allow_credits, dry_run,
                            re_enumerate, verbose, should_cancel))


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(
        description="Backfill a Google Flow project's media into a LOTUS folder.")
    p.add_argument("project", help="Flow project URL (or bare project uuid)")
    p.add_argument("--dest", default=None,
                   help="folder name under the projects root "
                        "(default: slug of the Flow project title)")
    p.add_argument("--only", choices=("image", "video"), default=None)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--image-size", default=_DEFAULT_IMAGE_SIZE,
                   help="download-menu size for stills (default 4K)")
    p.add_argument("--video-size", default=_DEFAULT_VIDEO_SIZE,
                   help="download-menu size for clips (default 1080p)")
    p.add_argument("--allow-credits", action="store_true",
                   help="permit menu options that cost credits "
                        "(video 4K is 50 credits per clip)")
    p.add_argument("--dry-run", action="store_true",
                   help="enumerate and print the plan, download nothing")
    p.add_argument("--re-enumerate", action="store_true",
                   help="rescan the grid instead of reusing the cached census")
    a = p.parse_args(argv)

    r = backfill(a.project, dest=a.dest, only=a.only, limit=a.limit,
                 image_size=a.image_size, video_size=a.video_size,
                 allow_credits=a.allow_credits, dry_run=a.dry_run,
                 re_enumerate=a.re_enumerate)
    print(f"\n[flow-backfill] {len(r['saved'])} saved, "
          f"{len(r['skipped'])} skipped, {len(r['failed'])} failed "
          f"→ {r['dest']}")
    if r["failed"]:
        print(f"[flow-backfill] failed ids: {r['failed']}")
    return 0 if not r["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())

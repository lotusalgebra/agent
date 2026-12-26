# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Non-obvious context before you touch anything

- **LLM calls go through `lotus_llm.py` (since 2026-10-12).** The user chose to get an Anthropic API key (not yet installed). `lotus_llm` uses the Claude API when `ANTHROPIC_API_KEY` or `~/.lotus_auth/anthropic_api_key.txt` exists, and falls back to local Gemma via Ollama otherwise, or on auth/connection/rate-limit/5xx errors. Every caller (`agent_phase1.think()` tool loop via `run_tools`, `agents.py`, `prompts_parser`, `lotus_file_classifier`, `upwork_agent`) must keep working with no key — don't add a code path that requires one. Per-task model/effort/max_tokens live in `lotus_llm.TASKS` (classify=Haiku 5.5, everything else Sonnet 5.5), overridable via `llm.tasks` in `~/.lotus_config.json`; `llm.provider` (`auto|claude|ollama`) and `llm.daily_budget_usd` (default 5) also live there, with spend logged to `~/.lotus_auth/llm_usage.json`. Check with `python lotus_llm.py status|ping`. Once a tool has run in `run_tools`, it never retries on Gemma (no double side effects). `agent.py` is the old direct-Anthropic entry point and is not migrated.
- **Everything-in-browser is the architecture, not Selenium.** External services (Gemini/NB2, Drive, Grok, Claude.ai, Upwork) are driven by *the user's real signed-in Chrome*, attached via Chrome DevTools Protocol on `--remote-debugging-port=9222`. Playwright connects to the running Chrome instead of launching its own Chromium — this is what lets the bots reuse logged-in cookies (Google, X/Grok, Upwork) without re-authing each session. `browser.py` primitives + AppleScript/pyautogui/clipboard/OCR drive the legacy paths (Claude.ai search, OS-level focus). Selenium is deliberately avoided because it can't share a running Chrome's user-data-dir. If you're tempted to reach for `selenium`, `webdriver`, or `playwright.chromium.launch()` (bundled Chromium), stop — use `browser.py` primitives or the CDP-attach pattern in `gemini_bot.py` / `grok_video.py` / `upwork_agent.py` instead.
- **Target machine:** Mac Studio M1 Max, 32 GB. Gemma model (`gemma4:e4b`, ~5 GB) is sized to coexist with other work. Don't swap to larger models without asking.
- **There is a mother/child agent mesh.** The mother (`agent_phase1.py`) can run `agents.py` agents in-process, OR delegate them to a remote `lotus-child.py` over a token-authed WebSocket discovered via mDNS (`lotus_mdns.py`). When you see Parser/Renderer/Review/Archiver references, assume work *may* be remote — never hardcode local paths inside an agent's `run()`.
- **The pipeline has a human review gate.** Parsed prompts land in `~/.lotus_auth/prompts.db` as `pending`. Image generation only fires for rows the user `approves` in the dashboard. Don't add a code path that bypasses `lotus_prompts_db.approved_text_for()` to "speed things up" — the gate is the product.

## Running and developing

Project root is `~/LotusAgent` with a local `venv/`. Activate before any Python work:

```bash
cd ~/LotusAgent && source venv/bin/activate
```

### Canonical startup procedure

Single command (preflight handles Chrome):

```bash
cd ~/LotusAgent && source venv/bin/activate && python agent_phase1.py v
```

`agent_phase1.py:main()` calls `lotus_preflight.ensure_lotus_chrome()` before instantiating the agent. Preflight discovers Chrome cross-platform (`darwin` / `win32` / Linux), reuses an existing Chrome on `:9222` or launches a detached one with `--remote-debugging-port=9222 --user-data-dir=~/.lotus_auth/chrome_cdp_profile/`, waits up to 10 min for Gemini sign-in if needed, then sets `os.environ["LOTUS_CDP_URL"]` so the browser-driven agents (`gemini_bot`, `gemini_bot_human`, `grok_video`, `upwork_agent`) attach via CDP. **Don't bypass it** by launching Chrome without `--remote-debugging-port` — the bots have no fallback path. `LOTUS_SKIP_PREFLIGHT=1` is the sanctioned bypass for voice-only / Ollama-only sessions.

**Mic permission must belong to the launching app** (Terminal / iTerm / the IDE running Python). macOS TCC silently blocks PyAudio for grandchild processes that don't inherit a Microphone grant — the symptom was an indefinite hang at calibration. `voice.py:VoiceEngine.__init__` now runs calibration on a thread with a 10 s timeout and raises a clear platform-specific `RuntimeError` instead (fix shipped 2026-05-04). If calibration ever stalls again, check `lsof -p <pid> | grep -i audio` and System Settings → Privacy & Security → Microphone for the launching terminal.

**Hard requirement: Playwright ≥ 1.59.** `lotus_preflight.ensure_playwright_version` refuses start otherwise — 1.55 had a `Browser.setDownloadBehavior` protocol error attaching to real Chrome via CDP. Upgrade with `pip install -U playwright && python -m playwright install chromium`. (Note: `SESSION_STATUS.md` from 2026-04-27 still warns against upgrading from 1.55 — that warning is superseded.)

### Python entry points

| Entry point | Brain | Needs | When to run |
|---|---|---|---|
| `python agent_phase1.py [v\|t]` | Local Gemma via Ollama (`http://localhost:11434`) + content-pipeline orchestrator | Ollama + `gemma4:e4b` | Default daily driver |
| `python agent.py [v\|t]` | Anthropic API (`claude-sonnet-4-20250514`) + HybridRouter | `ANTHROPIC_API_KEY` env var | Only if user explicitly set a key |
| `python server.py` | WebSocket + HTTP dashboard server | websockets | Usually auto-started by the agents; run standalone only to debug the dashboard |
| `python enroll.py [name]` | Hands-free voiceprint enrollment | resemblyzer, pyaudio | Initial setup or re-enroll (workaround for macOS PyAudio segfault seen in `auth.py::enroll`) |
| `python lotus-child.py --port <p> --agents <list>` | Hosts a subset of the agent mesh as a standalone WebSocket worker | shared token at `~/.lotus_auth/token.txt`, reachable Ollama URL | Run on a second machine (or extra port locally) to delegate ParserAgent / RendererAgent / ReviewAgent / ArchiverAgent work off the mother |
| `lotus_insta_growth.py` (untracked; no CLI — called as the `insta_growth` tool in `agent_phase1.py`) | Headless Claude Code (`claude -p`) on the user's Claude.ai Pro login, loading the `insta-growth` + `yt-*` skills from `~/.claude/skills` | `claude` on PATH, signed in; live data only from the claude.ai vidIQ connector's read tools | Instagram / YouTube growth questions. Runs only allowlisted skill scripts, passed as argument lists, never shell strings — keep it that way |
| `python lotus-model.py <pull\|switch\|remove>` | Manage the mother's Ollama model | Ollama running | Switch Gemma variants without editing config by hand |

Voice-auth CLI on `agent.py` (legacy path — `enroll.py` is preferred):
```bash
python agent.py enroll <name>    # 5-phrase enrollment
python agent.py users            # list enrolled users
python agent.py remove <name>    # delete user
python agent.py reset            # wipe ~/.lotus_auth
```

### Requirements files (split by phase)

- `requirements_phase1.txt` — foundation (requests, SpeechRecognition, edge-tts, pyaudio, whisper)
- `requirements.txt` — full stack including `anthropic`, `pyautogui`, `resemblyzer`, `websockets`, Playwright, google-genai, mistune
- Install the narrower one unless the task needs more.

### Tests

All tests are scripts — there is no `pytest` runner or lint step. Run them directly and read stdout.

| Test | Needs | What it covers |
|---|---|---|
| `tests/test_pipeline_e2e.py` | mother running on `ws://localhost:8765`, Ollama up, token at `~/.lotus_auth/token.txt` | Real end-to-end — connects as the dashboard would and validates every pipeline stage |
| `tests/test_agents.py` | Ollama only | In-process agent-mesh smoke test (Parser/Renderer/Review/Archiver via `agents.py`) |
| `tests/test_social_mcp.py [--live]` | nothing (spawns `tests/fake_social_mcp.py` over stdio; `--live` also needs Ollama or a Claude key) | `lotus_mcp` + `lotus_social` against stand-in IG/YT MCP servers: draft/skip/approve/reject, placeholder gate, audit, `/api/social/*` auth |
| `tests/corpus_regression.py` | nothing — pure parser test | Runs `prompts_parser` against `tests/corpus/{luxury,tech,medical}.md` and diffs against `expected_*.json`. Catches parser regressions when changing fast-paths or Gemma classification |
| `tests/test_luxury_mdfile.py` | nothing | Exercises `prompts_parser.py` against the 63 KB LUXURY_REBUILD markdown |
| `tests/test_cinematic_pairing.py` | nothing (sets `LOTUS_SKIP_PREFLIGHT=1`, stubs `_gen_video`) | Dry-runs the cinematic clips stage without spending Flow credits: only motion prompts become clips, each animated from its own act's keyframe, missing keyframe degrades to text→video |
| `tests/run_luxury_full.py` | mother running, Ollama, Chrome | Not a test — a one-shot WS runner that drives a full luxury pipeline and aborts after 3 consecutive frame failures |

Run any of them as `venv/bin/python tests/<name>.py`. `test_pipeline_e2e.py` still asserts the superseded auto-approve path and its `FAIL_FAST` masks every later stage, so a failure there is not automatically a regression.

### Subprojects (separate `npm` scopes)

- **`lotus-ui/`** — Vite + React 19 + Tailwind dashboard. `npm run dev` / `npm run build` / `npm run lint` (ESLint). TypeScript strict.
- **`lotus-ads/`** — Remotion 4.0.544 (upgraded 2026-11-18) video-ad template (`src/Ad.tsx`, per-format layouts in `src/layout.ts`) + `pipeline/render.mjs` (bundle once, render N jobs). Orchestrated by **`lotus_ads.py`** at the repo root: brief JSON → ingest (ffmpeg trim/30 fps) → optional TTS (gemini/elevenlabs/say) + whisper word timings → captions + copy-fit lint → render every hook variant × 9:16/4:5/1:1/16:9 → gain to −14 LUFS through a numpy look-ahead peak limiter (`lotus_ads._peak_limit`, sample ceiling −2.2 dBFS; since 2026-11-02, because plain linear gain capped by true peak let one SFX transient hold whole ads at −15…−18 LUFS — the limiter only acts on ~3% of samples), QC, posters, `manifest.json`, `index.html`. Dashboard **Ads** tab → `/api/ads/{briefs,status,render,cancel}` in `lotus_ads_api.py` (hooked into `server.py` beside `lotus_social`). **Industry templates** (`"template"` in the brief: `bold` default, `ecommerce`, `beverage`, `restaurant`, `jewellery`, `cloudkitchen`, `d2c`) are themes in `lotus-ads/src/templates.ts` — fonts, caption plate, cut style, grade, particles, studio backdrop, end card (`shop`/`menu`/`luxe`/`app`/`clean`/`pill`); an optional `offer` block (item, price, mrp, badge, code, rating, chips, disclaimer) feeds the offer sticker + end card. Scenes take `clip` (video), `image` (`fit: cover|contain`), `generate` (prompt → LOTUS image engine, cached in `<id>_assets/`, studio fallback; the 2026-11-01 Gemini-in-Chrome smoke test returned nothing after 5 min, untriaged) or neither (media-free studio scene; `big` = large stat); an all-studio brief drops the 16:9 footage panel. Starter briefs in `lotus-ads/templates/*.json` (`_template` = gallery metadata) — `/api/ads/templates` lists them with demo renders from the `ads-templates` project, `/api/ads/new` copies one into `<project>/Ads/`. Scene `card`s (review, callouts, split before/after, countdown, checklist, agitate, formats) are creative overlays per scene. **SFX layer (2026-11-02):** `lotus_ads.schedule_sfx` auto-places one-shots from `lotus-ads/assets/sfx/<role>.wav` (Pixabay; `SOURCES.json` records the sources) on beats the template already animates: a whoosh into every cut, pops on callout/checklist/format items and review stars, typing under the review quote, a swipe on the split slider, a tick under the countdown, a hit on agitate, a ding when the offer sticker lands, and an impact on the end card. Each sound starts `SFX_PEAK[role]` early so its loudest point lands on the beat. `SFX_LEVEL` keeps effects ~2–4 dB under the bed: the first guess of ~0.3 left them 9–14 dB under and masked. Loud transients (swipe, ding) are kept lower because the TP cap otherwise holds the whole ad under −14 LUFS. They render as `audio.sfx` `<Sequence><Audio>` items in `Sound`. The brief can set `"sfx": false` or `"sfxVolume": 0.5`. Music beds are per mood, in `assets/music/` (2026-11-02). Each `start` sits on a strong downbeat after the intro. `lotusalgebra` is a white-paper house theme (work plays in a framed panel, `panelShape: phone|wide`, logo PNG from `brand.logo` is ingested). Copy craft follows the installed `ad-creative` skill (hook moves, on-ramp rule, no AI tells). Briefs live at `<projects_root>/<project>/Ads/<id>.json` and output to `<project>/Ads/<id>/`; relative paths resolve against the brief dir, the project folder, then `lotus-ads/`. ffmpeg is the system one if on PATH, else Remotion's bundled copy — that copy lacks most filters (no `fps`, `ebur128`, `drawtext`) and the aiff/m4a muxers, so the code uses `-r`, wav and `volume`. **Editable Premiere/Resolve timeline (2026-11-18):** `node lotus-ads/pipeline/export-otio.mjs <out>/<id>/_raw/<name>.props.json` renders the ad as layers through the `layer` prop (`base` = footage + grade + motion graphics + grain + end-card backdrop, ProRes 422; `overlay` = hook, captions, cards, offer, bug, end-card copy, ProRes 4444 alpha; `music`/`sfx`/`vo` = WAV stems) and writes `<out>/<id>/otio/<name>/<name>.otio` beside them. Verified: base+overlay composites to the finished ad (mean diff ≈1.4/255), stems sum to the mix (corr 0.999, only the master gain differs). Premiere 27 imports the `.otio` via File → Import but makes a **1920×1080 sequence regardless of format** — set the sequence frame size after import. Stems are pre-master (16-bit), so master to −14 LUFS in Premiere. `agitate` cards stay in `base` (blend-mode flash). Needs Node + `npm install` in `lotus-ads/`; not bundled into the .app yet. Remotion needs a paid company license for companies over 3 people — check before shipping. This path uses ffmpeg by design (ad batch rendering), unlike `blender.py`; Premiere stays the tool for the Shorts' cinematic cut.
- **`lotus-desktop/`** — Electron shell. Spawns a bundled PyInstaller mother on launch (see the unified `.app` build below), or connects to a remote mother in LAN-client mode. `npm start` for dev, `npm run build:mac|win|linux` via electron-builder.

### Dashboard

The Python `server.py` serves HTTP on `localhost:8766` + WebSocket `ws://localhost:8765`. Auto-started when either agent boots. `/`, `/dashboard` and `/dashboard.html` now **302 to `/lotus-ui/dist/index.html`**, so the React build is the default UI. UI changes therefore need `cd lotus-ui && npm run build` before they show up; legacy `dashboard.html` is no longer what users see.

**Whoever binds 8765/8766 first wins.** The installed `LOTUS Agent.app` launches its own frozen mother, so start `python agent_phase1.py v` from source *before* opening the app if you want it to render current code. If you start the source mother from a non-interactive shell, run it detached (`nohup python -u agent_phase1.py v >> ~/.lotus_run.log 2>&1 &`). The losing bundled mother still holds open handles on `pipelines.db`, so kill it (`pgrep -f Resources/lotus-mother`). Killing it is safe for the app window.

## Architecture

```
Voice → VoiceEngine (voice.py) → [VoiceAuth verify, auth.py] → HybridRouter.classify (router.py)
                                                                  │
                                                        ┌─────────┴─────────┐
                                              route="search"           route="task"
                                                        │                   │
                                       Drive Claude.ai browser       Anthropic API + TOOLS
                                       (browser.py / pyautogui)      loop in agent.py
                                                        │                   │
                                                        └─────── ToolExecutor (tools.py)
                                                                            │
                                                                  DashboardServer.broadcast

Content-pipeline path (agent_phase1.py orchestrates):
  prompts.md → prompts_parser (mistune AST + Gemma classification)
            → lotus_prompts_db.add_batch (status=pending, persisted in prompts.db)
            → user approves/edits/rejects rows in dashboard
            → lotus_prompts_db.approved_text_for(source_hash) returns gated set
            → _gen_image router → gemini_bot (Playwright) → gemini_api (key rotation)
                                                          → gemini (legacy OCR) [only if API worked this session]
            → saved under lotus_config folder layout (Techengine<MMDDYYYY>/...)
            → lotus_history records every frame in SQLite

Agent-mesh path (Phase D — agents.py + lotus-child.py + lotus_mdns.py):
  mother (agent_phase1) ─┬─ in-process agents (default)
                         └─ RemoteAgent → WebSocket → lotus-child.py
                                          (mDNS discovery on _lotus-agent._tcp.local.,
                                           token-hash fingerprint in TXT record)
```

### Cross-file relationships (read these before editing)

- **Tool definitions live in two places.** Adding a new tool in `agent.py` requires (1) an entry in the `TOOLS` list with JSON input schema, AND (2) a matching `tool_<name>(self, **params)` on `ToolExecutor` in `tools.py`. `ToolExecutor.execute` dispatches via `getattr(self, f"tool_{tool_name}")` — method names must exactly match tool-name strings.
- **HybridRouter classification is keyword-based, not LLM-based.** `router.py` has hardcoded `SEARCH_TRIGGERS`, `TASK_TRIGGERS` plus a question-word fallback. If routing looks wrong, adjust the lists — don't add a classifier.
- **Search routing is browser automation, not API.** `HybridRouter.send_to_claude_chat` locates a Claude.ai tab (AppleScript on macOS), pastes the query via clipboard, presses Enter. The response is **never** programmatically captured — the user reads it in the browser. Don't try to "fix" this.
- **`_gen_image` chain is runtime-configurable, and `human` is deliberately excluded from auto-fallback.** `agent_phase1._GEN_ENGINES` defines four tiers. The fourth is `flow` → `flow_video.create_image_and_download`, Nano Banana via Google Flow, which has its own quota separate from Gemini chat; its chain is `[flow, playwright, api]`. **Not `flow_bot.py`** — that module targets the pre-2026-07 Flow UI, returns None for non-9:16 frames, and is obsolete. The other three are `playwright` (`gemini_bot.create_image_and_download`), `human` (`gemini_bot_human` — CDP DOM locators + AppleScript Cmd+V + Playwright `page.expect_download()` for the **6.9 MB full-res download**, vs ~697 KB from canvas-export), `api` (`gemini_api`). Default chain is `[playwright, api]`; `human` is excluded by default because its failure modes overlap with playwright's *and* it pops a surprise visible Chrome window. Switch primary live via `POST http://localhost:8766/api/config/pipeline {"pipeline":"human"}`, or persistently via `image.pipeline` in `~/.lotus_config.json`, or via `LOTUS_GEN_IMAGE_PIPELINE`. When `human` is primary the chain becomes `[human, playwright, api]`. `gemini_api` is sticky-skipped for the rest of the session after a plan-level 429 (`_gen_api_plan_blocked`) — don't waste 30 s/frame retrying. **Don't replace the Playwright `page.expect_download()` path with raw CDP clicks** — empirically Chrome silently drops the file when there's no active CDP download subscriber. Legacy `gemini.py` (OCR) is no longer in the chain; kept on disk for reference only.

- **Every image save passes a full-res gate.** `lotus_imgutil.MIN_FULLRES_LONG_EDGE = 1600`, checked in `gemini_bot` (`_accept_fullres`), `flow_video`, and `flow_bot`. A download below it is `unlink()`ed so the cascade tries the next strategy. That means an empty `~/.lotus_auth/download_staging/` after a failed run is the gate working, not a lost file. Never "fix" a download failure by lowering the gate. Gemini's UI stopped sending the resolution field on the `c8o8Fe` download RPC (2026-09), so `gemini_bot._ensure_fullres_download_route` rewrites the request (`LOTUS_GEMINI_DOWNLOAD_RES`: `1` = 2K default, `2` = 4K). **`gemini_bot_human.py` does not have this fix.**

- **`image.gemini_model` / `image.thinking_level` default to `None` on purpose.** `None` means `gemini_bot` doesn't touch Gemini's mode picker at all. Forcing a reasoning model makes Gemini reply with prose about the prompt instead of an image. If a run returns text instead of frames, check these two config keys first. **Since 2026-12-24 the user has them set to `Carbon` / `High` on purpose** (Gemini's picker is now Auto / 4 Hydrogen / Neon / Carbon plus a Low/Medium/High "Thinking level" submenu); don't reset them to null unless renders start returning text.

- **`lotus_config.google_authuser()` pins which signed-in Google account the bots drive.** Resolution: `LOTUS_GOOGLE_AUTHUSER` → `google.authuser` → fallback `1`. The Ultra plan (Veo credits) lives on one account, and its `u/N` index differs per Chrome profile, so `google.authuser` and `google.chrome_profile` must change together. Flow's own ULTRA badge is not a reliable indicator.
- **Voice auth verifies the *same* audio that contained the wake word** (`agent.py::run_voice_loop`). The raw `AudioData` from the wake-word utterance is passed to `VoiceAuth.verify`. Refactoring to re-listen after the wake word would let an attacker play a "Lotus" recording of the user and then speak commands themselves — keep the single-audio verification.
- **`agent_phase1.py` is the daily orchestrator, not a toy.** It imports `voice.py`, `lotus_config.py`, `lotus_history.py`, `lotus_recorder.py`, `prompts_parser.py`, `lotus_prompts_db.py`, and the gemini modules. It does **not** import `tools.py`, `router.py`, `auth.py`, or `server.py` — the two agents represent different trust/capability tiers. Don't DRY them together.
- **`browser.py` is the one true browser primitive module.** `focus_chrome_tab`, `open_url`, `screenshot`, `ocr_data`, `find_text`, `click`, `paste_text`, `press`, `wait_for_text`. Prefer composing these over hardcoded `pyautogui` coordinates — UI elements are located by OCR so automations survive Google UI refreshes.
- **`prompts_parser.py` uses Gemma as a classifier, not a parser.** mistune builds the AST deterministically; each candidate block is sent to Gemma for a single-prompt "cleaned prompt or reject" decision. `extract_candidates()` returns a list of dicts (text, slide_title, topic_number, slide_number, source_type, text_hash) — the dict shape is the contract that `lotus_prompts_db.add_batch` consumes, so don't strip fields when adding new ones, and don't replace either half (mistune ↔ Gemma) with the other.

- **`lotus_prompts_db.py` is a review gate, not a cache.** Its DB (`~/.lotus_auth/prompts.db`) is *separate* from history (`history.db`) on purpose — wiping prompt-review state must not affect generation history. Generation only consumes `approved_text_for(source_hash)`; rows stay `pending` until a user acts in the dashboard. A row's identity is `(source_hash, text_hash)` UNIQUE, so re-running the parser on the same MD file is idempotent — re-extraction won't lose prior approvals.

- **`lotus_file_classifier.py` is heuristic-first, Gemma-fallback.** `/api/upload` calls `classify_file(path)` after saving the upload. The heuristic scans the first 8 KB for known prompt-pack markers (`## SLIDE`, `## POST`, `## TOPIC`, `NB2 PROMPT`, `Production Bible`, `\d+ slides each`, `Instagram carousel`, fenced code blocks) and returns instantly with verdict 'yes'. Strong-NO patterns (XML/HTML headers, `import`/`def`/`function` at top) return 'no' instantly. Only when neither tier fires does it call Gemma. **The verdict is always advisory** — the dashboard's "Treat as prompts file anyway" link in `SourceDropzone` lets the user override 'no'/'uncertain'. 'yes' verdicts auto-load the file via `onPath`; everything else waits for explicit confirmation. Don't tighten this into a hard block.

- **`lotus_pipelines_db.py` snapshots the multi-pipeline registry.** Every call to `_pipeline_broadcast` upserts every live pipeline's metadata into `~/.lotus_auth/pipelines.db`. On agent boot, `LotusPhase1.__init__` calls `_rehydrate_pipelines_from_db` to restore non-terminal rows (i.e. `stage != 'done' AND cancelled = 0`) into `_pipelines`. **Render-loop threads do NOT come back automatically** — every rehydrated pipeline is force-paused with `pause_reason='restored from previous session'`; the user resumes via the UI. Terminal/cancelled rows stay in the DB for the A2 "All Pipelines" overview but never re-enter the live registry.

- **Agent mesh is a separate trust tier from the orchestrator.** `agents.py` defines `BaseAgent` (submit/status/health) and the four concrete agents (Parser/Renderer/Review/Archiver). Each `submit(task)` runs on a daemon thread so a blocking Playwright/OCR call inside an agent can't stall the mother's event loop. Agents are exposed remotely by `lotus-child.py` over a JSON-over-WebSocket protocol gated by the shared token in `~/.lotus_auth/token.txt`. `lotus_mdns.py` advertises children on `_lotus-agent._tcp.local.` with the SHA-256(token)[:16] fingerprint in the TXT record — the mother only auto-registers children whose fingerprint matches. The token itself never leaves the machine; mDNS is for discovery, not auth.

- **Children don't run their own Ollama.** `lotus-child.py::_build_agent_factories` sets `OLLAMA_URL` to the mother's reachable URL *before* importing `agents`, so ReviewAgent/ArchiverAgent reach back to the mother for Gemma calls. Don't refactor an agent to import Ollama URL from config at module-load time — the late-binding import is what makes remote children work.

- **`lotus_preflight.py` is cross-platform Chrome control.** Chrome binary discovery is a list of candidates per `sys.platform` (`darwin` / `win32` / Linux `which`). When adding new CDP-driven agents, route through preflight rather than re-implementing the Chrome launch — it's the only place that broadcasts `"Sign in to Gemini"` state to the dashboard while the user authenticates.

- **`grok_video.py` is image-to-video over CDP, not API.** Connects via `LOTUS_CDP_URL` to grok.com/imagine, uploads the source PNG, picks `Video` tab + quality + duration + aspect, types prompt, polls `<video>` for finished MP4, then fetches via Playwright's `APIRequestContext` (uses Chrome's cookie jar) — fall back to `<video>.src` direct fetch only if that fails. Selectors are **text-based** ("Video", "720p", "Aspect Ratio", "Submit") because Grok's CSS classes churn — keep them text-based when patching.

- **Instagram/YouTube go through MCP servers, and comment replies are draft-only.** `lotus_mcp.py` spawns pinned stdio servers (`npx @mikusnuz/meta-mcp@2.2.0`, `uvx` pauling-ai/youtube-mcp-server at a fixed commit; override with `mcp.servers` in config) with credentials from `~/.lotus_auth/mcp/` (`instagram.env`, `youtube/client_secret.json` + `token.json`), never from the config or repo. `lotus_social.py` drafts replies into `~/.lotus_auth/social.db` and writes audits to `reports/*_social_audit_*.md`; the dashboard **Social** tab (`/api/social/*`, bearer token required, unlike most of the HTTP API) is the review queue. `lotus_social.approve()` is the only code path that posts, it claims the row atomically (double-click safe), and it refuses any reply still containing a `[PLACEHOLDER]` (which the drafter emits when it would otherwise have to guess a fact). Keep it that way: no auto-post, no auto-approve.
- **`lotus_publish.py` posts finished Shorts to YouTube Shorts + an Instagram Reel through the claude.ai vidIQ connector (2026-12-12).** This is the user's decision of 2026-12-12: one approval per post, then automatic. `prepare(video)` probes it (vertical, ≤ 3 min) and has `claude -p` write the YT title, description and tags plus the IG caption with the yt-package / yt-seo / insta-growth / humanizer skills. It makes no vidIQ calls, so it spends no credits. The row lands in `~/.lotus_auth/publish.db` as `review`, and YT privacy defaults to `public` (`publish.youtube_privacy`) and is shown in the form. The dashboard **Publish** tab (`/api/publish/*`, bearer token; `/api/publish/posts/<id>/video` streams the preview with Range) is the only place it goes live. `approve()` claims the row atomically, then: `vidiq_video_upload` (LOTUS runs the returned curl itself, allowlisted to HTTPS `storage.googleapis.com`, only the approved file, no shell) → `vidiq_social_post_draft_create` with both destinations → `_verify_draft` (the draft must carry the exact approved title and caption) → `vidiq_social_post_publish` with that revision → `vidiq_social_post_status`. Each vidIQ step is its own `claude -p` run with exactly one tool allowed, and LOTUS reads the real tool call and result from the `stream-json` transcript. It refuses if the call's input differs from what it asked for. Only the free tools in `FREE_TOOLS` can run (posting to YT/IG costs 0 credits; vidIQ analytics tools cost 5 each, so they are deliberately absent). Accounts come from `publish.youtube_account_id` / `publish.instagram_account_id`, else `vidiq_social_account_list`. Test offline with `venv/bin/python tests/test_publish.py`, which stubs vidIQ (20 checks). Comment replies (`lotus_social`) are still draft-and-approve per reply. Narration in posted videos is always the user's own voice, never TTS.
  **Phase 2 (2026-12-12):** paid vidIQ tools are allowed only through `vidiq_call`, which books them in the `credits` table of `publish.db` *before* the call and refuses past `monthly_credit_cap` (default 150, set in the Publish tab). `PAID_TOOLS` is the whole paid list: video_stats 5, instagram_my_post_analytics 5, video_comments 5, reply_to_comment 1. **Stats:** opt-in (`stats_enabled`, off by default). `start_scheduler()` runs from `server.py` once the HTTP port binds and ticks every 15 min. Each tick refreshes in-flight posts (free; `_extract_ids` pulls the YT video id and IG media id from the post status) and takes due checkpoints at 24 h and 168 h after `published_at` (YT + IG = 10 credits, plus a `claude -p` summary with no tools). Results are in the `stats` table. **YouTube comments via vidIQ:** when the YouTube MCP route has no credentials (`lotus_social._via_vidiq`), `fetch_and_draft('youtube')` makes one channel-wide `vidiq_video_comments` call (5 credits). It skips the channel's own comments and threads it already answered, and drafts with `lotus_llm` into `social.db` as before. `approve()` posts with `vidiq_reply_to_comment` (1 credit; `verification_required` fails without posting). vidIQ has **no Instagram reply tool**, so IG replies still need the Meta MCP route. Under vidIQ the YouTube **Run audit** button makes ONE `vidiq_youtube_channel_audit` call (10 credits, booked in the ledger). The `yt-audit` skill then writes the report on `claude -p` with Read only, to `reports/*_social_audit_youtube.md` beside the raw `*_vidiq.json`. `insta_growth`'s vidIQ reads are **not** metered by the ledger: each costs 5 credits and Claude decides how many. Offline test: `tests/test_publish_phase2.py` (20 checks).
- **`lotus_film.py` runs the cinematic-film skill as a LOTUS step (phase 3, 2026-12-13).** The dashboard **Films** tab (`/api/film/*`, bearer token; `/api/film/<slug>/file?path=` serves stills/MP4s inside the film folder only) takes a topic. The flow is: `claude -p` (Pro login) researches and writes `script.json` / `photos.json` / `map.json` / `facts.md`, with `Write`/`Edit` scoped to `//<film folder>/**` (verified: writes outside are blocked). Then `make_beats.py` (one auto-fix round for lint), then **GATE beats**. Next the skill's scripts run in the skill's `.venv`: Commons images → map → grade → **scratch voice** (edge-tts `film.scratch_voice`, default `hi-IN-MadhurNeural`, retried in the `tts_say --cmd` loop) → split/narration → `claude -p` writes `scene.py` (up to 3 tries fed the render error) → probe stills + `out/look_sheet.jpg` + 30 s draft at 720x1280. That reaches **GATE look**, then **GATE voice**, where `RECORDING_SCRIPT.md` is written and the user drops `audio/takes/<take>.wav` (.m4a/.mp3 converted). Each take is checked against the SHA-256 of the scratch takes: a scratch take is refused. Then split → cues → `build_sfx` → `mix_soundtrack --lufs -14` → full 1080x1920 render, giving **GATE final**, then `lotus_publish.prepare()`. `lotus_publish.prepare` itself refuses any video under a folder whose `lotus_film.json` says `voice != "own"`. Every gate has Revise-with-notes; a failed step has Retry. State is `<film>/lotus_film.json` (atomic writes); films live in `film.root` (default `~/Desktop/InstgramPost`) as `<Slug>_Film/`. No vidIQ or Flow credits. Not done: the user's on-camera cold open (assemble in Premiere), a score/music bed, captions. Offline test: `tests/test_film.py` (27 checks).
- **`upwork_agent.py` + `upwork_db.py` is a three-tier handoff.** Real Chrome via CDP scrapes the Best Matches feed (Upwork blocks bundled Playwright Chromium), local Gemma scores each job with reasons, optional Claude.ai (browser) drafts the proposal. Selectors fall back to semantic queries (`article`, `[data-test=...]`, role=heading) and text patterns because Upwork's class names are obfuscated. State persists in `upwork_db` (separate SQLite, not part of the prompts/history/pipelines DBs).

- **`blender.py` renders MP4 directly via Blender's built-in FFmpeg encoder.** Templated Blender Python script (`blender_jobs.py.tmpl`) is materialised per call with token replacements, then run via `Blender --background --python <script>`. **Do not call external `ffmpeg` from this path** — that conflicts with the user's "FFmpeg → Premiere Pro" preference (Premiere is for cinematic-join / final cut). Blender path candidates are an explicit list; 4.2 LTS is preferred because it's the only build that ships with FFmpeg.

- **`photoshop.py` is currently PAUSED** (see `SESSION_STATUS.md` A15). Module + `photoshop_jobs.jsx` template are written but not smoke-tested. If you resume it, ask the user for the watermark logo path and explicit OK to launch Photoshop before running anything — it drives the live PS app via JSX.

## Video & cinematic storyboard (Flow / Veo)

Newer than most of this doc, so read the code alongside it. Every video render **spends provider credits** (~7+ Flow credits per clip; images are free), which is why every path below is gated.

- **`_gen_video(prompt, target, image_path=None, *, aspect, duration)`** in `agent_phase1.py` mirrors `_gen_image`. `_VIDEO_ENGINES` maps `flow` → `flow_video.image_to_video` / `text_to_video` and `grok` → `grok_video.image_to_video` (Grok has no text→video, so it's skipped when `image_path is None`). Primary comes from `LOTUS_GEN_VIDEO_PIPELINE` → `video.pipeline` → `flow`, and the chain is `[primary, other]`. It can also be switched live via `POST /api/config/video-pipeline`. The comment above `_VIDEO_ENGINES` saying it is "NOT wired into the automated pipeline stages" is stale: the cinematic clips phase and frame regen both call it.
- **`flow_video.py` drives Flow's Radix popover UI.** Generation params live only in the param-chip popover, and Radix ignores JS `.click()`, so it needs real Playwright pointer events (`page.mouse` on the chip rect, then `get_by_role` by accessible name). Prompt input is the widest `[contenteditable="true"]`. Flow moved to `flow.google.com/u/<N>/`; `flow_video._FLOW_URL` still targets `labs.google/fx/tools/flow` and works only through the redirect.
  **Availability gate (fixed 2026-11-02, uncommitted).** `is_available()` used to return true only when a `labs.google` tab was already open, so once Flow redirected to `flow.google.com` every clip silently skipped Flow and fell through to Grok. `_is_flow_url()` now matches both hosts, and `is_available()` returns true whenever CDP is reachable, because `_find_or_open_flow_page` opens a tab itself. If clips land from Grok instead of Flow/Veo, check this fix is still in the tree.
  **Flow redesign (patched 2026-11-02).** The current UI works like this:
  - The param chip is `aria-label="Settings trigger"`. Popover rows are `role=radio`, not tabs. `_click_pop` tries radio → tab → button.
  - Video sub-modes are **Frames | Ingredients**, and Ingredients is the default.
  - Quantity reads `x1`…`x4` and **defaults to x2, which doubles the credits**.
  - Resolution is 360p/720p.
  - The model is a dropdown (`button … arrow_drop_down` → `menuitem`). It offers Omni 1.1 Flash (the default), Veo 3.1 Lite, Fast and Quality.
  - In Frames mode the start frame goes in a **Start** slot, not a file input. Start opens a "Select a frame image" picker. Its visible **Upload media** button opens a file chooser; a hidden tooltip with the same text breaks `get_by_text`. Then click the uploaded file's row and press **Add to prompt**.
  - **Clear prompt** empties both the frame slot and the text. The submit button is **Start generation**.

  `_set_video_params` sets Frames, aspect, model, 720p, duration and x1. It then reads Flow's own "Generating will use N credits" line and **refuses to submit above `LOTUS_FLOW_MAX_CREDITS` (default 15)**.

  The model comes from `LOTUS_FLOW_VIDEO_MODEL` → `video.model` → `Omni 1.1`. That is the user's pick for cinematic clips. Costs on 2026-11-02 at 9:16, 8 s, 720p, x1: Omni 12, Veo Lite 5, Fast 10, Quality 100.

  A finished clip first appears as `<img alt="Generated video thumbnail">` and becomes a `<video>` only when hovered. The thumbnail URL is **not** the video URL: the two share a long `flow.google.com/asb/…` prefix, so compare them in full. While the clip renders, the thumbnail URL serves a 288×512 JPEG. `_wait_for_new_video` therefore scrolls the virtualized grid to the top (new tiles land there), hovers the new thumbnail to get the real `<video>` src, and `_download_video` refuses anything that isn't an MP4 (`ftyp` box). Watch the Omni timing: renders take ~45–180 s.
  The finished MP4 is 720×1280 with an audio track, fetched over the cookie jar.
- **Cinematic pipelines are two-phase.** The spec is `CINEMATIC_FORMAT.md` (`CLAUDE_FORMAT.md` is the flat image-pack spec; check which one a prompt file follows). `prompts_parser.classify_kind` tags each block `asset` / `image` (act keyframe) / `motion`. `extract_candidates(include_motion=False)` drops motion by default, and `is_cinematic()` / `extract_storyboard()` are the film-aware entry points. A pipeline whose prompts include any `motion` row gets `cinematic = True` and runs `phase = 'boards'` first: assets plus keyframes as stills, which are free. `_maybe_start_clips` then moves it to `'clips'` only if at least one motion prompt was approved at prompt review **and** at least one board rendered. It animates each act's approved keyframe image→video, falling back to text→video if the keyframe is missing. `LOTUS_CINEMATIC_AUTO_CLIPS=0` parks the pipeline in `clips` until a manual generate. Run `tests/test_cinematic_pairing.py` after touching this.
- **`flow_backfill.py`** pulls an *existing* Flow project down into `<projects_root>/<dest>/Frames/` and `Videos/` (`Frame<N>` / `Clip<N>` from config prefixes; the caption manifest is `.flow_backfill.json`). The grid is virtualized (~9 tiles in DOM). Stills expose `img[data-media-id]`, but video tiles carry no id until clicked. Always dry-run first: `python flow_backfill.py <flow-project-url> --dry-run`, then narrow with `--only image|video`, `--limit N`, `--dest`, `--re-enumerate`. Sizes that cost credits (4K video = 50/clip) need `--allow-credits`; never pass that flag without asking. The dashboard reaches it through `server.py` `/api/flow/{backfill,status,cancel,folders,assets}`.

## Persistent state (lives outside the repo)

| Path | Written by | Contents |
|---|---|---|
| `~/.lotus_auth/voiceprints.npz` | `auth.py` / `enroll.py` | numpy-saved speaker embeddings per user |
| `~/.lotus_auth/config.json` | `auth.py` | enrollment metadata (role, timestamp) |
| `~/.lotus_auth/chrome_cdp_profile/` | Chrome itself (via `--user-data-dir`, launched by `lotus_preflight.py`) | Persistent Chrome profile — holds Google / Grok / Upwork login cookies indefinitely. The CDP-attached agents (`gemini_bot`, `grok_video`, `upwork_agent`) use whatever Chrome session is open on this profile |
| `~/.lotus_auth/gemini_api_key.txt` | user (manual) | one API key per line; `gemini_api.py` rotates round-robin, penalizes rate-limited keys |
| `~/.lotus_auth/anthropic_api_key.txt` | user (manual) | Claude API key read by `lotus_llm` (env `ANTHROPIC_API_KEY` wins); absent = Gemma-only. `llm_usage.json` beside it is the daily spend log |
| `~/.lotus_auth/history.db` | `lotus_history.py` | SQLite of pipeline runs + per-frame status |
| `~/.lotus_auth/prompts.db` | `lotus_prompts_db.py` | SQLite of parser-extracted prompts under review (pending/approved/rejected) — **separate from history.db on purpose** |
| `~/.lotus_auth/pipelines.db` | `lotus_pipelines_db.py` | SQLite metadata for the multi-pipeline registry (id, name, source_md, source_hash, stage, paused, cancelled). Snapshotted from `_pipeline_broadcast`; non-terminal rows rehydrated on agent boot |
| `~/.lotus_child_config.json` | `setup-child.py`, `lotus-child.py` | Per-machine child config (port, agents to host, mother's Ollama URL) |
| `~/.lotus_auth/recordings/` | `lotus_recorder.py` | rotated WAV files (every `ROTATE_SECONDS`) |
| `~/.lotus_auth/token.txt` | dashboard auth | token consumed by `test_pipeline_e2e.py` |
| `~/.lotus_config.json` | `lotus_config.py` | Nested blocks, not flat keys: `image.*` (projects root, brand, `pipeline`, `gemini_model`, `thinking_level`, frame prefix/ext), `video.*` (`pipeline`, `default_aspect`, `default_duration`, clip prefix/ext), `ollama.model`, `google.*` (`authuser`, `chrome_profile`). `image.pipeline` is flipped at runtime by the dashboard, so `cat` it rather than trusting a documented value |
| `~/.lotus_screenshots/` | `tools.py::tool_screenshot` | `screen_YYYYMMDD_HHMMSS.png` |
| `~/.lotus_notes.json` | `tools.py::tool_take_note` | list of `{title, content, created}` |

`~/.lotus_auth/` must survive across sessions — wiping forces re-enrollment and re-login of every Google service. `agent.py reset` is the only sanctioned way to clear it.

## Content-pipeline folder layout (locked 2026-04-18)

`lotus_config.py` owns this. Frame numbering is inferred from the filesystem so a restart mid-run resumes where it left off.

```
<projects_root>/                     default: ~/LotusAgent/Projects
└── <brand><MMDDYYYY>/               e.g. Techengine04182026
    ├── Post1/ ... Post5/            MULTI_FRAME_SECTIONS — FrameN.png inside
    ├── Reel/                        multi-frame
    ├── ReelCover.png                SINGLE_ITEM_SLOTS — file directly in parent
    ├── Story1.png ... Story3.png    single-item slots
    └── prompts.md                   Claude-generated NB2 prompts
```

## Tuning knobs (module constants, not env vars unless noted)

- `auth.py`: `SIMILARITY_THRESHOLD = 0.75`, `LOCKOUT_ATTEMPTS = 3`, `LOCKOUT_SECONDS = 60`, `ENROLLMENT_PHRASES` (5 fixed).
- `agent_phase1.py`: `MODEL = "gemma4:e4b"`, `WAKE_WORD = "lotus"`, `TTS_VOICE = "en-IN-PrabhatNeural"`.
- `agent.py`: `self.wake_word = "lotus"`, model `claude-sonnet-4-20250514`.
- `voice.py`: TTS voice options in `VoiceEngine.__init__` docstring.
- `gemini_api.py`: `LOTUS_GEMINI_IMAGE_MODEL` env var overrides default `gemini-nano-banana-3` (2K, ~$0.05/image; Ultra's monthly GCP credits apply first but the prepaid balance must stay above 0). Since 2026-12-24 the browser engines never fall through to the paid API; `api` falls back to `playwright`. Guarded by `tests/test_image_engine_choice.py`.
- `lotus_config.py`: `SINGLE_ITEM_SLOTS`, `MULTI_FRAME_SECTIONS`, `parent_format`.
- `lotus_recorder.py`: `ROTATE_SECONDS` for WAV rotation.

## Productization & cross-platform

LOTUS is being built to ship as a paid Mac+Windows desktop product (see `PRODUCTIZATION_PLAN.md`). That has two practical consequences for any code change:

- **Cross-platform-first.** New Python should branch on `sys.platform` rather than assume macOS. `lotus_preflight.py`, `setup-mother.py`, `setup-child.py` are the existing examples — Chrome discovery, port checks, launcher generation all switch by platform. Avoid hardcoded `/Applications/...` paths or `brew` invocations outside install scripts. macOS-only behaviors (AppleScript focus in `browser.py`, `afplay` for TTS) are isolated and known — extend the same isolation pattern when you need OS-specific code.
- **Distribution surfaces:**
  - `lotus-desktop/` — Electron LAN client. Builds via `npm run build:mac|win|linux` (electron-builder, NSIS for Windows, dmg for Mac, AppImage for Linux). App ID `com.lotusalgebra.lotus-agent`.
  - `packaging/` — PyInstaller specs for the **child worker** installer (`packaging/lotus-child.spec` is the cross-platform source of truth). Per-platform builds via `packaging/windows/build.bat` (WiX MSI) or `packaging/mac/build.sh` (pkgbuild + productbuild). **Cross-compilation isn't supported** — each platform's installer must be built on that platform.
  - **Unified `LOTUS Agent.app` (Mac, arm64)** — shipped 2026-05-04, completes Phase 1 of `PRODUCTIZATION_PLAN.md`. Build is **strictly two steps, in this order** (electron-builder copies from PyInstaller's output, so it fails if `dist/lotus-mother/` is missing):
    ```bash
    pyinstaller packaging/lotus-mother.spec --clean --noconfirm    # ~2 min, ~762 MB → dist/lotus-mother/
    cd lotus-desktop && npm run build:mac                          # ~3 min, ~1 GB → lotus-desktop/dist/mac-arm64/
    ```
    `lotus-desktop/main.js` spawns the bundled mother on launch, polls `:8766` until ready (60 s timeout), reads token from `~/.lotus_auth/token.txt`, opens the dashboard, and SIGTERMs the mother on `before-quit`. `mac.extendInfo.NSMicrophoneUsageDescription` gives the .app its own TCC entry — child Python inherits the mic grant, which is what eliminated the calibration-hang class of bugs. Currently ad-hoc signed (Gatekeeper warning + right-click → Open on first launch); switch to Developer ID + notarize for customer distribution. Whisper, tiktoken, and the ~5 GB Gemma weights are intentionally NOT bundled — user installs Ollama + Chrome separately. **The obsolete `typing` backport breaks PyInstaller** — if a `pip install` re-introduces it, `pip uninstall typing -y` before rebuilding. `bundledMother: true` in saved settings marks a local-mother install (vs. the LAN-client mode connecting to a remote mother).

## Source control

Repo: **github.com/lotusalgebra/agent** (first push 2026-05-05). Branch model:
- `main` — stable, customer-facing
- `dev` — active development; merge to `main` when stable
- `release-YYYY-MM-DD` — cut from `dev` after a successful PyInstaller + electron-builder build, named for the build date. The produced `.app` / `.dmg` traces back to that tag.

`.gitignore` excludes `venv/`, `node_modules/`, `dist/`, `build/`, `Projects/` and `uploads/` (private client content), `*.db`, `.lotus_auth/`, `*.npz`, `*token*.txt`, `*api_key*.txt`, `vendor/`, `reports/`, `recordings/`, `.lotus_screenshots/`. **Before adding any commit:** if you introduce code with a hardcoded `/Users/rasoindia/...` path or a credential, parameterise it (`os.path.expanduser`, env var, or `~/.lotus_auth/` lookup) — the .gitignore catches *currently known* leaks, not new files with absolute home paths.

`gh auth login && gh auth setup-git` is required for `git push` (https credentials wired through gh). Commit identity: `Somendra <somendra@lotusalgebra.com>`.

## macOS-specific gotchas

- **Accessibility permission** must be granted to Terminal (or whichever terminal app runs Python) before `pyautogui` click/type/hotkey work. System Settings → Privacy & Security → Accessibility.
- **Microphone permission** same path, under Microphone.
- `tool_open_app` uses `open -a <name>` — app names must match `.app` bundle names (e.g. `"Google Chrome"`, not `"chrome"`). The Windows-style `app_map` in `tools.py` doesn't apply on darwin.
- edge-tts audio plays via `afplay`. No sound → verify `afplay` works standalone on a test mp3 first.
- `enroll.py` opens the mic stream ONCE — do not refactor into a re-open loop (caused PortAudio segfaults on macOS, which is why this file exists alongside `auth.py::enroll`).
- `launch.bat` is Windows-only; ignore.

## Safety behavior already in place (don't remove)

- `tools.py::tool_run_command` blocks a hardcoded destructive-command list (`rm -rf /`, `mkfs`, `dd if=`, fork bomb, etc.), enforces 30 s timeout + 3000-char output cap. Extend the blocklist if you find gaps; don't weaken it.
- `pyautogui.FAILSAFE = True` set in `tools.py::_init_screen` and `browser.py` — slamming the mouse into a screen corner aborts automation. Preserve this.
- `lotus_preflight.ensure_crBrowser_patch` auto-reapplies the `Browser.setDownloadBehavior` `.catch(() => {})` wrapper if `pip install -U playwright` clobbers it. Playwright relocated this code across versions, so it patches **whichever file is present**: `server/chromium/crBrowser.js` (≤ 1.59, pretty-printed) and/or the minified `driver/package/lib/coreBundle.js` (1.60+). Idempotent (checks for a marker comment) — keep, otherwise CDP downloads fail after every Playwright upgrade.
- `gemini_bot._connect_cdp_with_retry` retries `connect_over_cdp` once after tearing down the Playwright instance, so transient CDP-attach failures don't kill a render burst.
- `lotus_recorder.py` is the engine; pair any recording with a visible REC indicator in the UI — never hide recording from the user.
- Conversation history in `agent.py` auto-trims to last 30 messages after reaching 40 to keep token usage bounded.

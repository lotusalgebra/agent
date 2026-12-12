# LOTUS Ads (`lotus-ads/`)

Brief in, platform-ready video ads out. One JSON brief fans out to every hook
variant × every format, rendered from a single React template, loudness-normalised
and QC'd, with a review page to sign off from.

```
brief.json ──► ingest ──► voice ──► timing ──► render ──► finish ──► out/<id>/
               (ffmpeg)   (TTS +    (scenes,   (Remotion,  (−14 LUFS, QC,
                trim +    whisper    captions,  one bundle, posters, manifest,
                30 fps)   timings)   copy lint) N×M jobs)   index.html)
```

## Run

The orchestrator is `../lotus_ads.py` (repo root, LOTUS venv); this folder is the Remotion
template + renderer. The dashboard's **Ads** tab drives it through `/api/ads/*` (`lotus_ads_api.py`).

```bash
cd lotus-ads && npm install && cd ..         # Remotion 4.0.544 (ships its own ffmpeg)
venv/bin/python lotus_ads.py "<projects_root>/bullet-train/Ads/kaze-pass.json"   # -> .../Ads/kaze-pass/
venv/bin/python lotus_ads.py lotus-ads/briefs/kaze-pass.json --variants speed --formats 9x16
venv/bin/python lotus_ads.py <brief> --dry-run      # props + copy lint only
venv/bin/python lotus_ads.py <brief> --safe-zones   # draw platform safe zones
cd lotus-ads && npm run studio                # live-edit the template in Remotion Studio
node lotus-ads/pipeline/export-otio.mjs lotus-ads/out/<id>/_raw/<name>.props.json   # layered .otio for Premiere/Resolve
```

Briefs for the dashboard live in a LOTUS project: `<projects_root>/<project>/Ads/<id>.json`.
Relative paths resolve against the brief's folder, then the project folder, then `lotus-ads/`,
so `"clip": "Videos/Clip3.mp4"` uses the project's own Flow clips. Output goes to
`<project>/Ads/<id>/` (served at `/projects/...`); briefs under `lotus-ads/` render to `lotus-ads/out/<id>/`.

## Formats

| Format | Size | Placements |
|---|---|---|
| 9x16 | 1080×1920 | TikTok, Reels/Stories, YouTube Shorts (text kept out of the platform UI zones) |
| 4x5 | 1080×1350 | Instagram/Facebook feed |
| 1x1 | 1080×1080 | Meta feed, right column, Marketplace |
| 16x9 | 1920×1080 | YouTube / Facebook in-stream, landing pages (split layout: copy left, footage panel right) |

## Brief

```jsonc
{
  "id": "kaze-pass",
  "brand": {"name": "...", "primary": "#0B5D52", "accent": "#FFD23F", "headlineFont": "Anton", "logo": null},
  "formats": ["9x16", "4x5", "1x1", "16x9"],
  "music": {"src": "assets/music/track.wav", "start": 18.8, "volume": 0.7},
  "voice": {"provider": "none"},          // gemini | elevenlabs | say | none
  "endCardSec": 3.0,
  "cta": {"headline": "...", "button": "...", "sub": "..."},
  "scenes": [                              // scene 1 carries the hook
    {"clip": "path.mp4", "in": 0.0, "dur": 2.2, "focusX": 0.5, "focusY": 0.5},
    {"clip": "path.mp4", "in": 0.0, "dur": 1.9, "text": "300 km/h. *Zero* traffic."}
  ],
  "variants": [                            // A/B hooks; may also override scenes_text, cta, voice
    {"id": "speed", "kicker": "7-day pass", "hook": "Tokyo to Kyoto in *2h 15m*"}
  ]
}
```

`*word*` marks emphasis (accent highlight). Paths are absolute, `~`-relative, or relative (see above).

## Templates

Set `"template"` in the brief. Each is a full look + motion language (`src/templates.ts`); the brief keeps its own brand colours.

| id | For | Look | End card |
|---|---|---|---|
| `bold` (default) | travel, apps, events | Anton, white-flash cuts, pop captions | pill CTA |
| `ecommerce` | sales, marketplaces, Shopify | Montserrat 900, whip-slide cuts, boxed captions, discount burst | price + MRP + code, confetti |
| `beverage` | soft drinks, juice, coffee | Bebas Neue, zoom-dissolves, rising bubbles | pill CTA + chips |
| `restaurant` | dine-in, cafés, bars | Playfair serif, slow dissolves, warm grade, steam | menu card |
| `jewellery` | gold, diamonds, bridal | Cinzel, gold gradient text, light-sweep cuts, sparkle | framed black-and-gold |
| `cloudkitchen` | delivery-only food brands | Poppins, sticker captions, slide cuts | app-style order card |
| `d2c` | skincare, fashion, D2C sites | Outfit, UGC pill captions, bokeh | stars + coupon |

Starter briefs: `templates/<id>.json` (dashboard: Ads → Templates → Use template). Optional `offer` block:
`{"item", "price", "mrp", "badge", "code", "rating", "reviews", "chips": [], "disclaimer", "fromScene"}`.
A scene takes `"clip"` (video + `"in"`), `"image"` (+ `"fit": "cover"` Ken Burns or `"contain"` for a cut-out PNG on the
studio backdrop) or neither (a media-free studio scene); `"big"` puts a large stat/price on the scene.
`"generate": "<prompt>"` makes the image once with LOTUS's own image engine (`image.pipeline`: Gemini in Chrome, Flow
or the API key) and caches it in `<brief dir>/<id>_assets/`; if every engine fails the scene falls back to the studio look.
`"motion"` picks the camera move on a photo (`push`, `pull`, `pan-left`, `pan-right`, `rise`, `tilt`; default cycles).

Motion graphics on top of every scene: per-template accent (`mg`: brand bars, liquid wave, drawn frame, gold rings, pop
dots, light orbs), count-up numbers on `big`, particles, film grain + vignette, and a text scrim on photos.
The starter briefs use Pixabay photos in `assets/stock/` (sources and licence in `assets/stock/SOURCES.json`).

## What each stage does

- **ingest**: trims each scene's range from the source, normalises it to H.264 30 fps with no audio, and caches the result by content hash. If a voiceover stretches a scene past the end of its clip, the in-point slides earlier.
- **voice**: one TTS call per line, cached. Gemini (`GEMINI_API_KEY` or the LOTUS key file) or ElevenLabs (`ELEVENLABS_API_KEY`); macOS `say` is the offline fallback. Local whisper (`ADFORGE_WHISPER_PY`) gives word timestamps, so captions land on the spoken word. A scene stretches to fit its line, and the music ducks under the voice.
- **timing**: captions are cut into cards of at most 3 words. A card never ends on a weak word ("for", "the"). Copy-fit lint warns when a line needs more than 3.6 words/s to read.
- **render**: `pipeline/render.mjs` bundles once and renders every job in sequence (`@remotion/renderer`, H.264 CRF 18, AAC).
- **finish**: a linear gain brings each ad to −14 LUFS, capped at −1.5 dBTP. QC checks size, duration, codecs and loudness. The stage also writes poster frames, `manifest.json` and `index.html`.

ffmpeg comes from the system PATH if installed, otherwise from the copy Remotion ships for the platform.

## Licensing note

Remotion is free for individuals and companies of up to 3 people; larger companies need a
Remotion company license (remotion.pro). Check this before shipping it inside the paid LOTUS app.

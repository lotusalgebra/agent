"""Build the client showcase page + copy its videos from the rendered manifests."""
import json, shutil, html
from pathlib import Path
S = Path(__file__).resolve().parent.parent / "out" / "showcase"  
ROOT = Path.home() / "Desktop/LOTUS Projects"
T = Path.home() / "LotusAgent/lotus-ads/templates"
ORDER = ["ecommerce", "beverage", "restaurant", "jewellery", "cloudkitchen", "d2c"]
items = []
for t in ORDER:
    meta = json.loads((T / f"{t}.json").read_text())
    m = json.loads((ROOT / f"ads-templates/Ads/{t}/manifest.json").read_text())
    items.append((t, meta, m, ROOT / f"ads-templates/Ads/{t}"))
items.append(("bold", {"_template": {"name": "Travel & apps", "bestFor": "Travel passes, apps, events", "look": "Built on the client's own video footage"},
              "brand": {"name": "Kaze Pass"}, "variants": [{"id": "speed", "hook": "Tokyo to Kyoto in 2h 15m"}, {"id": "skip", "hook": "Skip the airport in Japan"}]},
              json.loads((ROOT / "bullet-train/Ads/kaze-pass/manifest.json").read_text()), ROOT / "bullet-train/Ads/kaze-pass"))
(S / "media").mkdir(parents=True, exist_ok=True)
files, total = {}, 0
def take(src_dir, ad, key):
    global total
    for f in (ad["file"], ad["poster"]):
        dst = S / "media" / f
        if not dst.exists():
            shutil.copy2(src_dir / f, dst)
        files[f"media/{f}"] = str(dst)
        total += dst.stat().st_size
sections = []
for t, meta, m, d in items:
    ads = m["ads"]
    v0 = (meta.get("variants") or [{"id": "main"}])[0]["id"]
    v1 = (meta.get("variants") or [{}, {}])[1].get("id") if len(meta.get("variants") or []) > 1 else None
    pick = [a for a in ads if a["variant"] == v0 and a["format"] in ("9x16", "1x1", "16x9")]
    if v1:
        pick += [a for a in ads if a["variant"] == v1 and a["format"] == "9x16"]
    for a in pick:
        take(d, a, t)
    sections.append((t, meta, m, pick))
json.dump({"files": files, "bytes": total, "sections": [(t, [a["file"] for a in p]) for t, _, _, p in sections]}, open(S / "files.json", "w"))
print(len(files), "files", round(total / 1e6, 1), "MB")

# ---------------- page ----------------
E = html.escape
FMT = {"9x16": "9:16", "1x1": "1:1", "16x9": "16:9", "4x5": "4:5"}
def card(a, big=False):
    q = a["qc"]
    cls = {"9x16": "tall", "1x1": "sq", "16x9": "wide"}[a["format"]]
    return f'''<figure class="ad {cls}">
  <div class="frame"><video src="media/{E(a['file'])}" poster="media/{E(a['poster'])}" muted loop playsinline preload="none" controls></video></div>
  <figcaption><b>{FMT[a['format']]}</b> <span>{E(' · '.join(a['placements'][:2]))}</span><span class="spec">{q['duration']:.1f}s · {a['loudness']['lufs']:.1f} LUFS · {q['size_mb']} MB</span></figcaption>
</figure>'''
secs = []
for i, (t, meta, m, pick) in enumerate(sections):
    tm = meta["_template"]
    hooks = "".join(f"<li>{E(v.get('hook','').replace('*',''))}" + (f" <span class=\"move\">{E(v['_move'])}</span>" if v.get('_move') else "") + "</li>" for v in meta.get("variants", []))
    arch = f'<p class="arch"><span>Archetype</span> {E(tm["archetype"])}</p>' if tm.get("archetype") else ""
    tall = [a for a in pick if a["format"] == "9x16"]
    rest = [a for a in pick if a["format"] != "9x16"]
    secs.append(f'''<section class="industry" id="{t}">
  <header class="about">
    <p class="eyebrow">{E(tm['name'])}</p>
    <h2>{E(meta['brand']['name'])}</h2>
    <p class="for">{E(tm['bestFor'])}</p>
    <p class="look">{E(tm['look'])}</p>
    {arch}
    <p class="label">Hook variants (A/B)</p>
    <ol class="hooks">{hooks}</ol>
  </header>
  <div class="reel">
    <div class="talls">{''.join(card(a) for a in tall)}</div>
    <div class="others">{''.join(card(a) for a in rest)}</div>
  </div>
</section>''')
nav = "".join(f'<a href="#{t}">{E(meta["_template"]["name"])}</a>' for t, meta, _, _ in sections)
page = f'''<title>Lotus Algebra Ad Studio</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,500;12..96,800&family=Instrument+Sans:wght@400;600&family=JetBrains+Mono:wght@500&display=swap">
<style>
/* Layout: brand-white sheet; each industry is a row — brief notes left, the rendered ads right, tallest format first. */
:root {{
  --paper: #ffffff; --ink: #13214D; --crimson: #C8174A; --muted: #5b6482; --rule: #e3e6ef; --well: #f4f5f9;
  --display: "Bricolage Grotesque", "Helvetica Neue", Arial, sans-serif;
  --body: "Instrument Sans", "Helvetica Neue", Arial, sans-serif;
  --mono: "JetBrains Mono", ui-monospace, Menlo, monospace;
  color-scheme: light;
}}
body {{ background: var(--paper); color: var(--ink); font: 16px/1.55 var(--body); }}
.wrap {{ max-width: 1240px; margin: 0 auto; padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px)); }}
.hero {{ padding-block: 56px 28px; display: grid; gap: 18px; }}
.mark {{ font: 600 13px/1 var(--mono); letter-spacing: .14em; text-transform: uppercase; color: var(--crimson); }}
h1 {{ font: 800 clamp(40px, 7vw, 84px)/0.98 var(--display); letter-spacing: -0.03em; margin: 0; text-wrap: balance; max-width: 15ch; }}
h1 em {{ font-style: normal; color: var(--crimson); }}
.lede {{ font-size: 18px; max-width: 62ch; color: var(--muted); margin: 0; }}
.specs {{ display: flex; flex-wrap: wrap; gap: 8px; }}
.specs span {{ font: 500 12px/1 var(--mono); padding: 8px 10px; border: 1px solid var(--rule); border-radius: 6px; color: var(--ink); }}
nav.jump {{ position: sticky; top: env(safe-area-inset-top, 0px); z-index: 5; background: color-mix(in srgb, var(--paper) 92%, transparent); backdrop-filter: blur(8px); border-block: 1px solid var(--rule); }}
nav.jump .wrap {{ display: flex; gap: 6px; overflow-x: auto; padding-block: 10px; }}
nav.jump a {{ white-space: nowrap; font-weight: 600; font-size: 14px; color: var(--ink); text-decoration: none; padding: 6px 12px; border-radius: 999px; }}
nav.jump a:hover, nav.jump a:focus-visible {{ background: var(--well); outline: none; }}
.industry {{ display: grid; grid-template-columns: minmax(0, 300px) minmax(0, 1fr); gap: 40px; padding-block: 48px; border-bottom: 1px solid var(--rule); scroll-margin-top: 64px; }}
.eyebrow {{ font: 600 12px/1 var(--mono); letter-spacing: .14em; text-transform: uppercase; color: var(--crimson); margin: 0 0 10px; }}
.about h2 {{ font: 800 40px/1.02 var(--display); letter-spacing: -0.02em; margin: 0 0 12px; }}
.about .for {{ font-weight: 600; margin: 0 0 6px; }}
.about .look {{ color: var(--muted); margin: 0 0 22px; }}
.label {{ font: 500 11px/1 var(--mono); letter-spacing: .12em; text-transform: uppercase; color: var(--muted); margin: 0 0 8px; }}
.hooks {{ margin: 0; padding-left: 20px; display: grid; gap: 6px; }}
.move {{ font: 500 11px/1 var(--mono); letter-spacing: .06em; color: var(--crimson); border: 1px solid color-mix(in srgb, var(--crimson) 35%, transparent); padding: 3px 6px; border-radius: 4px; white-space: nowrap; }}
.arch {{ margin: 0 0 18px; font-weight: 600; }} .arch span {{ display: block; font: 500 11px/1 var(--mono); letter-spacing: .12em; text-transform: uppercase; color: var(--muted); margin-bottom: 6px; font-weight: 500; }}
.hooks li::marker {{ color: var(--crimson); font-weight: 700; }}
.reel {{ display: grid; gap: 16px; min-width: 0; }}
.talls {{ display: grid; grid-template-columns: repeat(2, minmax(0, 240px)); gap: 16px; }}
.others {{ display: grid; grid-template-columns: minmax(0, 260px) minmax(0, 1fr); gap: 16px; align-items: start; }}
.ad {{ margin: 0; display: grid; gap: 8px; min-width: 0; }}
.frame {{ background: #0b0f1d; border-radius: 14px; overflow: hidden; box-shadow: 0 1px 0 var(--rule), 0 14px 30px -18px rgba(19,33,77,.45); }}
.tall .frame {{ aspect-ratio: 9 / 16; }} .sq .frame {{ aspect-ratio: 1; }} .wide .frame {{ aspect-ratio: 16 / 9; }}
.frame video {{ display: block; width: 100%; height: 100%; object-fit: cover; max-width: 100%; }}
figcaption {{ font-size: 13px; display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: baseline; color: var(--muted); }}
figcaption b {{ color: var(--ink); }}
.spec {{ font: 500 11px/1.4 var(--mono); width: 100%; }}
footer {{ padding-block: 40px 64px; color: var(--muted); font-size: 14px; display: grid; gap: 6px; }}
footer b {{ color: var(--ink); }}
@media (max-width: 860px) {{ .industry {{ grid-template-columns: minmax(0, 1fr); gap: 22px; }} }}
@media (max-width: 520px) {{ .others {{ grid-template-columns: minmax(0, 1fr); }} .talls {{ grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }} }}
@media (prefers-reduced-motion: reduce) {{ * {{ scroll-behavior: auto !important; }} }}
</style>
<div class="wrap hero">
  <p class="mark">Lotus Algebra · Ad Studio</p>
  <h1>One brief. <em>Every</em> placement.</h1>
  <p class="lede">Sample ads for seven industries. Each one started as a single brief built on a proven ad archetype (problem-agitation, social proof, product demo, offer), with two hooks that use different opening moves for a real A/B test. Every brief renders automatically in every ad format, loudness-normalised and checked before delivery. Brands shown are samples; your product photos or footage drop straight in.</p>
  <div class="specs"><span>9:16 Reels · TikTok · Shorts</span><span>4:5 Feed</span><span>1:1 Feed · Marketplace</span><span>16:9 YouTube</span><span>−14 LUFS audio</span><span>Music + sound effects (unmute)</span><span>2 hooks per brief</span><span>Reviews · callouts · countdowns · before/after</span></div>
</div>
<nav class="jump" aria-label="Industries"><div class="wrap">{nav}</div></nav>
<main class="wrap">
{''.join(secs)}
</main>
<footer class="wrap">
  <span><b>How it works:</b> a brief lists the brand, offer, hooks and shots. The pipeline renders every hook × format, normalises audio to −14 LUFS and checks size, length and codecs before anything ships.</span>
  <span>Sample brands are fictional. Beverage and cloud-kitchen hero shots are AI-generated footage (Google Flow, Omni 1.1) animated from LOTUS keyframes; other photos: Pixabay (free commercial licence). Music and sound effects: Pixabay.</span>
</footer>
<script>
// Play on hover (desktop) and keep one video playing at a time.
const vids = [...document.querySelectorAll('video')];
vids.forEach(v => {{
  v.addEventListener('mouseenter', () => v.play().catch(() => {{}}));
  v.addEventListener('mouseleave', () => {{ if (v.muted) v.pause(); }});
  v.addEventListener('play', () => vids.forEach(o => {{ if (o !== v) o.pause(); }}));
}});
</script>
'''
(S / "index.html").write_text(page)
print("page written")

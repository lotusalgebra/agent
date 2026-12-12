# lotus-ads/tools (helpers saved 2026-11-01)

- `render_templates.sh`: re-render the 6 industry demo briefs in `LOTUS Projects/ads-templates/Ads/` (48 ads, ~25 min).
- `render_lotusalgebra.sh`: re-render the 4 Lotus Algebra IG briefs in `LOTUS Projects/lotusalgebra/Ads/` (16 ads, ~7 min).
- `stills.mjs`: `cp tools/stills.mjs pipeline/_stills.mjs && node pipeline/_stills.mjs <outdir> <props.json>...` renders 5 check frames per ad (props come from `python lotus_ads.py <brief> --dry-run --out <dir>`). Remove pipeline/_stills.mjs after.
- `build_showcase.py`: rebuilds the client showcase page + media into `out/showcase/` from the manifests; then make 720p web copies and republish the artifact https://claude.ai/artifact/PfJXmkaNiTV6WQnSNoDFC5 (same URL).

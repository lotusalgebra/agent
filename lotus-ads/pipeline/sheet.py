#!/usr/bin/env python3
"""Contact sheet of an ad at given times: sheet.py <video> <out.jpg> t1 t2 ...  (uses PIL from the LOTUS venv)."""
import subprocess, sys, tempfile
from pathlib import Path
from PIL import Image, ImageDraw
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from lotus_ads import FF, FF_ENV  # noqa: E402  (system ffmpeg or Remotion's copy)
vid, out, ts = sys.argv[1], sys.argv[2], sys.argv[3:]
tiles = []
with tempfile.TemporaryDirectory() as d:
    for t in ts:
        f = f"{d}/{t}.jpg"
        subprocess.run([FF, "-v", "quiet", "-y", "-ss", t, "-i", vid, "-frames:v", "1", "-vf", "scale=-2:480", f], check=True, env=FF_ENV)
        tiles.append((t, Image.open(f).copy()))
w, h = tiles[0][1].size
cols = min(6, len(tiles)); rows = (len(tiles) + cols - 1) // cols
sh = Image.new("RGB", (cols * w, rows * (h + 18)), "black"); dr = ImageDraw.Draw(sh)
for i, (t, im) in enumerate(tiles):
    x, y = (i % cols) * w, (i // cols) * (h + 18)
    sh.paste(im, (x, y + 18)); dr.text((x + 4, y + 3), f"{t}s", fill="yellow")
sh.save(out, quality=85)

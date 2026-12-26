"""Dashboard API for LOTUS Ads (lotus_ads.py). server.py hands /api/ads/* here.

    GET  /api/ads/briefs    every brief under <projects_root>/<project>/Ads/*.json, with
                            its last render (manifest + /projects/ URLs) if there is one
    GET  /api/ads/status    the render job (one at a time: a batch already uses most cores)
    POST /api/ads/render    {"brief": "<project>/Ads/<id>.json", "formats": [...]?, "variants": [...]?}
    POST /api/ads/cancel
    GET  /api/ads/templates the industry templates (lotus-ads/templates/*.json) + demo renders
    POST /api/ads/new       {"template": "jewellery", "project": "<folder>", "brand": "Name"?}
                            copies a starter brief into <project>/Ads/ (folder created if new)

server.py's own token gate runs before this, same as the rest of /api/.
Briefs must live inside the projects root: the path is resolved and refused if it
escapes, so a request can't point the renderer at an arbitrary file.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

from lotus_config import REPO_DIR

_JOB: dict = {
    "running": False, "brief": "", "id": "", "phase": "idle",  # idle|preparing|rendering|finishing|done|error|cancelled
    "total": 0, "rendered": 0, "current": "", "pct": 0, "last": "", "lint": [],
    "error": "", "out": "", "started_at": "", "finished_at": "", "cancel": False,
}
_LOCK = threading.Lock()


def _projects_root() -> Path:
    import lotus_config
    return Path(os.path.expanduser(lotus_config.load()["image"].get("projects_root", "~/LotusAgent/Projects")))


def _inside_root(rel: str) -> Path | None:
    root = _projects_root().resolve()
    p = (root / rel.lstrip("/")).resolve()
    return p if p.is_file() and root in p.parents else None


def _url(p: Path) -> str:
    return "/projects/" + p.resolve().relative_to(_projects_root().resolve()).as_posix()


def list_briefs() -> list[dict]:
    root = _projects_root()
    out = []
    for f in sorted(root.glob("*/Ads/*.json")):
        try:
            b = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(b, dict) or "id" not in b or "scenes" not in b:
            continue
        item = {
            "brief": f.relative_to(root).as_posix(), "id": b["id"], "project": f.parent.parent.name,
            "brand": (b.get("brand") or {}).get("name", ""), "template": b.get("template", "bold"),
            "variants": [v.get("id") for v in b.get("variants") or [{"id": "main"}]],
            "formats": b.get("formats", ["9x16", "1x1", "16x9"]),
            "scenes": len(b.get("scenes", [])), "mtime": f.stat().st_mtime, "render": None,
        }
        mf = f.parent / b["id"] / "manifest.json"
        if mf.is_file():
            try:
                m = json.loads(mf.read_text())
                for ad in m.get("ads", []):
                    ad["url"] = _url(mf.parent / ad["file"])
                    ad["poster_url"] = _url(mf.parent / ad["poster"])
                m["review_url"] = _url(mf.parent / "index.html")
                item["render"] = m
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        out.append(item)
    out.sort(key=lambda r: -r["mtime"])
    return out


_TEMPLATES_DIR = REPO_DIR / "lotus-ads" / "templates"
_DEMO_PROJECT = "ads-templates"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,79}")


def list_templates() -> list[dict]:
    root = _projects_root()
    out = []
    for f in sorted(_TEMPLATES_DIR.glob("*.json")):
        try:
            b = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        meta = b.get("_template") or {}
        item = {"id": f.stem, "name": meta.get("name", f.stem), "bestFor": meta.get("bestFor", ""),
                "look": meta.get("look", ""), "brand": b.get("brand", {}), "variants": len(b.get("variants") or [1]),
                "formats": b.get("formats", []), "demo": None}
        mf = root / _DEMO_PROJECT / "Ads" / f.stem / "manifest.json"
        if mf.is_file():
            try:
                ads = json.loads(mf.read_text()).get("ads", [])
                ad = next((a for a in ads if a["format"] == "9x16"), ads[0] if ads else None)
                if ad:
                    item["demo"] = {"url": _url(mf.parent / ad["file"]), "poster_url": _url(mf.parent / ad["poster"]),
                                    "review_url": _url(mf.parent / "index.html"), "count": len(ads)}
            except (OSError, json.JSONDecodeError, ValueError, KeyError, IndexError):
                pass
        out.append(item)
    return out


def new_brief(template: str, project: str, brand: str = "") -> dict:
    src = _TEMPLATES_DIR / f"{template}.json"
    if not re.fullmatch(r"[a-z0-9]+", template or "") or not src.is_file():
        return {"error": f"unknown template {template!r}"}
    project = (project or "").strip()
    if not _NAME.fullmatch(project) or ".." in project:
        return {"error": "project: letters, digits, space, - _ . only"}
    root = _projects_root().resolve()
    ads = (root / project / "Ads").resolve()
    if root not in ads.parents:
        return {"error": "project must be inside the projects root"}
    b = json.loads(src.read_text())
    b.pop("_template", None)
    if brand.strip():
        b["brand"]["name"] = brand.strip()[:60]
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", brand.strip().lower()).strip("-")[:40] or template
    ads.mkdir(parents=True, exist_ok=True)
    bid, n = base, 2
    while (ads / f"{bid}.json").exists():
        bid, n = f"{base}-{n}", n + 1
    b["id"] = bid
    (ads / f"{bid}.json").write_text(json.dumps(b, indent=1, ensure_ascii=False))
    return {"brief": (ads / f"{bid}.json").relative_to(root).as_posix(), "id": bid}


def start(brief_rel: str, formats=None, variants=None) -> dict:
    path = _inside_root(brief_rel)
    if not path:
        return {"error": "brief not found inside the projects root"}
    with _LOCK:
        if _JOB["running"]:
            return dict(_JOB, error="an ad render is already running")
        _JOB.update({"running": True, "brief": brief_rel, "id": "", "phase": "preparing", "total": 0,
                     "rendered": 0, "current": "", "pct": 0, "last": "", "lint": [], "error": "", "out": "",
                     "started_at": datetime.now().isoformat(timespec="seconds"), "finished_at": "",
                     "cancel": False})

    def on_event(e: dict) -> None:
        st = e.get("stage")
        if st == "progress":
            _JOB.update(phase="rendering", current=e["name"], pct=e["pct"])
            return
        _JOB["last"] = e.get("msg", "")
        if "total" in e:
            _JOB["total"] = e["total"]
        if "lint" in e:
            _JOB["lint"] = e["lint"]
        if "rendered" in e:
            _JOB["rendered"] += 1
        if st == "finish":
            _JOB["phase"] = "finishing"
        if "out" in e:
            _JOB["out"] = e["out"]

    def worker() -> None:
        import lotus_ads
        try:
            m = lotus_ads.run_brief(path, formats=formats or None, variants=variants or None,
                                    on_event=on_event, should_cancel=lambda: bool(_JOB["cancel"]))
            _JOB["id"] = m.get("brief", "")
            _JOB["phase"] = "done"
            if m.get("failed"):
                _JOB["error"] = f"failed: {', '.join(m['failed'])}"
        except lotus_ads.Cancelled:
            _JOB["phase"] = "cancelled"
        except Exception as e:  # noqa: BLE001 - surface any failure to the dashboard
            _JOB["phase"] = "error"
            _JOB["error"] = f"{type(e).__name__}: {e}"
        finally:
            _JOB["running"] = False
            _JOB["finished_at"] = datetime.now().isoformat(timespec="seconds")

    threading.Thread(target=worker, daemon=True, name="lotus-ads").start()
    return dict(_JOB)


def _reply(handler, code: int, obj) -> bool:
    body = json.dumps(obj).encode()
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)
    return True


def handle_http(handler, method: str) -> bool:
    """Serve /api/ads/*; returns False for any other path."""
    path = handler.path.split("?", 1)[0]
    if not path.startswith("/api/ads/"):
        return False
    try:
        if method == "GET" and path == "/api/ads/status":
            return _reply(handler, 200, dict(_JOB))
        if method == "GET" and path == "/api/ads/briefs":
            return _reply(handler, 200, {"briefs": list_briefs(), "job": dict(_JOB)})
        if method == "GET" and path == "/api/ads/templates":
            return _reply(handler, 200, {"templates": list_templates()})
        if method != "POST":
            return _reply(handler, 404, {"error": "not found"})
        n = int(handler.headers.get("Content-Length") or 0)
        body = json.loads(handler.rfile.read(n) or b"{}") if n else {}
        if path == "/api/ads/cancel":
            _JOB["cancel"] = True
            return _reply(handler, 200, dict(_JOB))
        if path == "/api/ads/new":
            r = new_brief(str(body.get("template") or ""), str(body.get("project") or ""), str(body.get("brand") or ""))
            return _reply(handler, 400 if r.get("error") else 201, r)
        if path == "/api/ads/render":
            job = start(str(body.get("brief") or ""), body.get("formats"), body.get("variants"))
            code = 409 if job.get("error") == "an ad render is already running" else 400 if job.get("error") else 202
            return _reply(handler, code, job)
        return _reply(handler, 404, {"error": "not found"})
    except Exception as e:  # noqa: BLE001
        return _reply(handler, 500, {"error": f"{type(e).__name__}: {e}"})

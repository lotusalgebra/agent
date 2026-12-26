"""Browser must never reach the paid API; API requests 2K and stops on no credits.
Run: python tests/test_image_engine_choice.py  (no network, no credits)"""
import os, sys, tempfile
from types import SimpleNamespace as NS
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from google import genai
import gemini_api
from agent_phase1 import _gen_image_chain

for engine in ("playwright", "human", "flow"):
    assert "api" not in _gen_image_chain(engine), engine
assert _gen_image_chain("api") == ["api", "playwright"]

calls = []
def client(fail):
    def generate_content(model, contents, config):
        calls.append((model, config.image_config))
        if fail:
            raise RuntimeError("402 RESOURCE_EXHAUSTED prepayment credits are depleted")
        part = NS(inline_data=NS(data=b"x" * 2000))
        return NS(candidates=[NS(content=NS(parts=[part]))])
    return lambda api_key: NS(models=NS(generate_content=generate_content))

import lotus_config
from pathlib import Path
gemini_api._COUNT_PATH = Path(tempfile.mkdtemp()) / "count.txt"
lotus_config.load = lambda: {"image": {"api_image_limit": 1}}
gemini_api._resolve_api_keys = lambda: ["test-key-000000000000"]
out = os.path.join(tempfile.mkdtemp(), "f.png")
genai.Client = client(fail=True)
assert gemini_api.create_image_and_download('{"aspect": "4:5"}', out) is None
assert len(calls) == 1, "retried a key with no credits"
genai.Client = client(fail=False)
assert gemini_api.create_image_and_download('{"aspect": "9:16"}', out) == out
model, cfg = calls[-1]
assert (model, cfg.image_size, cfg.aspect_ratio) == (gemini_api.MODEL, "2K", "9:16")
assert gemini_api.images_left() == 0
n = len(calls)
assert gemini_api.create_image_and_download("x", out) is None and len(calls) == n, "went over the limit"
print("OK")

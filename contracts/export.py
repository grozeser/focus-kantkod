import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.backend.api import create_app


def export():
    spec = create_app(ROOT, ROOT, "schema-only", mock=True).openapi()
    spec["servers"] = [{"url": "http://127.0.0.1:{port}", "variables": {"port": {"default": "8765"}}}]
    return yaml.safe_dump(spec, allow_unicode=True, sort_keys=False, width=100)


if __name__ == "__main__":
    (ROOT / "contracts" / "openapi.yaml").write_text(export(), encoding="utf-8", newline="\n")

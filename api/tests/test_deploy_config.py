"""The standalone deployment's wiring: web/pyproject.toml installs the API function's dependencies on Vercel, so its
pins must match api/requirements.txt, and vercel.json must send /api/* to the function before the app's fallback."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _pins(lines: list[str]) -> dict[str, str]:
    out = {}
    for line in lines:
        if m := re.match(r"^([A-Za-z0-9_.-]+)(\[[^\]]+\])?==([^\s;#]+)", line.strip()):
            out[m[1].lower()] = m[3]
    return out


def test_the_web_function_pins_match_the_api_requirements():
    project = tomllib.loads((REPO / "web" / "pyproject.toml").read_text(encoding="utf-8"))
    web = _pins(project["project"]["dependencies"])
    api = _pins((REPO / "api" / "requirements.txt").read_text(encoding="utf-8").splitlines())
    assert web == api
    sources = project["tool"]["uv"]["sources"]
    assert (REPO / "web" / sources["appcore"]["path"] / "pyproject.toml").is_file()
    assert (REPO / "web" / sources["safarnama"]["path"] / "pyproject.toml").is_file()


def test_vercel_sends_api_requests_to_the_function_before_the_app():
    cfg = json.loads((REPO / "web" / "vercel.json").read_text(encoding="utf-8"))
    sources = [r["source"] for r in cfg["rewrites"]]
    assert sources.index("/api/(.*)") < sources.index("/(.*)")
    assert "api/index.py" in cfg["functions"]
    assert (REPO / "web" / "api" / "index.py").is_file()

"""App state kept between runs: window, display options and recorded touches.

The plugin settings themselves live in config.json (see config.py); both
files are in ~/.config/palm-guard and are written automatically.
"""

from __future__ import annotations

import json
from pathlib import Path

from .config import CONFIG_DIR
from .engine import Touch

STATE_FILE = CONFIG_DIR / "state.json"


def load(path: Path = STATE_FILE) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(data: dict, path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    tmp.replace(path)


def touches_to_json(touches: list[Touch]) -> list[dict]:
    return [t.to_json() for t in touches if t.ended and t.samples]


def touches_from_json(items) -> list[Touch]:
    out = []
    for d in items or []:
        try:
            out.append(Touch.from_json(d))
        except (KeyError, TypeError, ValueError):
            continue  # skip anything malformed rather than failing to start
    return out

"""Entry point: `python -m seq [--config config.json]`."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from aiohttp import web

from .server import build_app

DEFAULTS = {
    "ma2": {"host": "127.0.0.1", "port": 30000, "user": "administrator", "password": "admin"},
    "web": {"host": "0.0.0.0", "port": 8765},
    "tracks": 4,
    "executor_scan": "1.1 Thru 1.100",
    "state_file": "state.json",
    "timecode_file": "timecode.json",
}


def load_config(path: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    if path.exists():
        user = json.loads(path.read_text(encoding="utf-8"))
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def main() -> None:
    ap = argparse.ArgumentParser(prog="seq", description="MA2 SideWing server")
    ap.add_argument("--config", type=Path, default=Path("config.json"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    cfg = load_config(args.config)
    print(f"MA2 step sequencer -> http://{cfg['web']['host']}:{cfg['web']['port']}/  (console {cfg['ma2']['host']}:{cfg['ma2']['port']})")
    web.run_app(build_app(cfg), host=cfg["web"]["host"], port=cfg["web"]["port"], print=None)


if __name__ == "__main__":
    main()

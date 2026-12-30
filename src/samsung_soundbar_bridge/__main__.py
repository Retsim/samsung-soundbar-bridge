"""CLI entry point: run the service, validate config or check container health."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

from . import __version__
from .config import ConfigError, load_config
from .mqtt import build_discovery_payloads
from .service import run_service


def configure_logging(level: str) -> None:
    numeric = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        stream=sys.stdout,
    )


def _healthcheck(path: str, max_age: float) -> int:
    heartbeat = Path(path)
    try:
        stamp = int(heartbeat.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        print("UNHEALTHY: heartbeat file missing or unreadable", file=sys.stderr)
        return 1
    age = time.time() - stamp
    if age > max_age:
        print(f"UNHEALTHY: heartbeat is {age:.0f}s old", file=sys.stderr)
        return 1
    print(f"OK: heartbeat {age:.0f}s old")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="samsung-soundbar-bridge", description=__doc__)
    parser.add_argument(
        "--config",
        default=os.environ.get("SSB_CONFIG", "/config/config.toml"),
        help="path to the TOML configuration (default: $SSB_CONFIG or /config/config.toml)",
    )
    parser.add_argument("--check-config", action="store_true", help="validate the configuration and exit")
    parser.add_argument(
        "--dump-discovery",
        action="store_true",
        help="print the Home Assistant MQTT discovery payloads as JSON and exit",
    )
    parser.add_argument(
        "--healthcheck",
        nargs="?",
        const="__from_config__",
        default=None,
        metavar="HEARTBEAT_FILE",
        help="check the service heartbeat file and exit (used by Docker HEALTHCHECK)",
    )
    parser.add_argument("--log-level", default=None, help="override app.log_level")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    if args.healthcheck is not None:
        if args.healthcheck == "__from_config__":
            try:
                cfg = load_config(args.config)
                path = cfg.app.healthcheck_file
            except ConfigError:
                path = "/tmp/samsung-soundbar-bridge.heartbeat"
        else:
            path = args.healthcheck
        return _healthcheck(path, max_age=30.0)

    try:
        config = load_config(args.config, allow_missing=not (args.check_config or args.dump_discovery))
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    log_level = args.log_level.upper() if args.log_level else config.app.log_level

    if args.check_config:
        print(f"Configuration OK ({config.app.node_id} / {config.bluetooth.mac or 'MAC auto'})")
        return 0

    if args.dump_discovery:
        payloads = [{"topic": topic, "payload": payload} for topic, payload in build_discovery_payloads(config)]
        print(json.dumps(payloads, ensure_ascii=False, indent=2))
        return 0

    configure_logging(log_level)
    try:
        asyncio.run(run_service(config))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

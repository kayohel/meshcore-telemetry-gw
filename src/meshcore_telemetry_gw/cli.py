"""Command line entry point."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from .companion import PollError, get_public_key, list_contacts
from .config import Config, ConfigError, load_config
from .poller import Poller
from .storage import InfluxWriter


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="meshcore-telemetry-gw",
        description="Poll telemetry from MeshCore nodes and store it in InfluxDB.",
    )
    parser.add_argument("-c", "--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--public-key", action="store_true",
                        help="print the companion's own public key and exit")
    parser.add_argument("--list-contacts", action="store_true",
                        help="print the companion's contacts and exit")
    parser.add_argument("--once", action="store_true", help="poll every node once and exit")
    parser.add_argument("--dry-run", action="store_true", help="do not write to InfluxDB")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return parser.parse_args()


async def _print_contacts(config: Config) -> None:
    for contact in await list_contacts(config.companion):
        print(f"{contact['public_key']}  {contact['adv_name']}")


def _poll(config: Config, once: bool, dry_run: bool) -> int:
    if not config.nodes:
        raise ConfigError("no [[nodes]] configured")
    if config.influx is None and not dry_run:
        raise ConfigError("[influxdb] is missing (or use --dry-run)")

    writer = None if dry_run else InfluxWriter(config.influx)
    try:
        poller = Poller(config, writer.write if writer else lambda points: None)
        if once:
            return 0 if asyncio.run(poller.run_once()) else 1
        asyncio.run(poller.run())
        return 0
    finally:
        if writer:
            writer.close()


def main() -> None:
    args = _parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not args.verbose:
        logging.getLogger("meshcore").setLevel(logging.WARNING)
    try:
        read_only = args.public_key or args.list_contacts or args.dry_run
        config = load_config(args.config, with_influx=not read_only)
        if args.public_key:
            print(asyncio.run(get_public_key(config.companion)))
            sys.exit(0)
        if args.list_contacts:
            asyncio.run(_print_contacts(config))
            sys.exit(0)
        sys.exit(_poll(config, args.once, args.dry_run))
    except (ConfigError, PollError) as exc:
        sys.exit(f"error: {exc}")
    except KeyboardInterrupt:
        sys.exit(130)

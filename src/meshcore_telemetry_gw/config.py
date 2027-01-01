"""Loading and validation of the TOML configuration."""

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Companion:
    host: str
    port: int


@dataclass(frozen=True)
class Influx:
    url: str
    org: str
    bucket: str
    token: str


@dataclass(frozen=True)
class Polling:
    attempts: int
    retry_delay: float
    min_timeout: float
    request_delay: float = 10


@dataclass(frozen=True)
class Node:
    name: str
    public_key: str
    interval: float
    password: str | None
    stats: bool = False


@dataclass(frozen=True)
class Config:
    companion: Companion
    influx: Influx | None
    polling: Polling
    nodes: list[Node]


def parse_duration(value: object) -> float:
    """Convert seconds (int/float) or a string such as "15m" to seconds."""
    seconds = 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
    elif isinstance(value, str):
        match = re.fullmatch(r"(\d+)\s*([smhd])", value.strip())
        if match:
            seconds = float(match[1]) * _UNITS[match[2]]
    if not 0 < seconds < float("inf"):
        raise ConfigError(f'invalid duration {value!r}, use e.g. "15m", "1h" or seconds')
    return seconds


def _require(table: dict, key: str, where: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where}: '{key}' is missing or not a string")
    return value


def _parse_node(raw: dict, default_interval: object) -> Node:
    name = _require(raw, "name", "[[nodes]]")
    where = f"node '{name}'"
    public_key = _require(raw, "public_key", where).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", public_key):
        raise ConfigError(f"{where}: public_key must be the full key (64 hex digits)")
    password = raw.get("password")
    if password is not None and not isinstance(password, str):
        raise ConfigError(f"{where}: password must be a string")
    stats = raw.get("stats", False)
    if not isinstance(stats, bool):
        raise ConfigError(f"{where}: stats must be true or false")
    interval = parse_duration(raw.get("interval", default_interval))
    return Node(name, public_key, interval, password, stats)


def load_config(path: Path, with_influx: bool = True) -> Config:
    """Load the config. Without with_influx, the [influxdb] table is ignored."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc

    companion = raw.get("companion", {})
    port = companion.get("port", 5000)
    if type(port) is not int or not 0 < port < 65536:
        raise ConfigError("[companion]: port must be a number from 1 to 65535")

    polling = raw.get("polling", {})
    attempts = polling.get("attempts", 3)
    if type(attempts) is not int or attempts < 1:
        raise ConfigError("[polling]: attempts must be a number of at least 1")

    nodes = [_parse_node(n, polling.get("interval", "1h")) for n in raw.get("nodes", [])]
    for attr in ("name", "public_key"):
        values = [getattr(n, attr) for n in nodes]
        if len(set(values)) != len(values):
            raise ConfigError(f"[[nodes]]: every {attr} must be unique")

    influx = None
    if with_influx and "influxdb" in raw:
        table = dict(raw["influxdb"])
        table["token"] = os.environ.get("INFLUXDB_TOKEN") or table.get("token")
        influx = Influx(**{k: _require(table, k, "[influxdb]") for k in ("url", "org", "bucket", "token")})

    return Config(
        companion=Companion(_require(companion, "host", "[companion]"), port),
        influx=influx,
        polling=Polling(
            attempts=attempts,
            retry_delay=parse_duration(polling.get("retry_delay", "30s")),
            min_timeout=parse_duration(polling.get("min_timeout", "15s")),
            request_delay=parse_duration(polling.get("request_delay", "10s")),
        ),
        nodes=nodes,
    )

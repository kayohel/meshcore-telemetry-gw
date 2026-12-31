"""Conversion of LPP readings to InfluxDB points, and writing them."""

from datetime import datetime

from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS
from urllib3 import Retry

from .config import Influx, Node

MEASUREMENT = "telemetry"


def _fields(reading: dict) -> dict[str, float]:
    """Flatten a reading, e.g. gps -> gps_latitude, gps_longitude, gps_altitude."""
    name = reading["type"].replace(" ", "_")
    value = reading["value"]
    if isinstance(value, dict):
        items = {f"{name}_{key}": v for key, v in value.items()}
    elif isinstance(value, (list, tuple)):
        items = {f"{name}_{i}": v for i, v in enumerate(value)}
    else:
        items = {name: value}
    # Always float: InfluxDB rejects a field whose type changes between writes.
    return {key: float(v) for key, v in items.items()}


def to_points(node: Node, readings: list[dict], time: datetime) -> list[Point]:
    """Build one point per LPP channel."""
    points: dict[int, Point] = {}
    for reading in readings:
        channel = reading["channel"]
        if channel not in points:
            points[channel] = (
                Point(MEASUREMENT)
                .tag("node", node.name)
                .tag("public_key", node.public_key[:12])
                .tag("channel", str(channel))
                .time(time)
            )
        for key, value in _fields(reading).items():
            points[channel].field(key, value)
    return list(points.values())


class InfluxWriter:
    def __init__(self, config: Influx):
        self._bucket = config.bucket
        # allowed_methods=None: also retry POST. Rewriting a point is harmless.
        retries = Retry(
            total=5, backoff_factor=2, status_forcelist=(429, 502, 503, 504), allowed_methods=None
        )
        self._client = InfluxDBClient(
            url=config.url, token=config.token, org=config.org, retries=retries
        )
        self._api = self._client.write_api(write_options=SYNCHRONOUS)

    def write(self, points: list[Point]) -> None:
        self._api.write(bucket=self._bucket, record=points)

    def close(self) -> None:
        self._client.close()

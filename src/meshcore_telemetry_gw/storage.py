"""Conversion of LPP readings to InfluxDB points, and writing them."""

from datetime import datetime

from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS
from urllib3 import Retry

from .config import Influx, Node

MEASUREMENT = "telemetry"

# Measurement -> field -> key in the status reply of the meshcore library.
# The fields are named as in the firmware's STATS_TYPE_RADIO and STATS_TYPE_PACKETS.
STATS = {
    "stats_radio": {
        "noise_floor": "noise_floor",
        "last_rssi": "last_rssi",
        "last_snr": "last_snr",
        "tx_air_secs": "airtime",
        "rx_air_secs": "rx_airtime",
    },
    "stats_packets": {
        "recv": "nb_recv",
        "sent": "nb_sent",
        "flood_tx": "sent_flood",
        "direct_tx": "sent_direct",
        "flood_rx": "recv_flood",
        "direct_rx": "recv_direct",
        "recv_errors": "recv_errors",
    },
}


def _point(measurement: str, node: Node, time: datetime) -> Point:
    return (
        Point(measurement)
        .tag("node", node.name)
        .tag("public_key", node.public_key[:12])
        .time(time)
    )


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
            points[channel] = _point(MEASUREMENT, node, time).tag("channel", str(channel))
        for key, value in _fields(reading).items():
            points[channel].field(key, value)
    return list(points.values())


def stats_to_points(node: Node, status: dict, time: datetime) -> list[Point]:
    """Build one point for the radio stats and one for the packet stats."""
    points = []
    for measurement, fields in STATS.items():
        point = _point(measurement, node, time)
        for field, key in fields.items():
            # recv_errors is None if the firmware is older than 1.12.
            if status[key] is not None:
                point.field(field, float(status[key]))
        points.append(point)
    return points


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

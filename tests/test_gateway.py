"""End-to-end tests against a fake TCP companion."""

import asyncio
import struct
from datetime import datetime, timezone
from pathlib import Path

import pytest

from meshcore_telemetry_gw.companion import get_public_key, list_contacts
from meshcore_telemetry_gw.config import (
    Companion, Config, ConfigError, Node, Polling, load_config, parse_duration,
)
from meshcore_telemetry_gw.poller import Poller
from meshcore_telemetry_gw.storage import to_points

KEY = "ab" * 32
OWN_KEY = "cd" * 32
# channel 1: 4.10 V; channel 2: 21.5 degC, 50 % humidity
LPP = bytes([1, 116, 0x01, 0x9A, 2, 103, 0x00, 0xD7, 2, 104, 100])
# The firmware's struct RepeaterStats
STATUS = struct.pack("<HHhhIIIIIIIIHhHHII", 4100, 0, -117, -90, 1000, 200, 30, 86400,
                     150, 50, 900, 100, 0, -26, 1, 2, 400, 7)


class FakeCompanion:
    """Speaks just enough of the companion protocol for one telemetry poll."""

    def __init__(self, ignore_requests=0, known=True, full=False, hash_mode=2, path_len=0,
                 status=STATUS):
        self.ignore_requests = ignore_requests
        self.known = known
        self.full = full
        self.hash_mode = hash_mode  # None: not supported
        self.path_len = path_len
        self.status = status  # None: no reply
        self.commands = []
        self.transmits = []  # times
        self.active = self.max_active = 0

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return Companion("127.0.0.1", self.server.sockets[0].getsockname()[1])

    async def __aexit__(self, *_):
        self.server.close()

    def _replies(self, cmd):
        contact = (b"\x03" + bytes.fromhex(KEY) + bytes([4, 0, self.path_len]) + bytes(64)
                   + b"Sensor".ljust(32, b"\0") + bytes(16))
        sent = b"\x06\x00TAG!" + (100).to_bytes(4, "little")
        match cmd[0]:
            case 1:
                return [b"\x05" + bytes(3) + bytes.fromhex(OWN_KEY) + bytes(22) + b"fake"]
            case 22:
                return [b"\x0d\x0a" + bytes(79) + bytes([self.hash_mode or 0])]
            case 4:
                return [b"\x02\x01\0\0\0", contact, b"\x04" + bytes(4)]
            case 30:
                return [contact if self.known else b"\x01\x02"]
            case 61:
                if self.hash_mode is None:
                    return [b"\x01\x01"]
                self.hash_mode = cmd[2]
                return [b"\x00"]
            case 13:
                self.path_len = 255
                return [b"\x00"]
            case 9:
                if self.full:
                    return [b"\x01\x03"]
                self.known = True
                return [b"\x00"]
            case 26:
                return [sent, b"\x85\x00" + cmd[1:7]]
            case 50:
                assert cmd[1:33] == bytes.fromhex(KEY)
                if cmd[33] == 1:
                    return [sent] + ([b"\x8c\x00TAG!" + self.status] if self.status else [])
                assert cmd[33] == 3
                if self.ignore_requests:
                    self.ignore_requests -= 1
                    return [sent]
                return [sent, b"\x8c\x00TAG!" + LPP]

    async def _serve(self, reader, writer):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            while True:
                header = await reader.readexactly(3)
                cmd = await reader.readexactly(int.from_bytes(header[1:], "little"))
                self.commands.append(cmd)
                if cmd[0] in (26, 50):
                    self.transmits.append(asyncio.get_running_loop().time())
                for reply in self._replies(cmd):
                    writer.write(b">" + len(reply).to_bytes(2, "little") + reply)
                    await writer.drain()
                    await asyncio.sleep(0.02)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.active -= 1
            writer.close()


def make_config(companion, *nodes):
    return Config(companion, None, Polling(attempts=2, retry_delay=0.05, min_timeout=0.3, request_delay=0.05),
                  list(nodes))


def poll_once(fake, node):
    written = []

    async def run():
        async with fake as companion:
            return await Poller(make_config(companion, node), written.extend).poll(node)

    return asyncio.run(run()), [p.to_line_protocol() for p in written]


def test_poll_writes_points():
    ok, lines = poll_once(FakeCompanion(), Node("s", KEY, 3600, None))
    assert ok
    assert lines[0].startswith("telemetry,channel=1,node=s,public_key=abababababab voltage=4.1 ")
    assert " humidity=50,temperature=21.5 " in lines[1]


def test_poll_retries_and_logs_in():
    fake = FakeCompanion(ignore_requests=1)
    ok, lines = poll_once(fake, Node("s", KEY, 3600, "secret"))
    assert ok and len(lines) == 2
    logins = [c for c in fake.commands if c[0] == 26]
    assert len(logins) == 1 and logins[0].endswith(b"secret")
    assert request_types(fake) == [3, 3]


def request_types(fake):
    return [c[33] for c in fake.commands if c[0] == 50]


def test_stats_are_off_by_default():
    fake = FakeCompanion()
    poll_once(fake, Node("s", KEY, 3600, None))
    assert request_types(fake) == [3]


def test_poll_writes_stats():
    fake = FakeCompanion()
    ok, lines = poll_once(fake, Node("s", KEY, 3600, None, stats=True))
    assert ok and len(lines) == 4
    assert request_types(fake) == [3, 1]
    assert lines[2].startswith(
        "stats_radio,node=s,public_key=abababababab "
        "last_rssi=-90,last_snr=-6.5,noise_floor=-117,rx_air_secs=400,tx_air_secs=30 ")
    assert lines[3].startswith(
        "stats_packets,node=s,public_key=abababababab direct_rx=100,direct_tx=50,"
        "flood_rx=900,flood_tx=150,recv=1000,recv_errors=7,sent=200 ")


def test_stats_from_old_firmware_have_no_recv_errors():
    fake = FakeCompanion(status=STATUS[:-4])
    ok, lines = poll_once(fake, Node("s", KEY, 3600, None, stats=True))
    assert ok and len(lines) == 4
    assert "recv_errors" not in lines[3]


def test_telemetry_is_kept_if_stats_fail():
    fake = FakeCompanion(status=None)
    ok, lines = poll_once(fake, Node("s", KEY, 3600, None, stats=True))
    assert not ok
    assert len(lines) == 2
    assert request_types(fake) == [3, 1, 1]  # only the stats are retried


def test_stats_are_skipped_if_telemetry_fails():
    fake = FakeCompanion(ignore_requests=2)
    ok, lines = poll_once(fake, Node("s", KEY, 3600, None, stats=True))
    assert not ok and not lines
    assert request_types(fake) == [3, 3]


def test_request_delay_applies_to_all_transmits():
    fake = FakeCompanion(ignore_requests=1)  # includes a retry
    nodes = [Node("a", KEY, 3600, "secret", stats=True), Node("b", KEY, 3600, None)]
    delay = 1.2  # longer than a disconnect and a retry_delay

    async def run():
        async with fake as companion:
            polling = Polling(attempts=2, retry_delay=0.05, min_timeout=0.3, request_delay=delay)
            poller = Poller(Config(companion, None, polling, nodes), lambda p: None)
            return await asyncio.gather(*(poller.poll(n) for n in nodes))

    assert asyncio.run(run()) == [True, True]
    times = fake.transmits
    assert len(times) == 5  # login, 2x telemetry, 1 retry, stats
    assert all(later - earlier >= delay for earlier, later in zip(times, times[1:]))


def test_no_delay_if_nothing_was_transmitted():
    async def run():
        async with FakeCompanion(known=False, full=True) as companion:
            node = Node("s", KEY, 3600, None)
            polling = Polling(attempts=2, retry_delay=0.05, min_timeout=0.3, request_delay=60)
            async with asyncio.timeout(10):
                return await Poller(Config(companion, None, polling, [node]), lambda p: None).poll(node)

    assert asyncio.run(run()) is False


def test_poll_adds_missing_contact():
    fake = FakeCompanion(known=False)
    name = "ü" * 20  # 40 bytes, longer than the name field
    ok, lines = poll_once(fake, Node(name, KEY, 3600, None))
    assert ok and len(lines) == 2
    [add] = [c for c in fake.commands if c[0] == 9]
    assert add[1:33].hex() == KEY
    assert add[35] == 255  # flood
    assert add[100:132] == ("ü" * 15).encode().ljust(32, b"\0")
    assert len(add) in (144, 148)  # with or without lastmod


def test_poll_fails_if_contact_cannot_be_added():
    fake = FakeCompanion(known=False, full=True)
    ok, lines = poll_once(fake, Node("s", KEY, 3600, None))
    assert not ok and not lines
    assert not any(c[0] == 50 for c in fake.commands)


def test_poll_switches_to_3_byte_hashes():
    fake = FakeCompanion(hash_mode=0, path_len=2)  # route: 2 hops, 1-byte hashes
    ok, _ = poll_once(fake, Node("s", KEY, 3600, None))
    assert ok
    assert fake.hash_mode == 2
    assert fake.path_len == 255
    codes = [c[0] for c in fake.commands]
    assert max(codes.index(61), codes.index(13)) < codes.index(50)


@pytest.mark.parametrize("path_len", [0, 255, 2 << 6 | 2])
def test_poll_keeps_suitable_routes(path_len):
    fake = FakeCompanion(path_len=path_len)
    ok, _ = poll_once(fake, Node("s", KEY, 3600, None))
    assert ok
    assert not {61, 13} & {c[0] for c in fake.commands}


def test_poll_never_falls_back_to_short_hashes():
    fake = FakeCompanion(hash_mode=None)
    ok, _ = poll_once(fake, Node("s", KEY, 3600, None))
    assert not ok
    assert not any(c[0] == 50 for c in fake.commands)


def test_unreachable_companion_is_not_fatal():
    node = Node("s", KEY, 3600, None)
    config = make_config(Companion("127.0.0.1", 1), node)
    assert asyncio.run(Poller(config, lambda p: None).run_once()) is False


def test_nodes_use_their_own_interval_without_overlap():
    fake = FakeCompanion()
    counts = {"fast": 0, "slow": 0}

    def write(points):
        line = points[0].to_line_protocol()
        counts["fast" if "node=fast" in line else "slow"] += 1

    async def run():
        async with fake as companion:
            config = make_config(companion, Node("fast", KEY, 0.5, None), Node("slow", KEY, 60, None))
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(3.5):
                    await Poller(config, write).run()

    asyncio.run(run())
    assert counts["slow"] == 1
    assert counts["fast"] >= 3
    assert fake.max_active == 1


def test_get_public_key():
    async def run():
        async with FakeCompanion() as companion:
            return await get_public_key(companion)

    assert asyncio.run(run()) == OWN_KEY


def test_list_contacts():
    async def run():
        async with FakeCompanion() as companion:
            return await list_contacts(companion)

    contacts = asyncio.run(run())
    assert [(c["public_key"], c["adv_name"]) for c in contacts] == [(KEY, "Sensor")]


def test_multi_value_reading_is_flattened():
    reading = {"channel": 1, "type": "gps", "value": {"latitude": 50.1, "longitude": 8, "altitude": 100}}
    [point] = to_points(Node("s", KEY, 1, None), [reading], datetime.now(timezone.utc))
    assert "gps_altitude=100,gps_latitude=50.1,gps_longitude=8 " in point.to_line_protocol()


def test_example_config(monkeypatch):
    monkeypatch.setenv("INFLUXDB_TOKEN", "from-env")
    config = load_config(Path(__file__).parents[1] / "config.example.toml")
    assert config.companion == Companion("192.168.1.50", 5000)
    assert config.influx.token == "from-env"
    assert [n.interval for n in config.nodes] == [3600, 900]
    assert [n.stats for n in config.nodes] == [False, True]
    assert config.polling.request_delay == 10


def test_stats_options(tmp_path):
    path = tmp_path / "config.toml"
    text = f'[companion]\nhost = "h"\n[[nodes]]\nname = "s"\npublic_key = "{KEY}"\n'
    path.write_text(text)
    config = load_config(path)
    assert config.polling.request_delay == 10 and config.nodes[0].stats is False
    path.write_text('[polling]\nrequest_delay = "2m"\n' + text + "stats = true\n")
    config = load_config(path)
    assert config.polling.request_delay == 120 and config.nodes[0].stats is True
    path.write_text(text + 'stats = "yes"\n')
    with pytest.raises(ConfigError, match="stats"):
        load_config(path)


def test_token_only_needed_for_writing(monkeypatch):
    monkeypatch.delenv("INFLUXDB_TOKEN", raising=False)
    path = Path(__file__).parents[1] / "config.example.toml"
    assert load_config(path, with_influx=False).influx is None
    with pytest.raises(ConfigError, match="token"):
        load_config(path)


@pytest.mark.parametrize("value", [0, -1, True, "", "1x", "0m", None, float("nan")])
def test_invalid_duration(value):
    with pytest.raises(ConfigError):
        parse_duration(value)

# MeshCore Telemetry Gateway

Polls telemetry from [MeshCore](https://meshcore.co.uk) nodes through a TCP companion and stores it in InfluxDB 2.x.

```
nodes  <--LoRa-->  TCP companion  <--TCP/IP-->  meshcore-telemetry-gw  -->  InfluxDB
```

One companion, any number of nodes, each with its own poll interval (default: 1 h).

## Setup

Requires Python 3.11+.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp config.example.toml config.toml    # then edit
```

All options are described in [config.example.toml](config.example.toml). The InfluxDB token can also be set as `INFLUXDB_TOKEN`.

A node only needs a name and its public key. If it is missing from the companion's contact list, the gateway adds it, because the firmware only sends requests to its contacts.

### Access to repeaters and sensors

These nodes only answer clients they know. There are two ways to give the companion access:

1. **Permission on the node (recommended):** run this command on the node's CLI, as admin:

   ```
   setperm <companion-public-key> 1
   ```

   `1` means read-only. No password is stored in the gateway, so leave `password` unset. Get the companion's key with `meshcore-telemetry-gw --public-key`.

2. **Password:** set `password` for the node in `config.toml`. The gateway then logs in at the start of each poll, which is one more radio request. The password is stored in plain text.

### Repeater stats

Set `stats = true` for a repeater to also fetch its radio and packet stats. This takes one extra radio request per poll. If the telemetry request fails, the stats are skipped for that poll.

Only repeaters are supported: sensors do not answer this request, and room servers reply in a slightly different format.

## Usage

```bash
.venv/bin/meshcore-telemetry-gw --public-key        # show the companion's own public key
.venv/bin/meshcore-telemetry-gw --list-contacts     # show the public keys of known nodes
.venv/bin/meshcore-telemetry-gw --once --dry-run    # test: poll once, only log the readings
.venv/bin/meshcore-telemetry-gw                     # run continuously
```

Use `-c FILE` for another config file and `-v` for debug output.

The gateway always uses 3-byte path hashes: it sets the companion to this mode, which persists, and resets routes stored with shorter hashes.

The gateway connects only while polling. In between, the companion is free for other clients, such as the phone app.

### Airtime

The gateway sends one radio request at a time and waits at least `request_delay` (default: 10 s) between the end of one request and the start of the next. This applies across all nodes and includes logins and retries.

A poll takes one request, plus one with `password` and one with `stats = true`. Choose intervals that leave enough time: 10 nodes with stats need 20 requests, so more than 3 minutes per round with the default delay, plus the time for the replies. If the intervals are too short, polls run late.

## Docker

```bash
docker build -t meshcore-telemetry-gw .
docker run -d --name meshcore-telemetry-gw --restart unless-stopped \
  -v "$PWD/config.toml:/config/config.toml:ro" meshcore-telemetry-gw
```

Create `config.toml` first. The container runs as UID 1000, which must be able to read the file; use `--user` for another UID. To pass the token from your environment, add `-e INFLUXDB_TOKEN`.

Options go at the end, e.g. for a test:

```bash
docker run --rm -v "$PWD/config.toml:/config/config.toml:ro" meshcore-telemetry-gw --once --dry-run
```

Inside the container, `localhost` is the container itself. If InfluxDB runs on the same host, use the host's IP address in `url`, or add `--network host` (Linux).

### Full stack with InfluxDB and Grafana

[docker-compose.yaml](docker-compose.yaml) runs the gateway together with InfluxDB 2.x and Grafana:

```bash
cp .env.example .env                  # then set the token and the passwords
cp config.example.toml config.toml    # then edit
docker compose up -d
```

In `config.toml`, set `url = "http://influxdb:8086"`. `org` and `bucket` must match `.env`. The token comes from `.env`.

- **Grafana:** <http://localhost:3000>, user `admin`. The InfluxDB data source and the dashboard *MeshCore telemetry* are already set up. The dashboard shows the latest readings and one chart per reading type. The *Repeater stats* section needs nodes with `stats = true`; it shows packet counters and airtime as rates, so it takes two polls until they appear. To change it permanently, edit [its JSON file](grafana/dashboards/meshcore-telemetry.json) or save a copy in Grafana.
- **InfluxDB:** <http://localhost:8086>, user `admin`, reachable from this machine only.

The InfluxDB settings and the Grafana password in `.env` are applied on the first start only. Changing them later does not change existing data. The data is kept in Docker volumes; `docker compose down -v` deletes it.

To run a single command: `docker compose run --rm --no-deps gateway --list-contacts`

## Data

Measurement `telemetry`, one point per LPP channel:

- **Tags:** `node`, `public_key` (first 12 digits), `channel`
- **Fields:** named by LPP type, e.g. `voltage`, `temperature`, `humidity`, `gps_latitude`

With `stats = true`, one point each in two more measurements, with the tags `node` and `public_key`:

- **`stats_radio`:** `noise_floor` (dBm), `last_rssi` (dBm), `last_snr` (dB), `tx_air_secs`, `rx_air_secs`
- **`stats_packets`:** `recv`, `sent`, `flood_tx`, `direct_tx`, `flood_rx`, `direct_rx`, `recv_errors` (firmware 1.12 or later)

The airtime and packet values are counters that restart at 0 when the repeater reboots.

If a node does not reply, or InfluxDB stays unreachable after several retries, that reading is logged as failed and skipped.

## Tests

```bash
.venv/bin/pytest
```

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

2. **Password:** set `password` for the node in `config.toml`. The gateway then logs in before each request. The password is stored in plain text.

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

## Data

Measurement `telemetry`, one point per LPP channel:

- **Tags:** `node`, `public_key` (first 12 digits), `channel`
- **Fields:** named by LPP type, e.g. `voltage`, `temperature`, `humidity`, `gps_latitude`

If a node does not reply, or InfluxDB stays unreachable after several retries, that reading is logged as failed and skipped.

## Tests

```bash
.venv/bin/pytest
```

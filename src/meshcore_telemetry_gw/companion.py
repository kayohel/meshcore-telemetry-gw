"""Access to the MeshCore TCP companion."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from meshcore import EventType, MeshCore
from meshcore.packets import AdvType

from .config import Companion, Node

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 20
# The companion serves one client: let it notice the close before reconnecting.
DISCONNECT_PAUSE = 0.5
ERR_NOT_FOUND = 2
MAX_NAME_BYTES = 31
PATH_HASH_MODE = 2  # hash size is mode + 1, so 3 bytes per hop


class PollError(Exception):
    """A poll failed; trying again may help."""


@asynccontextmanager
async def connect(companion: Companion) -> AsyncIterator[MeshCore]:
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            mc = await MeshCore.create_tcp(companion.host, companion.port)
    except (OSError, TimeoutError) as exc:
        raise PollError(f"cannot connect to companion: {exc or 'timeout'}") from exc
    if mc is None:
        raise PollError("companion accepted the connection but does not answer")
    try:
        yield mc
    finally:
        await mc.disconnect()
        await asyncio.sleep(DISCONNECT_PAUSE)


async def _ensure_path_hash_mode(mc: MeshCore) -> None:
    """Make the companion send with 3-byte path hashes (a persistent setting)."""
    if await mc.commands.get_path_hash_mode() == PATH_HASH_MODE:
        return
    result = await mc.commands.set_path_hash_mode(PATH_HASH_MODE)
    if result.type == EventType.ERROR:
        raise PollError(f"companion refuses 3-byte path hashes: {result.payload}")
    log.info("companion switched to 3-byte path hashes")


async def _ensure_contact(mc: MeshCore, node: Node) -> None:
    """Prepare the node's entry in the companion's contacts.

    Adds a missing node, and forgets a route that has shorter path hashes.

    The firmware only sends requests to nodes in its contact list. This talks
    to the companion only, so it costs no airtime.
    """
    contact = await mc.commands.get_contact_by_key(bytes.fromhex(node.public_key))
    if contact.type != EventType.ERROR:
        # A stored route keeps its own hash size. Without hops there are no hashes.
        if (contact.payload["out_path_len"] > 0
                and contact.payload["out_path_hash_mode"] != PATH_HASH_MODE):
            result = await mc.commands.reset_path(node.public_key)
            if result.type == EventType.ERROR:
                raise PollError(f"cannot reset the route: {result.payload}")
            log.info("%s: route with short path hashes dropped", node.name)
        return
    if contact.payload.get("error_code") != ERR_NOT_FOUND:
        raise PollError(f"companion error: {contact.payload}")

    result = await mc.commands.add_contact({
        "public_key": node.public_key,
        "adv_name": node.name.encode()[:MAX_NAME_BYTES].decode(errors="ignore"),
        # Real type, name and position are updated by the node's next advert.
        "type": AdvType.REPEATER.value,
        "flags": 0,
        "out_path": "",
        "out_path_len": -1,  # no known path: flood
        "out_path_hash_mode": -1,
        "last_advert": 0,
        "adv_lat": 0,
        "adv_lon": 0,
    })
    if result.type == EventType.ERROR:
        raise PollError(f"cannot add node to the companion's contacts: {result.payload}")
    log.info("%s: added to the companion's contacts", node.name)


async def prepare(mc: MeshCore, node: Node) -> None:
    """Get the companion ready for a request to the node. Transmits nothing."""
    await _ensure_path_hash_mode(mc)
    await _ensure_contact(mc, node)


# Each function below transmits exactly one request: the poller spaces them out.


async def login(mc: MeshCore, node: Node, min_timeout: float) -> None:
    """Log in to a node. The node remembers this for later connections."""
    result = await mc.commands.send_login_sync(
        node.public_key, node.password, min_timeout=min_timeout
    )
    if result is None:
        raise PollError("login failed (wrong password or no reply)")


async def request_telemetry(mc: MeshCore, node: Node, min_timeout: float) -> list[dict]:
    """Request telemetry from a node and return the decoded LPP readings."""
    readings = await mc.commands.req_telemetry_sync(node.public_key, min_timeout=min_timeout)
    if readings is None:
        raise PollError("no telemetry reply (out of range or access denied)")
    return readings


async def request_stats(mc: MeshCore, node: Node, min_timeout: float) -> dict:
    """Request the radio and packet stats from a repeater.

    STATS_TYPE_RADIO and STATS_TYPE_PACKETS only exist on the companion and
    serial interfaces. Over the air, one status reply contains both.
    """
    status = await mc.commands.req_status_sync(node.public_key, min_timeout=min_timeout)
    if status is None:
        raise PollError("no stats reply (out of range, access denied or not a repeater)")
    return status


async def get_public_key(companion: Companion) -> str:
    """Return the companion's own public key."""
    async with connect(companion) as mc:
        return mc.self_info["public_key"]


async def list_contacts(companion: Companion) -> list[dict]:
    async with connect(companion) as mc:
        result = await mc.commands.get_contacts()
        if result.type == EventType.ERROR:
            raise PollError(f"cannot read contacts: {result.payload}")
        return sorted(result.payload.values(), key=lambda c: c["adv_name"].lower())

"""Scheduling of the node polls."""

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timezone

from influxdb_client import Point

from .companion import PollError, connect, request_telemetry
from .config import Config, Node
from .storage import to_points

log = logging.getLogger(__name__)


class Poller:
    def __init__(self, config: Config, write: Callable[[list[Point]], None]):
        self._config = config
        self._write = write
        # One companion, one radio: never run two requests at the same time.
        self._lock = asyncio.Lock()

    async def run(self) -> None:
        """Poll all nodes forever, each at its own interval."""
        async with asyncio.TaskGroup() as tasks:
            for node in self._config.nodes:
                tasks.create_task(self._poll_forever(node))

    async def run_once(self) -> bool:
        """Poll every node once. Returns True if all succeeded."""
        return all([await self.poll(node) for node in self._config.nodes])

    async def _poll_forever(self, node: Node) -> None:
        loop = asyncio.get_running_loop()
        due = loop.time()
        while True:
            await self.poll(node)
            # Keep a fixed cadence, but do not catch up on missed polls.
            due = max(due + node.interval, loop.time())
            await asyncio.sleep(due - loop.time())

    async def poll(self, node: Node) -> bool:
        """Poll and store one node. Errors are logged, never raised."""
        try:
            readings = await self._request(node)
            points = to_points(node, readings, datetime.now(timezone.utc))
            log.info("%s: %s", node.name, readings)
            if points:
                await asyncio.to_thread(self._write, points)
            return True
        except PollError as exc:
            log.error("%s: poll failed: %s", node.name, exc)
        except Exception:
            log.exception("%s: poll failed", node.name)
        return False

    async def _request(self, node: Node) -> list[dict]:
        polling = self._config.polling
        for attempt in range(1, polling.attempts + 1):
            try:
                # Connect per request: this survives companion reboots and
                # leaves the companion free for other clients in between.
                async with self._lock, connect(self._config.companion) as mc:
                    return await request_telemetry(mc, node, polling.min_timeout)
            except PollError as exc:
                if attempt == polling.attempts:
                    raise
                log.warning("%s: attempt %d/%d: %s", node.name, attempt, polling.attempts, exc)
            await asyncio.sleep(polling.retry_delay)
        raise AssertionError("unreachable")

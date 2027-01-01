"""Scheduling of the node polls."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import TypeVar

from influxdb_client import Point
from meshcore import MeshCore

from .companion import PollError, connect, login, prepare, request_stats, request_telemetry
from .config import Config, Node
from .storage import stats_to_points, to_points

log = logging.getLogger(__name__)

T = TypeVar("T")


class Poller:
    def __init__(self, config: Config, write: Callable[[list[Point]], None]):
        self._config = config
        self._write = write
        # One companion, one radio: never run two requests at the same time.
        self._lock = asyncio.Lock()
        self._next_transmit = 0.0  # event loop time, guarded by the lock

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
            if node.password is not None:
                await self._request(node, login)
            readings = await self._request(node, request_telemetry)
            log.info("%s: %s", node.name, readings)
            # Store right away: the telemetry is kept even if the stats fail.
            await self._store(to_points(node, readings, datetime.now(timezone.utc)))
            if node.stats:
                status = await self._request(node, request_stats)
                log.info("%s: stats: %s", node.name, status)
                await self._store(stats_to_points(node, status, datetime.now(timezone.utc)))
            return True
        except PollError as exc:
            log.error("%s: poll failed: %s", node.name, exc)
        except Exception:
            log.exception("%s: poll failed", node.name)
        return False

    async def _store(self, points: list[Point]) -> None:
        if points:
            await asyncio.to_thread(self._write, points)

    async def _request(
        self, node: Node, request: Callable[[MeshCore, Node, float], Awaitable[T]]
    ) -> T:
        polling = self._config.polling
        for attempt in range(1, polling.attempts + 1):
            try:
                return await self._transmit(node, request)
            except PollError as exc:
                if attempt == polling.attempts:
                    raise
                log.warning("%s: attempt %d/%d: %s", node.name, attempt, polling.attempts, exc)
            await asyncio.sleep(polling.retry_delay)
        raise AssertionError("unreachable")

    async def _transmit(
        self, node: Node, request: Callable[[MeshCore, Node, float], Awaitable[T]]
    ) -> T:
        """Run one request, at least request_delay after the previous one ended.

        Everything the gateway sends by radio goes through here, for all nodes.
        """
        polling = self._config.polling
        loop = asyncio.get_running_loop()
        async with self._lock:
            await asyncio.sleep(max(0, self._next_transmit - loop.time()))
            # Connect per request: this survives companion reboots and
            # leaves the companion free for other clients in between.
            async with connect(self._config.companion) as mc:
                await prepare(mc, node)
                try:
                    return await request(mc, node, polling.min_timeout)
                finally:
                    self._next_transmit = loop.time() + polling.request_delay

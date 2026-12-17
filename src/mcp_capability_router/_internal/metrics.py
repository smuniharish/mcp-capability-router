"""Metric names and fault-tolerant metric emission."""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from refresh_engine import MetricMeasurement, MetricsSink

from .translation import redact_secrets

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

logger = logging.getLogger("mcp_capability_router")

OPERATIONS = "mcp_capability_router.operations"
OPERATION_DURATION = "mcp_capability_router.operation.duration"
QUEUE_WAIT = "mcp_capability_router.operation.queue_wait"
RETRIES = "mcp_capability_router.retries"
CIRCUIT_TRANSITIONS = "mcp_capability_router.circuit.transitions"

_DEADLINE: ContextVar[float | None] = ContextVar("metrics_deadline", default=None)


@contextmanager
def within_deadline(when: float | None) -> Generator[None]:
    """Prevent measurements from extending the operation's time budget."""
    token = _DEADLINE.set(when)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


async def increment(
    sink: MetricsSink | None, name: str, value: int, attributes: Mapping[str, str]
) -> None:
    """Add `value` to a counter; a failing sink never breaks an operation."""
    if sink is None:
        return
    try:
        async with asyncio.timeout_at(_DEADLINE.get()):
            await sink.increment(MetricMeasurement(name=name, value=value, attributes=attributes))
    except Exception as error:
        _log_failure(name, error)


async def observe(
    sink: MetricsSink | None, name: str, value: float, attributes: Mapping[str, str]
) -> None:
    """Record an observation; a failing sink never breaks an operation."""
    if sink is None:
        return
    try:
        async with asyncio.timeout_at(_DEADLINE.get()):
            await sink.observe(MetricMeasurement(name=name, value=value, attributes=attributes))
    except Exception as error:
        _log_failure(name, error)


def _log_failure(name: str, error: Exception) -> None:
    logger.error(
        "Metrics sink failed to record %s: %s",
        name,
        redact_secrets(str(error)) or type(error).__name__,
    )


class ServerScopedSink(MetricsSink):
    """Adds the `server_id` attribute to the refresh metrics of one server."""

    def __init__(self, sink: MetricsSink, server_id: str) -> None:
        """Wrap `sink` for the server `server_id`."""
        self._sink = sink
        self._server_id = server_id

    async def increment(self, measurement: MetricMeasurement[int], /) -> None:
        """Add a server label to the counter measurement."""
        await increment(
            self._sink,
            measurement.name,
            measurement.value,
            self._scoped(measurement.attributes),
        )

    async def observe(self, measurement: MetricMeasurement[float], /) -> None:
        """Add a server label to the observation measurement."""
        await observe(
            self._sink,
            measurement.name,
            measurement.value,
            self._scoped(measurement.attributes),
        )

    def _scoped(self, attributes: Mapping[str, str] | None) -> dict[str, str]:
        return {**(attributes or {}), "server_id": self._server_id}

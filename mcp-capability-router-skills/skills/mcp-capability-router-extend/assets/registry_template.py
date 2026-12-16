"""Application-owned registry template; replace the dictionary with async storage."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from mcp_capability_router import (
    Capability,
    CapabilityBatchRequest,
    CapabilityIdsRequest,
    CapabilityRegistry,
    CapabilityRequest,
    RegistryListRequest,
    ServerRequest,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


class TableRegistry(CapabilityRegistry):
    """A complete in-memory reference for the registry's observable behavior.

    The runtime passes a retrieval's server and type filters to `list`; back
    them with indexes in real storage, so that a filtered retrieval reads only
    the capabilities it can return.
    """

    def __init__(self) -> None:
        self._rows: dict[str, Capability] = {}

    async def upsert_many(self, request: CapabilityBatchRequest) -> None:
        self._rows.update((item.capability_id, item) for item in request.capabilities)

    async def remove(self, request: CapabilityRequest) -> None:
        self._rows.pop(request.capability_id, None)

    async def remove_server(self, request: ServerRequest) -> None:
        self._rows = {
            key: value for key, value in self._rows.items() if value.server_id != request.server_id
        }

    async def get(self, request: CapabilityRequest) -> Capability | None:
        return self._rows.get(request.capability_id)

    async def get_many(self, request: CapabilityIdsRequest) -> dict[str, Capability]:
        return {key: self._rows[key] for key in request.capability_ids if key in self._rows}

    async def list(self, request: RegistryListRequest | None = None) -> Sequence[Capability]:
        request = request if request is not None else RegistryListRequest()
        server_id, kind = request.server_id, request.type
        return [
            item
            for item in self._rows.values()
            if (server_id is None or item.server_id == server_id)
            and (kind is None or item.type is kind)
        ]


async def main() -> None:
    registry = TableRegistry()
    assert await registry.list() == []
    await registry.close()
    print("Registry ready.")


if __name__ == "__main__":
    asyncio.run(main())

"""Keep the capability index across restarts, with vectors in a Qdrant server.

By default `LoomRetriever` keeps its index in memory, so a restarted process
embeds every capability again. This example keeps RetrievalLoom records in
SQLite and vectors in a Qdrant server. After a restart, only the capabilities
that changed are embedded.

Two runtimes, one after the other, stand in for a process and its restart.

Requires an embedding model, named as described in retrieval_models.py, and
a Qdrant server:

    MCP_ROUTER_EXAMPLE_EMBEDDINGS=sentence-transformers:models/bge-m3
    MCP_ROUTER_EXAMPLE_QDRANT_URL=http://localhost:6333
"""

import asyncio
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

from common import billing_server, crm_server, docs_server
from qdrant_client import AsyncQdrantClient
from retrieval_models import load_embedder
from retrievalloom import Components, EngineResources
from retrievalloom.index.vector import QdrantVectorStore

from mcp_capability_router import (
    Embedder,
    EmbedDocumentsRequest,
    EmbedQueryRequest,
    LoomRetriever,
    LoomRetrieverConfig,
    MCPRuntime,
    RefreshPolicy,
    RegisterServerRequest,
    RetrieveRequest,
    RuntimeConfig,
)


class CountingEmbedder(Embedder):
    """Counts the texts that an embedder embeds."""

    def __init__(self, embedder: Embedder) -> None:
        self.embedder = embedder
        self.embedded = 0

    async def embed_documents(self, request: EmbedDocumentsRequest) -> Sequence[Sequence[float]]:
        self.embedded += len(request.texts)
        return await self.embedder.embed_documents(request)

    async def embed_query(self, request: EmbedQueryRequest) -> Sequence[float]:
        return await self.embedder.embed_query(request)


async def process(name: str, data_dir: Path, embedder: Embedder, store: QdrantVectorStore) -> None:
    counting = CountingEmbedder(embedder)
    retriever = LoomRetriever(
        LoomRetrieverConfig(
            embedder=counting,
            components=Components(vector_store=store),
            resources=EngineResources(data_dir=data_dir),
        )
    )
    async with MCPRuntime(RuntimeConfig(retriever=retriever)) as runtime:
        policy = RefreshPolicy(on_register=True)
        for server_id, server in (
            ("crm", crm_server()),
            ("billing", billing_server()),
            ("docs", docs_server()),
        ):
            await runtime.register(
                RegisterServerRequest(server_id=server_id, target=server, refresh=policy)
            )
        [match] = await runtime.retrieve(RetrieveRequest(query="refund an invoice", limit=1))
        print(f"{name}: best match {match.capability_id}")
        print(f"{name}: embedded {counting.embedded} capability texts")


async def main(data_dir: Path, embedder: Embedder, store: QdrantVectorStore) -> None:
    for name in ("first", "restarted"):
        await process(name, data_dir, embedder, store)


async def _run(data_dir: Path, embedder: Embedder, url: str) -> None:
    client = AsyncQdrantClient(url=url, timeout=10)
    prefix = f"mcp_router_example_{uuid4().hex}"
    store = QdrantVectorStore(client=client, collection_prefix=prefix)
    try:
        try:
            await main(data_dir, embedder, store)
        finally:
            await store.close()
            for collection in (await client.get_collections()).collections:
                if collection.name.startswith(f"{prefix}_"):
                    await client.delete_collection(collection.name)
    finally:
        await client.close()


if __name__ == "__main__":
    embedder = load_embedder()
    if embedder is None:
        raise SystemExit("set MCP_ROUTER_EXAMPLE_EMBEDDINGS to run this example")
    if not (url := os.environ.get("MCP_ROUTER_EXAMPLE_QDRANT_URL")):
        raise SystemExit("set MCP_ROUTER_EXAMPLE_QDRANT_URL to run this example")
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(_run(Path(directory), embedder, url))

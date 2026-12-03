"""Idempotent seeder ingesting docs-demo/ into PostgreSQL, ChromaDB, and CECG."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

if "/app" not in sys.path and Path("/app/app").is_dir():
    sys.path.insert(0, "/app")

from app.core.config import get_settings
from app.db.session import create_engine, create_session_factory
from app.llm.factory import create_embedding_client
from app.rag.ingestion.pipeline import DocumentIngestionService
from app.rag.vectorstore import ChromaVectorStore


async def seed_demo_documents(
    *,
    docs_dir: str = "/docs-demo",
    force_fake_embeddings: bool = False,
) -> list[dict[str, object]]:
    """Ingest all demo documents from docs-demo/ cleanly and idempotently."""
    settings = get_settings()
    engine = create_engine(settings.DATABASE_URL)
    session_factory = create_session_factory(engine)
    emb_client = create_embedding_client(settings, force_fake=force_fake_embeddings)
    vector_store = ChromaVectorStore(
        host=settings.CHROMA_HOST,
        port=settings.CHROMA_PORT,
        collection_name=settings.CHROMA_COLLECTION,
    )
    pipeline = DocumentIngestionService(
        embedding_client=emb_client,
        vector_store=vector_store,
        batch_size=settings.EMBEDDING_BATCH_SIZE,
    )

    summaries: list[dict[str, object]] = []
    try:
        async with session_factory() as session:
            results = await pipeline.ingest_directory(session, docs_dir)
            for res in results:
                summaries.append(
                    {
                        "title": res.document.title,
                        "source_path": res.document.source_path,
                        "skipped": res.skipped_unchanged,
                        "chunks": res.chunks_created,
                        "cache_hits": res.cache_hits,
                        "embeddings_computed": res.embeddings_computed,
                        "linked_entities": res.linked_entities,
                    }
                )
    finally:
        await emb_client.close()
        await engine.dispose()
    return summaries


def main() -> int:
    docs_path = "/docs-demo"
    if not Path(docs_path).is_dir():
        docs_path = str(Path(__file__).resolve().parents[2] / "docs-demo")
    results = asyncio.run(seed_demo_documents(docs_dir=docs_path))
    print(f"Seeded {len(results)} demo documents from {docs_path}:")
    total_computed = 0
    total_cached = 0
    for row in results:
        total_computed += int(row["embeddings_computed"])  # type: ignore[arg-type]
        total_cached += int(row["cache_hits"])  # type: ignore[arg-type]
        print(
            f"  - {row['title']}: chunks={row['chunks']}, computed={row['embeddings_computed']}, "
            f"cache_hits={row['cache_hits']}, skipped={row['skipped']}, links={len(row['linked_entities'])}"  # type: ignore[arg-type]
        )
    print(f"Totals: embeddings_computed={total_computed}, cache_hits={total_cached}, llm_calls=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())

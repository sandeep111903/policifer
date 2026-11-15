"""
retrieval_service.py

Modal FastAPI service providing vector and hybrid search over embedded chunks.

Endpoints:
  GET /search        Pure vector similarity search
  GET /search/hybrid Vector + full-text (BM25-style) hybrid (RRF fusion)
  GET /health

Deployment:
  uv run modal deploy src/policifer/retrieval_service.py

CLI test:
  uv run modal run src/policifer/retrieval_service.py --query "crc good and early warning"
"""

import json
import logging
import os
from typing import Optional

import modal
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")
log = logging.getLogger(__name__)

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMS = 1536

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "psycopg[binary]>=3.1.0",
        "openai>=1.14.0",
        "pydantic>=2.0.0",
        "fastapi[standard]>=0.110.0",
    )
)

app = modal.App("policifer-retrieval", image=image)


@app.cls(
    secrets=[
        modal.Secret.from_name("postgres-secret"),
        modal.Secret.from_name("openai-secret"),
    ],
    timeout=120,
)
class RetrievalService:

    @modal.enter()
    def setup(self):
        from openai import OpenAI
        self.db_url = os.environ["DATABASE_URL"]
        self.client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
        log.info("RetrievalService ready.")

    def _embed(self, query: str) -> list:
        resp = self.client.embeddings.create(
            model=EMBEDDING_MODEL, input=[query], dimensions=EMBEDDING_DIMS
        )
        return resp.data[0].embedding

    @modal.method()
    def search(self, query: str, limit: int = 10) -> list:
        """Pure vector similarity search using HNSW index."""
        import psycopg
        from psycopg.rows import dict_row

        qvec = self._embed(query)

        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            conn.execute("SET hnsw.ef_search = 100")
            rows = conn.execute(
                """
                SELECT
                    c.id::text                                  AS chunk_id,
                    c.document_id::text                        AS document_id,
                    c.section_path,
                    c.chunk_type,
                    c.page_start,
                    c.page_end,
                    c.body,
                    1 - (c.embedding <=> %s::vector)           AS similarity
                FROM chunks c
                WHERE c.embedding_status = 'READY'
                ORDER BY c.embedding <=> %s::vector
                LIMIT %s
                """,
                (json.dumps(qvec), json.dumps(qvec), limit),
            ).fetchall()

        return [
            {
                "rank": i + 1,
                "chunk_id": r["chunk_id"],
                "document_id": r["document_id"],
                "section_path": r["section_path"] or [],
                "chunk_type": r["chunk_type"],
                "page_start": r["page_start"],
                "page_end": r["page_end"],
                "body": r["body"],
                "similarity": float(r["similarity"]),
            }
            for i, r in enumerate(rows)
        ]

    @modal.method()
    def hybrid_search(self, query: str, limit: int = 10) -> list:
        """
        Hybrid: combine vector similarity + PostgreSQL full-text rank (Dutch).
        Uses RRF (Reciprocal Rank Fusion) with K=60 to merge the two result sets.
        """
        import psycopg
        from psycopg.rows import dict_row

        qvec = self._embed(query)
        K = 60
        pool = limit * 4

        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            conn.execute("SET hnsw.ef_search = 100")

            # Vector search
            vec_rows = conn.execute(
                """
                SELECT id::text
                FROM chunks
                WHERE embedding_status = 'READY'
                ORDER BY embedding <=> %s::vector
                LIMIT %s
                """,
                (json.dumps(qvec), pool),
            ).fetchall()
            vec_rank = {r["id"]: i for i, r in enumerate(vec_rows)}

            # Full-text search (Dutch)
            tsv_rows = conn.execute(
                """
                SELECT id::text
                FROM chunks
                WHERE embedding_status = 'READY'
                  AND content_tsv @@ plainto_tsquery('dutch', %s)
                ORDER BY ts_rank(content_tsv, plainto_tsquery('dutch', %s)) DESC
                LIMIT %s
                """,
                (query, query, pool),
            ).fetchall()
            tsv_rank = {r["id"]: i for i, r in enumerate(tsv_rows)}

            # RRF fusion
            all_ids = list(set(list(vec_rank.keys()) + list(tsv_rank.keys())))
            scores = {}
            for cid in all_ids:
                rrf = 0.0
                if cid in vec_rank:
                    rrf += 1.0 / (K + vec_rank[cid] + 1)
                if cid in tsv_rank:
                    rrf += 1.0 / (K + tsv_rank[cid] + 1)
                scores[cid] = rrf

            top_ids = sorted(scores, key=lambda x: -scores[x])[:limit]

            if not top_ids:
                return []

            rows = conn.execute(
                """
                SELECT id::text, document_id::text, section_path, chunk_type, body, page_start, page_end
                FROM chunks
                WHERE id = ANY(%s::uuid[])
                """,
                (top_ids,),
            ).fetchall()
            row_map = {r["id"]: r for r in rows}

        return [
            {
                "rank": i + 1,
                "chunk_id": cid,
                "document_id": row_map[cid]["document_id"],
                "section_path": row_map[cid]["section_path"] or [],
                "chunk_type": row_map[cid]["chunk_type"],
                "page_start": row_map[cid]["page_start"],
                "page_end": row_map[cid]["page_end"],
                "body": row_map[cid]["body"],
                "similarity": round(scores[cid], 6),
            }
            for i, cid in enumerate(top_ids)
            if cid in row_map
        ]


# ── FastAPI ────────────────────────────────────────────────────────────────────

web_app = FastAPI(title="Policifer Retrieval API", version="1.0.0")


@web_app.get("/health")
def health():
    return {"status": "ok", "service": "retrieval"}


class SearchBody(BaseModel):
    model_config = {"extra": "allow"}
    q: Optional[str] = None
    query: Optional[str] = None
    searchTerm: Optional[str] = None
    search: Optional[str] = None
    text: Optional[str] = None
    limit: Optional[int] = 10


@web_app.api_route("/search", methods=["GET", "POST"])
def vector_search(
    q: Optional[str] = Query(None, description="Search query"),
    query: Optional[str] = Query(None, description="Search query alias"),
    searchTerm: Optional[str] = Query(None, description="Search term alias"),
    limit: int = Query(10, ge=1, le=50),
    body: Optional[SearchBody] = None,
):
    """Pure vector similarity search."""
    search_q = (
        q
        or query
        or searchTerm
        or (body.q or body.query or body.searchTerm or body.search or body.text if body else None)
    )
    if not search_q or not search_q.strip():
        raise HTTPException(
            status_code=422,
            detail="Missing required search query. Provide 'q', 'query', or JSON body {'query': '...'}",
        )
    effective_limit = (body.limit if body and body.limit else limit) or 10
    try:
        svc = RetrievalService()
        return svc.search.remote(search_q.strip(), effective_limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@web_app.api_route("/search/hybrid", methods=["GET", "POST"])
def hybrid_search(
    q: Optional[str] = Query(None, description="Search query"),
    query: Optional[str] = Query(None, description="Search query alias"),
    searchTerm: Optional[str] = Query(None, description="Search term alias"),
    limit: int = Query(10, ge=1, le=50),
    body: Optional[SearchBody] = None,
):
    """Hybrid vector + full-text search using RRF fusion."""
    search_q = (
        q
        or query
        or searchTerm
        or (body.q or body.query or body.searchTerm or body.search or body.text if body else None)
    )
    if not search_q or not search_q.strip():
        raise HTTPException(
            status_code=422,
            detail="Missing required search query. Provide 'q', 'query', or JSON body {'query': '...'}",
        )
    effective_limit = (body.limit if body and body.limit else limit) or 10
    try:
        svc = RetrievalService()
        return svc.hybrid_search.remote(search_q.strip(), effective_limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.function(
    secrets=[
        modal.Secret.from_name("postgres-secret"),
        modal.Secret.from_name("openai-secret"),
    ],
)
@modal.asgi_app()
def fastapi_app():
    return web_app


@app.local_entrypoint()
def main(
    query: str = "crc good and early warning",
    limit: int = 10,
    hybrid: bool = False,
):
    """
    CLI test:
      uv run modal run src/policifer/retrieval_service.py --query "crc good and early warning"
    """
    svc = RetrievalService()
    print(f"\nQuery: {query!r}  limit={limit}  hybrid={hybrid}")
    if hybrid:
        results = svc.hybrid_search.remote(query, limit)
    else:
        results = svc.search.remote(query, limit)
    print(f"\nTop {len(results)} results:")
    for r in results:
        path = " > ".join(r["section_path"]) if r["section_path"] else "(no section)"
        print(f"  [{r['rank']}] sim={r['similarity']:.4f} | p{r['page_start']}-{r['page_end']} | {path}")
        snippet = r["body"][:250].replace("\n", " ")
        print(f"       {snippet!r}")
    print("\nDone.")

"""
chunking_and_embedding_service.py

Modal FastAPI service — Step 6 of the HyperCred ingestion pipeline.

Responsibilities:
  1. Read documents/sections/blocks from PostgreSQL.
  2. Build heading-aware narrative chunks (target 500 tokens, 60-token overlap carry).
  3. Add DIAGRAM chunks for ENRICHED figures (using VLM-generated summary).
  4. Embed all PENDING chunks in batches using OpenAI text-embedding-3-small (1536 dims).
  5. Build/rebuild HNSW index after bulk load.

Endpoints:
  POST /chunk    Chunk all blocks for a document/version
  POST /embed    Embed all PENDING chunks across all documents
  POST /index    Rebuild HNSW index
  GET  /status   Chunk + embedding counts
  GET  /search   Vector similarity search
  GET  /health   Health check

Deployment:
  uv run modal deploy src/policifer/chunking_and_embedding_service.py

CLI test (chunk + embed + index):
  uv run modal run src/policifer/chunking_and_embedding_service.py \
      --document-name "Policy_v1" --version "1.0"
"""

import json
import logging
import os

import modal
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")
log = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────────────────────

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMS = 1536
CHUNK_TARGET_TOKENS = 500
CHUNK_OVERLAP_TOKENS = 60
MIN_CHUNK_TOKENS = 20
CHUNKING_VERSION = "v1"
BATCH_SIZE = 256

# ── Image ──────────────────────────────────────────────────────────────────────

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "psycopg[binary]>=3.1.0",
        "pydantic>=2.0.0",
        "fastapi[standard]>=0.110.0",
        "tiktoken>=0.6.0",
        "openai>=1.14.0",
    )
)

app = modal.App("policifer-chunking-embedding", image=image)

# ── Pydantic Models ────────────────────────────────────────────────────────────


class ChunkDocumentRequest(BaseModel):
    document_name: str = Field(..., description="e.g. 'Policy_v1'")
    version: str = Field(..., description="e.g. '1.0'")


# ── Service ────────────────────────────────────────────────────────────────────


@app.cls(
    secrets=[
        modal.Secret.from_name("postgres-secret"),
        modal.Secret.from_name("openai-secret"),
    ],
    timeout=3600,
)
class ChunkingAndEmbeddingService:

    @modal.enter()
    def setup(self):
        import re
        import tiktoken
        from openai import OpenAI

        self.db_url = os.environ["DATABASE_URL"]
        self.tokenizer = tiktoken.get_encoding("cl100k_base")
        self.client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
        self._ws_re = re.compile(r"\s+")
        log.info(f"Ready. model={EMBEDDING_MODEL} dims={EMBEDDING_DIMS}")

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _tok(self, text: str) -> int:
        return len(self.tokenizer.encode(text or ""))

    def _norm(self, text: str) -> str:
        return self._ws_re.sub(" ", text or "").strip()

    # ── Chunking ───────────────────────────────────────────────────────────────

    @modal.method()
    def chunk_document(self, document_name: str, version: str) -> dict:
        """Build retrieval-ready chunks from blocks + enriched figures. Idempotent."""
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:

            # 1. Resolve ALL document rows for this name+version (one row per batch file)
            all_docs = conn.execute(
                """SELECT id FROM documents
                   WHERE document_name=%s AND version=%s
                   ORDER BY page_start""",
                (document_name, version),
            ).fetchall()
            if not all_docs:
                raise ValueError(f"Document '{document_name}' v{version} not found")

            all_doc_ids = [str(d["id"]) for d in all_docs]
            log.info(f"Found {len(all_doc_ids)} document batch rows for {document_name} v{version}")

            # Use first doc_id as the canonical owner for any top-level reference
            document_id = all_doc_ids[0]

            # 2. Idempotent wipe — all batch rows
            conn.execute(
                "DELETE FROM chunks WHERE document_id = ANY(%s::uuid[])",
                (all_doc_ids,),
            )
            conn.commit()

            chunk_index = 0
            narrative_chunks = 0

            # 3. Heading-aware sliding-window chunker — iterate all doc rows in page order
            for doc_id in all_doc_ids:
                sections = conn.execute(
                    "SELECT id, path, title FROM sections WHERE document_id=%s ORDER BY ordinal",
                    (doc_id,),
                ).fetchall()

                for sec in sections:
                    sid = str(sec["id"])
                    sec_path = sec["path"] or []
                    path_str = " > ".join(sec_path) if sec_path else (sec["title"] or "")
                    header = f"Section: {path_str}"

                    blocks = conn.execute(
                        """SELECT id, text_clean, page_number FROM blocks
                           WHERE section_id=%s AND is_retrieval_eligible=true
                             AND text_clean IS NOT NULL AND length(trim(text_clean))>0
                           ORDER BY reading_order""",
                        (sid,),
                    ).fetchall()

                    if not blocks:
                        continue

                    cur_texts: list[str] = []
                    cur_ids: list[str] = []
                    cur_tok = 0
                    page_s = blocks[0]["page_number"] or 1
                    seq = 0

                    def _flush(page_e: int, _doc_id=doc_id, _sid=sid,
                               _sec_path=sec_path, _header=header):
                        nonlocal chunk_index, seq, narrative_chunks
                        body = self._norm("\n".join(cur_texts))
                        tc = self._tok(body)
                        if tc < MIN_CHUNK_TOKENS:
                            return
                        content = f"{_header}\n\n{body}"
                        conn.execute(
                            """INSERT INTO chunks (
                                   document_id, section_id, chunk_type,
                                   chunk_index, seq_in_section, chunking_version,
                                   section_path, header, body, content,
                                   token_count, page_start, page_end,
                                   source_block_ids, source_figure_ids,
                                   embedding_status
                               ) VALUES (
                                   %s,%s,'NARRATIVE',
                                   %s,%s,%s,
                                   %s,%s,%s,%s,
                                   %s,%s,%s,
                                   %s,ARRAY[]::uuid[],
                                   'PENDING'
                               )""",
                            (_doc_id, _sid,
                             chunk_index, seq, CHUNKING_VERSION,
                             _sec_path, _header, body, content,
                             tc, page_s, page_e,
                             [str(b) for b in cur_ids]),
                        )
                        chunk_index += 1
                        seq += 1
                        narrative_chunks += 1

                    for b in blocks:
                        text = self._norm(b["text_clean"])
                        if not text:
                            continue
                        bt = self._tok(text)

                        if cur_tok + bt > CHUNK_TARGET_TOKENS and cur_texts:
                            _flush(b["page_number"] or page_s)
                            # Overlap carry: last N tokens from previous chunk
                            prev = self._norm(" ".join(cur_texts)).split()
                            carry: list[str] = []
                            carry_tok = 0
                            for w in reversed(prev):
                                wt = self._tok(w)
                                if carry_tok + wt > CHUNK_OVERLAP_TOKENS:
                                    break
                                carry.insert(0, w)
                                carry_tok += wt
                            cur_texts = [" ".join(carry)] if carry else []
                            cur_ids = []
                            cur_tok = self._tok(" ".join(cur_texts))
                            page_s = b["page_number"] or page_s

                        cur_texts.append(text)
                        cur_ids.append(str(b["id"]))
                        cur_tok += bt

                    if cur_texts:
                        _flush(blocks[-1]["page_number"] or page_s)

            conn.commit()

            # 4. DIAGRAM chunks for ENRICHED figures — across ALL doc rows
            diagram_chunks = 0
            figs = conn.execute(
                """SELECT f.id, f.document_id, f.section_id, f.page_number,
                          s.path AS section_path,
                          fa.summary, fa.annotation, fa.figure_category
                   FROM figures f
                   LEFT JOIN sections s ON f.section_id = s.id
                   JOIN figure_annotations fa ON f.id = fa.figure_id
                   WHERE f.document_id = ANY(%s::uuid[]) AND f.description_status='ENRICHED'""",
                (all_doc_ids,),
            ).fetchall()

            for fig in figs:
                fig_path = fig["section_path"] or []
                path_str = " > ".join(fig_path) if fig_path else "Document Root"
                cat = fig.get("figure_category") or "DIAGRAM"
                header = f"Section: {path_str} [{cat}]"
                body = fig["summary"] or ""
                if not body and fig["annotation"]:
                    ann = fig["annotation"]
                    body = ann.get("summary", str(ann)) if isinstance(ann, dict) else str(ann)
                body = self._norm(body)
                if self._tok(body) < MIN_CHUNK_TOKENS:
                    continue
                content = f"{header}\n\n{body}"
                conn.execute(
                    """INSERT INTO chunks (
                           document_id, section_id, chunk_type,
                           chunk_index, seq_in_section, chunking_version,
                           section_path, header, body, content,
                           token_count, page_start, page_end,
                           source_block_ids, source_figure_ids,
                           embedding_status
                       ) VALUES (
                           %s,%s,'DIAGRAM',
                           %s,0,%s,
                           %s,%s,%s,%s,
                           %s,%s,%s,
                           ARRAY[]::uuid[], ARRAY[%s::uuid],
                           'PENDING'
                       )""",
                    (str(fig["document_id"]),
                     str(fig["section_id"]) if fig["section_id"] else None,
                     chunk_index, CHUNKING_VERSION,
                     fig_path, header, body, content,
                     self._tok(content),
                     fig["page_number"] or 0, fig["page_number"] or 0,
                     str(fig["id"])),
                )
                chunk_index += 1
                diagram_chunks += 1

            conn.commit()
            log.info(
                f"Done: {narrative_chunks} narrative + {diagram_chunks} diagram = {chunk_index} total"
            )
            return {
                "narrative_chunks": narrative_chunks,
                "diagram_chunks": diagram_chunks,
                "total_chunks": chunk_index,
            }

    # ── Embedding ──────────────────────────────────────────────────────────────

    @modal.method()
    def embed_pending(self, batch_size: int = BATCH_SIZE) -> dict:
        """Embed all PENDING chunks. FOR UPDATE SKIP LOCKED for safe concurrency."""
        import psycopg
        from psycopg.rows import dict_row

        total_embedded = 0
        total_failed = 0

        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            while True:
                rows = conn.execute(
                    """SELECT id, content FROM chunks
                       WHERE embedding_status='PENDING'
                       ORDER BY created_at
                       LIMIT %s FOR UPDATE SKIP LOCKED""",
                    (batch_size,),
                ).fetchall()
                if not rows:
                    break

                try:
                    resp = self.client.embeddings.create(
                        model=EMBEDDING_MODEL,
                        input=[r["content"] for r in rows],
                        dimensions=EMBEDDING_DIMS,
                    )
                except Exception as e:
                    log.error(f"OpenAI call failed: {e}")
                    conn.execute(
                        "UPDATE chunks SET embedding_status='FAILED' WHERE id=ANY(%s)",
                        ([str(r["id"]) for r in rows],),
                    )
                    conn.commit()
                    total_failed += len(rows)
                    continue

                vectors = {d.index: d.embedding for d in resp.data}
                updates = [
                    (json.dumps(vectors[i]), EMBEDDING_MODEL, str(r["id"]))
                    for i, r in enumerate(rows)
                    if i in vectors
                ]
                with conn.cursor() as cur:
                    cur.executemany(
                        """UPDATE chunks SET
                               embedding=%s::vector,
                               embedding_model=%s,
                               embedding_status='READY'
                           WHERE id=%s""",
                        updates,
                    )
                conn.commit()
                total_embedded += len(updates)
                log.info(f"Embedded {len(updates)}. Total so far: {total_embedded}")

        return {"embedded_count": total_embedded, "failed_count": total_failed}

    # ── HNSW Index ─────────────────────────────────────────────────────────────

    @modal.method()
    def build_hnsw_index(self) -> dict:
        """Rebuild HNSW index after bulk embedding. Call once after embed_pending."""
        import psycopg

        with psycopg.connect(self.db_url) as conn:
            conn.execute("DROP INDEX IF EXISTS chunks_embedding_hnsw_idx")
            conn.execute(
                """CREATE INDEX chunks_embedding_hnsw_idx
                   ON chunks USING hnsw (embedding vector_cosine_ops)
                   WITH (m=16, ef_construction=64)
                   WHERE embedding_status='READY'"""
            )
            conn.commit()
        log.info("HNSW index built.")
        return {"status": "done", "index": "chunks_embedding_hnsw_idx"}

    # ── Status ─────────────────────────────────────────────────────────────────

    @modal.method()
    def get_status(self) -> dict:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            rows = conn.execute(
                "SELECT embedding_status, count(*) cnt FROM chunks GROUP BY embedding_status"
            ).fetchall()
            total = conn.execute("SELECT count(*) FROM chunks").fetchone()["count"]
        by_s = {r["embedding_status"]: r["cnt"] for r in rows}
        return {
            "total_chunks": total,
            "pending": by_s.get("PENDING", 0),
            "ready": by_s.get("READY", 0),
            "failed": by_s.get("FAILED", 0),
        }

    # ── Search ─────────────────────────────────────────────────────────────────

    @modal.method()
    def search(self, query: str, limit: int = 10) -> list:
        import psycopg
        from psycopg.rows import dict_row

        resp = self.client.embeddings.create(
            model=EMBEDDING_MODEL, input=[query], dimensions=EMBEDDING_DIMS
        )
        qvec = resp.data[0].embedding

        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            conn.execute("SET hnsw.ef_search=100")
            results = conn.execute(
                """SELECT c.id, c.document_id, c.section_path, c.chunk_type,
                          c.body, c.page_start, c.page_end,
                          1 - (c.embedding <=> %s::vector) AS similarity
                   FROM chunks c
                   WHERE c.embedding_status='READY'
                   ORDER BY c.embedding <=> %s::vector
                   LIMIT %s""",
                (json.dumps(qvec), json.dumps(qvec), limit),
            ).fetchall()
        return [dict(r) for r in results]


# ── FastAPI ────────────────────────────────────────────────────────────────────

web_app = FastAPI(
    title="Policifer Chunking & Embedding API",
    version="1.0.0",
    description="Step 6 of the HyperCred ingestion pipeline",
)


@web_app.get("/health")
def health():
    return {"status": "ok", "service": "chunking-embedding"}


@web_app.post("/chunk")
def chunk_doc(req: ChunkDocumentRequest):
    """Chunk all blocks for a document. Idempotent."""
    try:
        svc = ChunkingAndEmbeddingService()
        result = svc.chunk_document.remote(req.document_name, req.version)
        return {"status": "success", **result}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@web_app.post("/embed")
def embed_all(batch_size: int = BATCH_SIZE):
    """Embed all PENDING chunks, then rebuild HNSW index."""
    try:
        svc = ChunkingAndEmbeddingService()
        result = svc.embed_pending.remote(batch_size)
        svc.build_hnsw_index.remote()
        return {"status": "success", **result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@web_app.post("/index")
def rebuild_index():
    try:
        svc = ChunkingAndEmbeddingService()
        return svc.build_hnsw_index.remote()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@web_app.get("/status")
def get_status():
    try:
        svc = ChunkingAndEmbeddingService()
        return svc.get_status.remote()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


from typing import Optional


@web_app.api_route("/search", methods=["GET", "POST"])
def search_api(
    q: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 10,
    body: Optional[dict] = None,
):
    search_q = q or query or (body.get("query") or body.get("q") if body else None)
    if not search_q:
        raise HTTPException(status_code=422, detail="Missing required query parameter 'q' or 'query'")
    effective_limit = (body.get("limit") if body and "limit" in body else limit) or 10
    try:
        svc = ChunkingAndEmbeddingService()
        return svc.search.remote(search_q, effective_limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── Modal ASGI wrapper ─────────────────────────────────────────────────────────


@app.function(
    secrets=[
        modal.Secret.from_name("postgres-secret"),
        modal.Secret.from_name("openai-secret"),
    ],
)
@modal.asgi_app()
def fastapi_app():
    return web_app


# ── Local CLI Entrypoint ───────────────────────────────────────────────────────


@app.local_entrypoint()
def main(
    document_name: str = "Sample_Policy",
    version: str = "1.2",
    skip_embed: bool = False,
):
    """
    CLI: chunk + embed + index for one document.
      uv run modal run src/policifer/chunking_and_embedding_service.py \
          --document-name "Policy_v1" --version "1.0"
    """
    svc = ChunkingAndEmbeddingService()

    print(f"\nChunking '{document_name}' v{version} ...")
    result = svc.chunk_document.remote(document_name, version)
    print(f"  Narrative : {result['narrative_chunks']}")
    print(f"  Diagram   : {result['diagram_chunks']}")
    print(f"  Total     : {result['total_chunks']}")

    if not skip_embed:
        print("\nEmbedding PENDING chunks ...")
        embed_result = svc.embed_pending.remote()
        print(f"  Embedded : {embed_result['embedded_count']}  Failed: {embed_result['failed_count']}")
        print("\nBuilding HNSW index ...")
        svc.build_hnsw_index.remote()
        print("  Done.")

    status = svc.get_status.remote()
    print(f"\nFinal DB status: {status}")
    print("All done.")

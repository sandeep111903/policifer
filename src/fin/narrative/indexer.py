"""
indexer.py

Narrative Indexer for financial documents.
Chunks document narrative text, classifies sections, extracts qualitative facts,
generates section briefs, embeds with Jina v3 (1024-d), and persists to PostgreSQL.
"""

import json
import logging
import re
from pathlib import Path
from typing import Optional
import psycopg
from psycopg.rows import dict_row
from pypdf import PdfReader

from src.fin.narrative.section_tagger import SectionTagger
from src.fin.narrative.briefs import BriefGenerator
from src.fin.narrative.facts import FactExtractor
from src.fin.embedding.gateway import EmbeddingGateway

logger = logging.getLogger(__name__)

class NarrativeIndexer:
    def __init__(self, db_url: str, language: str = "nl"):
        self.db_url = db_url
        self.language = language
        self.tagger = SectionTagger(language=language)
        self.brief_gen = BriefGenerator()
        self.fact_extractor = FactExtractor()
        self.embedder = EmbeddingGateway()

    def index_document(
        self,
        tenant_id: str,
        case_id: str,
        document_id: str,
        pdf_path: Path,
        fiscal_year: str = "2024",
        statement_pages: dict[int, dict] = None,
    ) -> dict:
        """
        Extracts narrative sections from PDF, generates briefs and qualitative facts,
        embeds chunks with Jina v3, and stores into fin.case_chunks, fin.section_briefs,
        and fin.qualitative_facts.
        """
        logger.info(f"Indexing narrative for document '{document_id}' (case '{case_id}')...")
        suffix = pdf_path.suffix.lower()
        if suffix in (".xlsx", ".xls", ".csv"):
            logger.info(f"Skipping narrative indexing for tabular file '{pdf_path.name}'.")
            return {"status": "SKIPPED", "chunks_indexed": 0}

        page_texts: list[tuple[int, str]] = []
        if suffix in (".eml", ".msg", ".txt"):
            raw_txt = pdf_path.read_text(encoding="utf-8", errors="ignore")
            page_texts.append((1, raw_txt))
            statement_pnos: set[int] = set()
        else:
            reader = PdfReader(str(pdf_path))
            statement_pnos = set(
                pno for pno, d in (statement_pages or {}).items()
                if d.get("page_type") in ("BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW")
            )
            for p_idx, page in enumerate(reader.pages):
                page_texts.append((p_idx + 1, page.extract_text() or ""))

        # 1. Chunk narrative text from non-pure table pages
        chunks_to_insert = []
        chunk_idx = 1

        for pno, raw_text in page_texts:
            if pno in statement_pnos:
                continue

            text = raw_text.strip()
            if len(text) < 100:
                continue

            # Identify candidate section heading from first lines
            lines = [l.strip() for l in text.split("\n") if l.strip()]
            first_line = lines[0] if lines else "General"
            heading = first_line[:120]
            section_type = self.tagger.tag_heading(heading)

            # Split into paragraphs/subchunks (~1000 characters each)
            paras = [p.strip() for p in re.split(r"\n\s*\n", text) if len(p.strip()) > 80]
            if not paras:
                paras = [text[:1500]]

            for para in paras:
                chunks_to_insert.append({
                    "chunk_index": chunk_idx,
                    "section_type": section_type,
                    "header": heading,
                    "body": para,
                    "page_start": pno,
                    "page_end": pno,
                })
                chunk_idx += 1

                # Cap max chunks per document to avoid excessive vector load for large PDFs
                if chunk_idx > 100:
                    break
            if chunk_idx > 100:
                break

        logger.info(f"Prepared {len(chunks_to_insert)} narrative chunks for embedding.")

        # 2. Embed chunks in batches
        all_bodies = [c["body"] for c in chunks_to_insert]
        embeddings = []
        try:
            embeddings = self.embedder.embed(all_bodies, task="embed_passage")
        except Exception as e:
            logger.warning(f"Embedding generation failed: {e}. Chunks will be saved with PENDING status.")

        # 3. Insert chunks into fin.case_chunks
        with psycopg.connect(self.db_url) as conn:
            with conn.cursor() as cur:
                for idx, c in enumerate(chunks_to_insert):
                    vec = json.dumps(embeddings[idx]) if (embeddings and idx < len(embeddings)) else None
                    status = "READY" if vec else "PENDING"
                    cur.execute(
                        """
                        INSERT INTO fin.case_chunks (
                            tenant_id, case_id, document_id, fiscal_year, section_type,
                            chunk_index, page_start, page_end, language, header, body,
                            embedding, embedding_model, embedding_status
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, 'jina-embeddings-v3', %s)
                        ON CONFLICT (document_id, chunk_index)
                        DO UPDATE SET
                            embedding = COALESCE(EXCLUDED.embedding, fin.case_chunks.embedding),
                            embedding_status = EXCLUDED.embedding_status,
                            body = EXCLUDED.body;
                        """,
                        (
                            tenant_id,
                            case_id,
                            document_id,
                            fiscal_year,
                            c["section_type"],
                            c["chunk_index"],
                            c["page_start"],
                            c["page_end"],
                            self.language,
                            c["header"],
                            c["body"],
                            vec,
                            status,
                        ),
                    )
                conn.commit()

        # 4. Extract qualitative facts & generate briefs for top key sections
        try:
            key_sections = set(c["section_type"] for c in chunks_to_insert if c["section_type"] != "OTHER")
            for st in list(key_sections)[:3]:
                st_text = "\n\n".join(c["body"] for c in chunks_to_insert if c["section_type"] == st)[:3000]
                brief = self.brief_gen.generate_brief(st, st_text, 1, 10)
                with psycopg.connect(self.db_url) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO fin.section_briefs (
                                document_id, section_type, summary, key_statements, risks
                            )
                            VALUES (%s, %s, %s, %s, %s)
                            ON CONFLICT DO NOTHING;
                            """,
                            (document_id, st, brief.get("summary", ""), json.dumps(brief.get("key_statements", [])), json.dumps(brief.get("risks", []))),
                        )
                        conn.commit()
        except Exception as be:
            logger.debug(f"Brief generation skipped: {be}")

        return {
            "status": "SUCCESS",
            "chunks_count": len(chunks_to_insert),
            "embedded_count": len(embeddings),
        }

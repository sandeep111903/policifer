# Policy Document RAG

## Agent memory

HyperCred's policy-document RAG pipeline transforms complex bank PDFs into traceable retrieval records while preserving section, page, table, and figure context for specialist answers.

**Updated:** 1 month ago

## How it works

The finalized design normalizes extracted document structure into relational records for sections, blocks, figures, annotations, and retrieval chunks, then uses PostgreSQL with pgvector for retrieval.

The user reported populating document, section, and figure tables before turning to section-aware chunking and embeddings.

## Architecture decisions

- **Structured document model over flattened Markdown** — The design keeps the extracted structure as the basis for downstream processing because policy meaning depends on headings, lists, tables, figures, and provenance. Markdown is a derived view rather than the only canonical representation.
- **Section headers define the hierarchy** — Docling sectionheader elements open sections, while list/form groups are content attached to the active section. This preserves reading order and prevents layout groups from being mistaken for policy sections.
- **Diagram enrichment is separate and reviewable** — Selected diagrams are represented as structured annotations linked to original figure assets and source pages. Generated interpretations are not treated as authoritative source text.
- **Small, section-bounded retrieval units** — Chunks carry their section path and page/source lineage. Precise matching units can be expanded with neighboring or parent-section context for answer generation.
- **Coverage-led evaluation** — The RAG evaluation plan anchors questions to policy versions, sections, page ranges, and expected evidence, including tables and decision diagrams.

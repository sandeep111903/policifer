-- HyperCred RAG PostgreSQL Schema
-- Matches the data model from HyperCred_Policy Document Ingestion & Retrieval Solution.docx
-- Run automatically by Docker on first container start.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ── documents ─────────────────────────────────────────────────────────────────
-- One row per ingested source document (PDF).
CREATE TABLE documents (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Source identity
    pipeline_id             text NOT NULL,               -- timestamp-based run ID
    document_name           text NOT NULL,               -- e.g. "Sample_Policy"
    version                 text NOT NULL,               -- e.g. "1.2"
    original_filename       text,                        -- as reported by Drive / Docling origin
    binary_hash             bigint,                      -- Docling binary_hash for dedup
    mime_type               text,

    -- Object storage pointers
    docling_json_s3_uri     text,                        -- s3://bucket/prefix/batch.json
    source_pdf_s3_uri       text,

    -- Processing metadata
    total_pages             integer,
    page_start              integer,
    page_end                integer,
    status                  text NOT NULL DEFAULT 'parsed'
                            CHECK (status IN ('parsed','normalizing','normalized','chunking','chunked','embedding','indexed','failed')),

    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now(),

    UNIQUE (document_name, version, page_start, page_end)
);

CREATE INDEX documents_name_version_idx ON documents (document_name, version);

-- ── sections ──────────────────────────────────────────────────────────────────
-- Hierarchical heading tree derived from sectionheader blocks.
CREATE TABLE sections (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    parent_id       uuid REFERENCES sections(id),

    title           text NOT NULL,
    section_type    text NOT NULL DEFAULT 'GENERIC'
                    CHECK (section_type IN (
                        'POLICY_INSTRUCTION','POLICY_PRINCIPLE','POLICY_RULE',
                        'AUTHORITY_MATRIX','DEFINITION','PROCEDURE',
                        'APPENDIX','GENERIC'
                    )),
    level           integer NOT NULL DEFAULT 1,
    ordinal         integer NOT NULL DEFAULT 0,
    path            text[] NOT NULL DEFAULT '{}',   -- breadcrumb e.g. ['1. GENERAL', '1.1 Definitions']
    heading_docling_ref text,                        -- e.g. "#/texts/42"
    page_start      integer,
    page_end        integer,

    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX sections_document_idx ON sections (document_id);
CREATE INDEX sections_parent_idx   ON sections (parent_id);

-- ── blocks ────────────────────────────────────────────────────────────────────
-- Every content element from body.children, including text, lists, headers, table refs.
CREATE TABLE blocks (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id         uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    section_id          uuid REFERENCES sections(id),

    docling_ref         text NOT NULL,               -- e.g. "#/texts/5"
    parent_docling_ref  text,                        -- e.g. "#/groups/0" or "#/pictures/0"
    block_type          text NOT NULL
                        CHECK (block_type IN (
                            'HEADING','PARAGRAPH','LIST_ITEM','CHECKBOX',
                            'PAGE_HEADER','PAGE_FOOTER','CAPTION',
                            'TABLE','FIGURE_TEXT','UNKNOWN'
                        )),
    reading_order       integer NOT NULL DEFAULT 0,
    page_number         integer,
    bbox                jsonb,                       -- {l, t, r, b, coord_origin}
    text_raw            text,
    text_clean          text,
    is_retrieval_eligible boolean NOT NULL DEFAULT true,
    metadata            jsonb NOT NULL DEFAULT '{}'::jsonb,   -- label, charspan, etc.

    created_at          timestamptz NOT NULL DEFAULT now(),

    UNIQUE (document_id, docling_ref)
);

CREATE INDEX blocks_document_section_idx ON blocks (document_id, section_id);
CREATE INDEX blocks_type_idx             ON blocks (document_id, block_type);

-- ── figures ───────────────────────────────────────────────────────────────────
-- One row per picture/diagram extracted by Docling.
-- Raw base64 image data is NOT stored here — stored in S3; only URI kept.
CREATE TABLE figures (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id         uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    section_id          uuid REFERENCES sections(id),

    docling_ref         text NOT NULL,               -- e.g. "#/pictures/0"
    page_number         integer,
    bbox                jsonb,
    mime_type           text DEFAULT 'image/png',
    image_s3_uri        text,                        -- where the decoded PNG is stored in S3
    image_base64        text,                        -- raw base64 (for local dev / fallback)
    width_px            float,
    height_px           float,
    dpi                 integer,
    caption             text,
    description_status  text NOT NULL DEFAULT 'PENDING'
                        CHECK (description_status IN ('PENDING','ENRICHED','FAILED','SKIPPED')),
    is_human_verified   boolean NOT NULL DEFAULT false,

    created_at          timestamptz NOT NULL DEFAULT now(),

    UNIQUE (document_id, docling_ref)
);

CREATE INDEX figures_document_idx ON figures (document_id);

-- ── figure_annotations ────────────────────────────────────────────────────────
-- VLM-generated structured description of a figure (to be populated in stage 3).
CREATE TABLE figure_annotations (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    figure_id       uuid NOT NULL REFERENCES figures(id) ON DELETE CASCADE,

    annotation_type text NOT NULL DEFAULT 'VLM_DIAGRAM_JSON',
    model_name      text,
    prompt_version  text,
    source_hash     text,                            -- hash of the image bytes at annotation time
    annotation      jsonb NOT NULL DEFAULT '{}'::jsonb,   -- full VLM JSON {figure_type, title, summary, nodes[], edges[], ...}
    summary         text,                            -- extracted summary text for quick access
    figure_category text,                            -- classification result: DIAGRAM|TABLE_IMAGE|CHART|LOGO|ICON|DECORATIVE|OTHER
    classification_model text,                       -- model used for the classification step
    confidence      float,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX figure_annotations_figure_idx ON figure_annotations (figure_id);

-- ── chunks ────────────────────────────────────────────────────────────────────
-- Retrieval-ready units built from sections + blocks (populated in stage 4+).
CREATE TABLE chunks (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id         uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    section_id          uuid REFERENCES sections(id),

    chunk_type          text NOT NULL DEFAULT 'NARRATIVE'
                        CHECK (chunk_type IN ('NARRATIVE','POLICY_RULE','TABLE','DIAGRAM')),
    chunk_index         integer NOT NULL,            -- global sequence within document
    seq_in_section      integer NOT NULL DEFAULT 0,  -- position within section
    chunking_version    text NOT NULL DEFAULT 'v1',

    section_path        text[] NOT NULL DEFAULT '{}',
    header              text,                        -- prefixed context for embedding
    body                text NOT NULL,               -- human-visible text
    content             text,                        -- header + "\n\n" + body (what gets embedded)
    content_tsv         tsvector GENERATED ALWAYS AS (to_tsvector('dutch', coalesce(content, body))) STORED,

    token_count         integer,
    page_start          integer,
    page_end            integer,
    source_block_ids    uuid[] NOT NULL DEFAULT '{}',
    source_figure_ids   uuid[] NOT NULL DEFAULT '{}',
    source_table_ids    uuid[] NOT NULL DEFAULT '{}',

    embedding           vector(1536),
    embedding_model     text,
    embedding_status    text NOT NULL DEFAULT 'PENDING'
                        CHECK (embedding_status IN ('PENDING','BLOCKED','READY','FAILED')),

    is_generated        boolean NOT NULL DEFAULT false,
    needs_review        boolean NOT NULL DEFAULT false,

    created_at          timestamptz NOT NULL DEFAULT now(),

    UNIQUE (document_id, chunk_index, chunking_version)
);

CREATE INDEX chunks_document_idx        ON chunks (document_id, chunk_index);
CREATE INDEX chunks_embedding_status_idx ON chunks (embedding_status, created_at);
CREATE INDEX chunks_content_tsv_idx     ON chunks USING GIN (content_tsv);
-- Add HNSW index after initial data load (comment out for first run):
-- CREATE INDEX chunks_embedding_hnsw_idx ON chunks USING hnsw (embedding vector_cosine_ops);

# Policifer — Project Summary

## What It Is

**Policifer** is a **structure-aware RAG (Retrieval-Augmented Generation) system** purpose-built for banking policy documents. The first target corpus is the **Rabobank Retail Financing Policy v1.63** — a Dutch-language PDF rich in numbered clauses, decision tables, cross-references, and effective dates.

The ultimate goal: **answer policy questions with traceable, clause-level citations** that are defensible in a regulatory context, while serving an English-speaking audience from Dutch source documents.

---

## Why Not a Vanilla RAG Pipeline?

The [README](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/README.md) and [plan](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/plan.md) explicitly reject the standard *PDF → flat text → chunk → embed → FAISS* approach because:

- **Structure carries meaning** — section hierarchy (§1, §2.1, §4.1.3), tables, and cross-references are essential to correct interpretation.
- **Dutch source, English audience** — both languages must live side-by-side; the Dutch text stays authoritative.
- **Traceability** — every answer must cite back to the exact clause and PDF page number.
- **Cross-references form a graph** — severing "see §7.1" links causes hallucinations.

---

## Planned 10-Stage Architecture

| Stage | Description | Status |
|-------|-------------|--------|
| 0. Environment & baseline | Python 3.12+, `uv`, Git, pre-commit | ✅ Done |
| 1. Layout-aware parsing | Docling → canonical JSON with hierarchy, tables, pages | 🔶 In progress |
| 2. Dutch→English translation | Element-by-element NLLB-200 / Opus-MT, keep both languages | ⬜ Not started |
| 3. Structure-aware chunking | Clause-level chunks with rich metadata | ⬜ Not started |
| 4. Embeddings | BGE-M3 multilingual dense + sparse | ⬜ Not started |
| 5. Dual storage | Qdrant (vectors) + Postgres (structure/cross-refs) | ⬜ Not started |
| 6. Hybrid retrieval | BM25 + dense + RRF + BGE-reranker-v2-m3 | ⬜ Not started |
| 7. Query understanding | Query classification + HyDE expansion | ⬜ Not started |
| 8. Answer synthesis | LLM with forced clause-ID citations | ⬜ Not started |
| 9. Evaluation | 40-question golden set + Ragas metrics | ⬜ Not started |
| 10. Iterate on failures | Fix chunking/metadata, not frameworks | ⬜ Not started |

---

## Current Codebase State

The project is in **early Stage 1** — foundational scaffolding is in place but pipeline logic is nascent.

### Source Files

| File | Purpose | Maturity |
|------|---------|----------|
| [`__init__.py`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/src/policifer/__init__.py) | Package entry point — just prints "Hello from policifer!" | Stub |
| [`main.py`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/src/policifer/main.py) | Empty | Stub |
| [`ingest.py`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/src/policifer/ingest.py) | Converts a PDF to Markdown via Docling, writes result to `policies/` | Working prototype |
| [`DocumentSummarizer.py`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/src/policifer/DocumentSummarizer.py) | Batch-parses PDF pages into JSON using Docling with CUDA acceleration — **written for Google Colab** (imports `google.colab`) | Colab script, not runnable locally as-is |
| [`DescribeImages.py`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/src/policifer/DescribeImages.py) | Extracts images from Docling JSON and describes them via Ollama (Llama 3.2 Vision) with a very detailed banking-policy prompt — **also Colab-oriented** | Colab script, detailed prompt is production-quality |
| [`download_docling_models.py`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/src/policifer/download_docling_models.py) | Downloads Docling models from HuggingFace for offline use | Utility, functional |

### Data / Policies

| File | Description |
|------|-------------|
| [`Policy_v1.63.pdf`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/policies/Policy_v1.63.pdf) | The primary source document (8.8 MB) |
| [`Policy_Markdown.md`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/policies/Policy_Markdown.md) | Docling-generated Markdown of the policy (19 KB — likely a partial/test run) |
| [`Docling_single_page_response_picture_flowChart.txt`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/policies/Docling_single_page_response_picture_flowChart.txt) | Sample Docling output for a single page with a flowchart (54 KB) |

### Dependencies (from [`pyproject.toml`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/pyproject.toml))

The current dependency set diverges from the plan in some areas:

| Installed | Planned but missing |
|-----------|-------------------|
| `docling`, `openai`, `litellm`, `pydantic`, `python-dotenv`, `torch`, `torchvision`, `chromadb`, `regex`, `tenacity`, `tqdm` | `qdrant-client` (ChromaDB installed instead), `sentence-transformers`, `rank_bm25`, `sqlalchemy`, `ragas`, `transformers` (for translation) |

### Other Notes

- **`tests/`** directory exists but is **empty** — no tests yet.
- **`.env.example`** contains API keys for OpenAI, Google, DeepSeek, Groq, Grok, and OpenRouter (⚠️ these appear to be real keys, not placeholders — consider rotating them).
- Pre-downloaded **Docling layout model** sits in `docling-models/`.
- Build system uses **`uv`** with `uv_build` backend.
- Python version: **3.12** (from `.python-version`).

---

## Key Observations

> [!WARNING]
> The `.env.example` file contains what appear to be **real API keys**, not placeholders. These should be rotated and replaced with dummy values immediately, especially since they may already be in Git history.

> [!IMPORTANT]
> Two major source files ([`DocumentSummarizer.py`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/src/policifer/DocumentSummarizer.py) and [`DescribeImages.py`](file:///c:/Users/sande/OneDrive/Desktop/Learning%20AI/projects/Policifer/src/policifer/DescribeImages.py)) are **Google Colab scripts** with `from google.colab import drive` / `userdata`. They won't run locally without refactoring.

> [!NOTE]
> The image-description prompt in `DescribeImages.py` is remarkably detailed and well-engineered — it covers 15+ figure types with banking-specific extraction rules. This is a high-value asset worth preserving and reusing.

---

## What Comes Next

Based on the plan and current state, the immediate priorities are:

1. **Complete Stage 1** — Get full PDF → structured JSON parsing working locally (not just Colab), with section hierarchy, page numbers, and table structure preserved.
2. **Consolidate the codebase** — Refactor the Colab scripts into proper local modules.
3. **Begin Stage 2–3** — Translation and clause-aware chunking with metadata.
4. **Align dependencies** — Switch from ChromaDB to Qdrant (or decide to keep ChromaDB), add missing libraries.

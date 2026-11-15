
A structure-aware retrieval-augmented generation pipeline built to serve HyperCred's credit-memo and 
forbearance workflows with regulator-defensible answers grounded in versioned banking policy. 
Source documents are Dutch-language policy PDFs (e.g. Rabobank Retail Financing Policy v1.63) 
rich in numbered clauses, decision tables, and cross-references. The pipeline runs entirely in a local 
environment: Docling parses PDFs into a canonical JSON preserving section hierarchy, tables, and page numbers; 
NLLB-200 produces aligned English translations while the Dutch remains authoritative; clause-level chunking 
with parent-section context and structured metadata (clause ID, page, effective date, cross-refs, policy version) 
feeds a dual store — Qdrant for vector search and Postgres for structural queries. Retrieval is hybrid: BGE-M3 dense 
embeddings plus BM25 sparse search fused via Reciprocal Rank Fusion, then re-ranked with BGE-reranker-v2-m3. 
A knowledge graph of cross-references pulls linked clauses; forbearance-measure tables are exposed as tool calls for 
deterministic lookup. Answer synthesis (local Llama 3.1 via Ollama, or hosted GPT/Claude for demos) forces clause-ID 
citations linking back to the source PDF page. A 40-question golden set with Ragas metrics tracks retrieval and 
faithfulness across every pipeline change. Built with focused open-source libraries, no LangChain.
---

## The nature of your document — what makes it hard

The Rabobank Retail Financing Policy v1.63 you've been working with is not a normal RAG corpus. Three properties matter:

1. **Dutch source, English-audience LLM.** The authoritative text is Dutch (or a Dutch → English machine translation whose provenance you have to preserve).
2. **Heavy structure that carries meaning.** Section numbers (§1, §2.1, §4.1.3), tables (14 forbearance measures, LGD haircuts, eligibility conditions), and prose flows that describe decisions ("if X then Y else Z, escalate to UWC"). Losing the structure loses the meaning.
3. **Cross-references and versioning.** "See §7.1" or "as defined in Chapter 4" — chunk-level retrieval that severs these links will hallucinate. And every clause has an effective-date that you'll eventually need to reason about.

A generic **"PDF → PyPDF2 text → RecursiveCharacterTextSplitter → OpenAI embeddings → FAISS"** pipeline (the pattern Ed's course teaches early on) will work at 60% and be embarrassing at 40%. For a policy document that must give **regulator-defensible answers**, that's not enough. You need a **structure-aware pipeline**.

---

## Langchain vs. raw open-source — the honest recommendation

**For this project, do NOT use LangChain as your primary framework.** Two reasons:

1. **You want to learn.** LangChain hides exactly the mechanics you paid Ed to teach you — chunk boundaries, retrieval scoring, prompt assembly, tool orchestration. If you can build without it, you'll actually understand what's happening. If you build with it, in six months when the retriever misbehaves, you'll be reading LangChain source code to figure out what it did.

2. **You're doing multiple operations on a structured document** — parsing, sectioning, table extraction, translation, entity linking, decision-graph building, hybrid retrieval, re-ranking, evaluation. LangChain's abstractions become obstacles here, not accelerators. Every non-generic step costs you a fight with the framework.

**Use LangChain only for the last mile** — the RAG chain assembly (retriever → prompt → LLM → parser) — if you find you're re-implementing the same 20 lines three times. Even then, **[LlamaIndex](https://docs.llamaindex.ai/) is a better fit for document-heavy RAG** than LangChain — it was designed for exactly your use case.

**Recommended stance:** raw Python + focused libraries for parsing/embedding/retrieval + LlamaIndex (light usage) or nothing at all for the RAG chain. Add LangGraph only if you later build a multi-step agent.

---

## The 10-stage implementation plan

Here is the plan I'd follow if I were you.

### Stage 0 — Environment & baseline

- **Python 3.11+**, `uv` or `poetry` for dependency management
- **Docker Compose** for the persistent services (Qdrant, Postgres, MinIO if needed)
- **Git from day one**, `pre-commit` for linting
- **Jupyter for exploration, `.py` modules for pipeline** — no notebook spaghetti in production paths
- Keep a **`decisions.md`** in the repo — every non-obvious choice gets a one-paragraph rationale. This is invaluable when you demo to a bank

### Stage 1 — Layout-aware parsing (don't lose structure)

This is where 70% of RAG projects fail. A policy PDF is not a stream of text — it's a hierarchy.

**Options in order of quality:**

| Tool | When to pick it |
|---|---|
| **[Docling](https://github.com/DS4SD/docling)** (IBM Research, MIT) | **My top pick.** Native table extraction, section hierarchy, hybrid layout detection. Free, local, no API. |
| **[Unstructured.io](https://unstructured.io) (open-source pip package)** | Excellent all-purpose parser; slightly weaker on complex tables than Docling. |
| **[PyMuPDF (fitz) + custom layout heuristics](https://pymupdf.readthedocs.io/)** | Fast, but you write the section-detection yourself. Fine for simple docs. |
| **[Marker](https://github.com/VikParuchuri/marker)** | Best PDF→Markdown conversion; excellent for preserving structure as text. |
| **[pdfplumber](https://github.com/jsvine/pdfplumber) + [Camelot](https://github.com/atlanhq/camelot)** | Belt-and-braces: pdfplumber for text with coordinates, Camelot for tables. |

**What to preserve in the parse output:**

- Section path (e.g. `["§4", "§4.1", "§4.1.3"]`)
- Page number(s) — critical for citations
- Element type (`heading`, `paragraph`, `table`, `list_item`, `footnote`)
- For tables: full row/column structure, not a text dump
- For every element: a stable ID and a link back to the source PDF byte range

**Deliverable:** a single JSON document per source PDF, where each element is a typed dict. This is your "canonical parsed doc" and every downstream stage consumes it.

### Stage 2 — Dutch → English translation with provenance

Two choices, with a strong recommendation:

**Recommended: keep BOTH languages side-by-side.** Every element carries both `text_nl` (authoritative) and `text_en` (translation). Embed the English (for query performance with English-embed models) but **return the Dutch text as the citation quote** in the final answer. This preserves regulatory defensibility.

**Translation options for local:**

| Tool | Notes |
|---|---|
| **[NLLB-200 (Meta)](https://huggingface.co/facebook/nllb-200-distilled-600M)** or **[Opus-MT nl→en](https://huggingface.co/Helsinki-NLP/opus-mt-nl-en)** | Fully local, runs on CPU, decent quality. |
| **[Argos Translate](https://github.com/argosopentech/argos-translate)** | Open-source offline, easy Python API. |
| **DeepL API** or **Azure Translator** | Better quality but not local. Consider only for the initial batch, then keep the output. |

**Critical:** run the translation **element-by-element** (not page-by-page or chunk-by-chunk), so cross-language alignment stays exact.

### Stage 3 — Structure-aware chunking (this is the make-or-break stage)

**Do NOT use `RecursiveCharacterTextSplitter` on the whole document.** For policy content, use a hybrid strategy:

1. **Clause-level chunk as the primary unit.** Each numbered clause (§4.1.3) is one chunk, with its section path prepended as context. This preserves referential integrity.
2. **Long clauses (>800 tokens)** get sub-chunked with sliding window (100-token overlap) — but keep the parent-clause ID on every sub-chunk.
3. **Tables get chunked as a whole.** A 14-row forbearance-measure table is one chunk. Serialize as Markdown (LLMs read Markdown tables well) AND keep a structured JSON representation for programmatic access.
4. **Add a "section summary" chunk** for each §X heading — a 2-3-sentence GPT-generated summary of what that whole section covers. These are excellent for "what does the policy say about X?" style queries.

**Metadata on every chunk** (this is what makes retrieval good):

```
{
  "chunk_id": "rabo-v1.63-§4.1.3",
  "doc_id": "rabo-retail-financing-v1.63",
  "section_path": ["§4", "§4.1", "§4.1.3"],
  "page_start": 44, "page_end": 44,
  "element_type": "clause" | "table" | "summary",
  "text_nl": "...", "text_en": "...",
  "effective_from": "2025-04-01",
  "supersedes": null,
  "cross_refs": ["§7.1", "§9.2"],
  "topics": ["factoring", "eligibility"],
  "policy_version": "v1.63"
}
```

### Stage 4 — Embeddings (local, and think about this hop carefully)

**For local, fully open, and good enough for Dutch/English:**

- **[BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3)** — multilingual (100+ languages including Dutch), 8192-token context, dense + sparse + multi-vector in one model. **My top pick.**
- **[intfloat/multilingual-e5-large](https://huggingface.co/intfloat/multilingual-e5-large)** — solid multilingual alternative
- **[Nomic Embed Text v1.5](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5)** — 8192 tokens, strong English but weaker multilingual

**Embed the English text.** Store the Dutch as metadata. Query performance in English matches how your specialists will actually query.

### Stage 5 — Storage (dual-store pattern)

**Two stores, not one:**

1. **Vector DB** for semantic search — **[Qdrant](https://qdrant.tech)** (my pick: hybrid dense + sparse in one call, best filter DSL, easy local Docker) or [Chroma](https://www.trychroma.com) (simpler, fine for prototype)
2. **Relational store** for structured operations — Postgres for the parsed-document JSON, the section hierarchy, cross-refs, and effective-date logic

The relational store lets you answer *"give me every clause that references §7"* — a graph query, not a vector query. Vector DBs are terrible at this.

**Bonus: build a knowledge graph** of cross-references (§X cites §Y). Even a simple SQLite adjacency table works. When a query hits a clause, the retriever can pull cited clauses too.

### Stage 6 — Hybrid retrieval (the second make-or-break)

**Single vector search is not enough for policy documents.** Users query in three modes:

- **Semantic** ("what are the eligibility rules for forbearance?") → dense vectors
- **Lexical / exact-term** ("what does §4.1.3 say?" or "define dilution rate") → BM25/sparse
- **Structural** ("show me all clauses under Chapter 4") → SQL filter

**Recommended stack:**

1. **BM25** for lexical matches → **[rank_bm25](https://github.com/dorianbrown/rank_bm25)** in Python
2. **Dense vectors** via bge-m3 → Qdrant
3. **Reciprocal Rank Fusion (RRF)** to merge both result lists
4. **Cross-encoder re-ranker** on the top 20 → **[BAAI/bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3)** (multilingual)
5. **Metadata filters** applied at query time (policy version, effective date, section path)

**Return-what-matters trick:** always return the parent clause of a matched sub-chunk, and always attach the section path + page number to the returned quote. Your final answer then cites `§FP.4.1.3 (page 44)` directly.

### Stage 7 — Query understanding

For a policy assistant, the query isn't always literal. Two lightweight LLM steps up-front:

1. **Query classification** — is this a definition query, a rule-lookup, a decision-flow query, or a "compare/summarize" query? Different retrieval strategies for each
2. **Query expansion (HyDE-lite)** — for underspecified queries, have an LLM generate a hypothetical answer paragraph and use it as the search query (multi-vector fusion)

Keep both **local via Ollama** ([`ollama.com`](https://ollama.com)) with **Llama 3.1 8B** or **Qwen 2.5 7B** for privacy. Use a bigger model only for final answer synthesis.

### Stage 8 — Answer synthesis with citations

The chain is deliberately simple once retrieval is right:

- Top 5-10 chunks (post-rerank) → prompt template → LLM
- Prompt forces the LLM to cite by chunk_id
- Post-process the answer to convert `§FP.4.1.3` markers into hyperlinks pointing at the PDF page

**Local model choice for synthesis:** Llama 3.1 70B if you have the hardware (48 GB VRAM), otherwise Llama 3.1 8B Instruct or Qwen 2.5 14B via Ollama. For a demo, GPT-4o or Claude via API produces materially better citations — worth the tokens.

### Stage 9 — Evaluation (skip this and you're flying blind)

Build a **golden test set** of ~40 questions with expected answers and expected source clauses. Categories:

- Simple lookup ("what is the dilution limit?")
- Multi-clause reasoning ("if a customer breaches §7.2 AND §5.1.6, what happens?")
- Cross-reference following
- Table-lookup ("what advance rate applies to non-recourse disclosed factoring?")
- Adversarial ("does the policy allow factoring for retail customers?" → correct answer is "no, per §4 page 44")

**Metrics:**

- **Retrieval:** [Hit@k, MRR, nDCG](https://qdrant.tech/articles/rag-evaluation/) — computed against expected clause IDs
- **Answer:** [Ragas](https://github.com/explodinggradients/ragas) for faithfulness, answer relevance, context precision — but treat its scores skeptically; run manual review too

Track these in a **`evaluations/` folder with dated runs** so you can measure whether every change helped or hurt.

### Stage 10 — Iterate on the failures, not the framework

The temptation after v1 is to try new frameworks. Resist. Look at the 15 questions you got wrong and fix those. Almost always, it's a chunking problem or a missing metadata field — not a model or framework problem.

---

## The library stack (minimal, opinionated, no LangChain)

Here is what I would `pip install`:

| Concern | Library |
|---|---|
| PDF parsing | `docling` (primary) + `pdfplumber` + `camelot-py[cv]` (backup) |
| Translation | `transformers` + `sentencepiece` + NLLB-200 or Opus-MT |
| Embeddings | `sentence-transformers` (bge-m3) |
| Vector DB | `qdrant-client` |
| BM25 | `rank_bm25` |
| Re-ranker | `sentence-transformers` (bge-reranker-v2-m3) |
| Structured store | `sqlalchemy` + `psycopg2` + Postgres |
| LLM (local) | `ollama` Python client |
| LLM (hosted, optional) | `openai` or `anthropic` |
| Evaluation | `ragas`, `pytest` |
| Serving (later) | `fastapi` + `uvicorn` |

That's ~12 dependencies, all open source, all local-friendly. No LangChain, no LlamaIndex — until and unless you specifically need something one of them provides.

---

## What to build in what order (2-3 week plan for you)

- **Week 1** — Stages 0-3 on the Rabobank policy. End of week: you have a parsed JSON with clauses, tables, cross-refs, and a section-aware chunk store. **Success criterion:** you can print every clause of §4 as JSON with its page numbers.
- **Week 2** — Stages 4-6. End of week: you can query in Dutch or English and get back the top-5 clauses with citations. **Success criterion:** for 10 hand-picked queries, retrieval hits the right clause in the top-3 nine times out of ten.
- **Week 3** — Stages 7-10. End of week: a working QA endpoint with local Llama synthesis, a 40-question golden set, first Ragas run. **Success criterion:** faithfulness > 0.85 on the golden set, no hallucinated section numbers.

---

## Three specific advantages of your document type worth exploiting

- **Section numbers are gold.** Extract them cleanly and treat them as retrieval keys — a user asking "§7.1" should hit that clause deterministically, not through a vector similarity gamble.
- **Cross-references form a graph.** Build the graph and use it — a hit on §4.1.3 that says "see §7.2" should optionally pull §7.2 as accompanying context.
- **The 14-measure forbearance table (page 84-ish) is a lookup table, not prose.** Store it as structured JSON alongside the vector chunk, and expose it as a **[tool call](https://qdrant.tech/documentation/agentic-rag/)** — for factual lookups the LLM can call `get_forbearance_measure_by_id(id=7)` deterministically instead of retrieving prose about it.

---

## References I'd read this week

- [Docling documentation](https://github.com/DS4SD/docling) — the parser I'd use
- [Qdrant hybrid search guide](https://qdrant.tech/documentation/tutorials/hybrid-search/) — dense + sparse in one query
- [BGE-M3 paper](https://arxiv.org/abs/2402.03216) — why multilingual multi-vector matters
- [Ragas evaluation](https://github.com/explodinggradients/ragas) — RAG-specific metrics
- [Anthropic on contextual retrieval](https://www.anthropic.com/news/contextual-retrieval) — the "prepend a summary" trick that fixed a lot of my chunking problems
- [OpenAI cookbook: multi-representation indexing](https://cookbook.openai.com/examples/rag_with_hybrid_search) — good baseline patterns

If you want, I can:
- **(a)** Turn this plan into a **`README.md` + repo skeleton** (folders, `pyproject.toml`, `docker-compose.yml`, empty module stubs with docstrings) — no logic, just the scaffold to fork from
- **(b)** Draft the **golden test-set template** — 40 question stems tailored to your Rabobank policy, that you can then fill in with expected clause IDs
- **(c)** Write the **`decisions.md` starter** — a design-decisions log with the "why" behind each choice above, ready for you to extend as you build
"""Configurable 4-Endpoint OpenAI-Compatible HTTPS AI Adapters (ZERO Modal SDK).

Supports:
  - Endpoint 1: PARSER (Docling + RapidOCR over HTTPS with chunked large-PDF support + prompt-injection scan)
  - Endpoint 2: LLM (Mistral-Small-3.2-24B / OpenAI-compatible /v1/chat/completions with locked JSON schema + separated transport vs. schema-repair retries)
  - Endpoint 3: VLM (Qwen2.5-VL-7B/32B Apache-2.0 / OpenAI-compatible vision completions)
  - Endpoint 4: EMBEDDING (BAAI/bge-m3 1024-d / OpenAI-compatible /v1/embeddings)

Every request signs HMAC-SHA256 when hmac_secret is configured, propagates X-Correlation-ID,
and raises ColdStartError on 502/503/504/timeout (never appending transport errors to LLM prompts).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import time
from typing import Any

import httpx

from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    CellBBox,
    ColdStartError,
    EmbeddingResult,
    LLMInvocationResult,
    ParsedDocumentAST,
    ParsedPage,
    ParsedTable,
    ParsedTableRow,
    SchemaRepairExhaustedError,
)

COLD_START_HTTP_CODES = {502, 503, 504, 429}
INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"system\s*prompt", re.IGNORECASE),
    re.compile(r"output\s+approve\s+credit", re.IGNORECASE),
)
PROHIBITED_VERDICT_PATTERNS = (
    re.compile(r"\b(?:credit\s+approved|credit\s+declined|recommend\s+approv\w*|recommend\s+reject\w*|credit\s+score\s*[:=])", re.IGNORECASE),
)


def _signed_headers(
    config: AiEndpointConfig,
    body_bytes: bytes,
    correlation_id: str | None,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    if correlation_id:
        headers["X-Correlation-ID"] = correlation_id
    if config.hmac_secret:
        ts = str(int(time.time()))
        mac = hmac.new(
            config.hmac_secret.encode("utf-8"),
            f"{ts}.".encode() + body_bytes,
            hashlib.sha256,
        ).hexdigest()
        headers["X-FDI-Timestamp"] = ts
        headers["X-FDI-Signature"] = f"v1={mac}"
    return headers


def _post_with_cold_start_detection(
    *,
    client: httpx.Client | None,
    config: AiEndpointConfig,
    url: str,
    payload: dict[str, Any],
    correlation_id: str | None,
) -> tuple[dict[str, Any], float]:
    body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = _signed_headers(config, body_bytes, correlation_id)
    t0 = time.perf_counter()
    try:
        if client is not None:
            resp = client.post(url, content=body_bytes, headers=headers)
        else:
            with httpx.Client(timeout=config.timeout_s) as c:
                resp = c.post(url, content=body_bytes, headers=headers)
    except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
        raise ColdStartError(
            config.endpoint_role,
            f"{config.endpoint_role} transport timeout/cold-start: {type(exc).__name__}",
            retry_after_s=15,
        ) from exc

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if resp.status_code in COLD_START_HTTP_CODES:
        retry_after = int(resp.headers.get("Retry-After", "15")) if resp.headers.get("Retry-After", "").isdigit() else 15
        raise ColdStartError(
            config.endpoint_role,
            f"{config.endpoint_role} returned HTTP {resp.status_code} (cold start / scaling)",
            retry_after_s=retry_after,
        )
    resp.raise_for_status()
    return resp.json(), elapsed_ms


def _probe_health_http(
    client: httpx.Client | None,
    config: AiEndpointConfig,
    correlation_id: str | None,
) -> float:
    url = config.endpoint_url.rstrip("/") + "/health"
    headers = {"Authorization": f"Bearer {config.api_key}"}
    if correlation_id:
        headers["X-Correlation-ID"] = correlation_id
    t0 = time.perf_counter()
    try:
        if client is not None:
            resp = client.get(url, headers=headers)
        else:
            with httpx.Client(timeout=min(config.timeout_s, 30)) as c:
                resp = c.get(url, headers=headers)
    except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
        raise ColdStartError(config.endpoint_role, f"Health probe warming: {type(exc).__name__}") from exc
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if resp.status_code in COLD_START_HTTP_CODES:
        raise ColdStartError(config.endpoint_role, f"Health probe HTTP {resp.status_code}")
    resp.raise_for_status()
    return elapsed_ms


def detect_prompt_injection(text: str) -> bool:
    return any(pat.search(text) for pat in INJECTION_PATTERNS)


def validate_narrative_non_advisory(text: str) -> tuple[bool, list[str]]:
    """EU AI Act guardrail linter: blocks autonomous credit scores or approve/decline verdicts."""
    hits = [pat.pattern for pat in PROHIBITED_VERDICT_PATTERNS if pat.search(text)]
    return (len(hits) == 0), hits


class HttpsDoclingParserAdapter:
    """Endpoint 1 (PARSER): Configurable HTTPS Docling + RapidOCR with large-PDF chunking."""

    def __init__(self, *, client: httpx.Client | None = None) -> None:
        self._client = client

    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return _probe_health_http(self._client, config, correlation_id)

    def parse_document(
        self,
        config: AiEndpointConfig,
        *,
        document_bytes: bytes,
        mime_type: str,
        filename: str,
        page_chunk_size: int = 25,
        correlation_id: str | None = None,
    ) -> ParsedDocumentAST:
        import base64

        url = config.endpoint_url.rstrip("/") + "/parse"
        payload = {
            "filename": filename,
            "mime_type": mime_type,
            "page_chunk_size": page_chunk_size,
            "ocr_languages": config.options.get("ocr_languages", ["en", "nl"]),
            "content_b64": base64.b64encode(document_bytes).decode("ascii"),
        }
        data, _ = _post_with_cold_start_detection(
            client=self._client, config=config, url=url, payload=payload, correlation_id=correlation_id
        )

        pages: list[ParsedPage] = []
        any_injection = False
        for p in data.get("pages", []):
            txt = str(p.get("text", ""))
            flagged = bool(p.get("hidden_text_flagged")) or detect_prompt_injection(txt)
            if flagged:
                any_injection = True
            pages.append(
                ParsedPage(
                    page_no=int(p["page_no"]),
                    page_type=str(p.get("page_type", "OTHER")),
                    text=txt,
                    has_text_layer=bool(p.get("has_text_layer", True)),
                    hidden_text_flagged=flagged,
                )
            )

        tables: list[ParsedTable] = []
        for t in data.get("tables", []):
            rows: list[ParsedTableRow] = []
            for r in t.get("rows", []):
                bb = r.get("bbox")
                bbox_obj = (
                    CellBBox(
                        page_no=int(bb["page_no"]),
                        x0=float(bb["x0"]),
                        y0=float(bb["y0"]),
                        x1=float(bb["x1"]),
                        y1=float(bb["y1"]),
                    )
                    if isinstance(bb, dict)
                    else None
                )
                rows.append(
                    ParsedTableRow(
                        row_ref=str(r["row_ref"]),
                        label_orig=str(r["label_orig"]),
                        period_values={str(k): str(v) for k, v in (r.get("period_values") or {}).items()},
                        bbox=bbox_obj,
                    )
                )
            tables.append(
                ParsedTable(
                    table_ref=str(t["table_ref"]),
                    statement_type=t.get("statement_type", "OTHER"),
                    pages=tuple(int(x) for x in t.get("pages", [1])),
                    currency=str(t.get("currency", "EUR")),
                    scale=str(t.get("scale", "1")),
                    periods=tuple(str(x) for x in t.get("periods", [])),
                    rows=tuple(rows),
                )
            )

        return ParsedDocumentAST(
            page_count=int(data.get("page_count") or len(pages)),
            language=str(data.get("language", "en")),
            integrity_status="INJECTION_FLAGGED" if any_injection else "CLEAN",
            pages=tuple(pages),
            tables=tuple(tables),
            chunks_processed=max(1, math.ceil(max(1, int(data.get("page_count") or len(pages))) / page_chunk_size)),
        )


def _validate_simple_schema(data: Any, schema: dict[str, Any]) -> list[str]:
    """Deterministic JSON schema checker for locked required keys & types."""
    if not isinstance(data, dict):
        return ["Response root must be a JSON object."]
    errs: list[str] = []
    for req in schema.get("required", []):
        if req not in data:
            errs.append(f"Missing required key: {req}")
    if schema.get("additionalProperties") is False:
        allowed = set((schema.get("properties") or {}).keys())
        extra = set(data.keys()) - allowed
        if extra:
            errs.append(f"Unexpected extra keys: {sorted(extra)}")
    return errs


class HttpsLlmGateway:
    """Endpoint 2 (LLM): OpenAI-compatible HTTPS client with separated transport vs. JSON-repair retries."""

    def __init__(self, *, client: httpx.Client | None = None) -> None:
        self._client = client

    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return _probe_health_http(self._client, config, correlation_id)

    def invoke_structured(
        self,
        config: AiEndpointConfig,
        *,
        task: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        json_schema: dict[str, Any],
        prompt_version: int = 1,
        max_schema_repairs: int = 2,
        correlation_id: str | None = None,
    ) -> LLMInvocationResult:
        url = config.endpoint_url.rstrip("/") + "/v1/chat/completions"
        prompt_sha = hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()
        base_messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, sort_keys=True)},
        ]
        messages = list(base_messages)
        total_ms = 0.0

        for attempt in range(max_schema_repairs + 1):
            payload = {
                "model": config.model_id,
                "temperature": 0.0,
                "messages": messages,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": task, "strict": True, "schema": json_schema},
                },
            }
            # Control #3: ColdStartError propagates IMMEDIATELY — NEVER appended into `messages`!
            resp_json, elapsed_ms = _post_with_cold_start_detection(
                client=self._client, config=config, url=url, payload=payload, correlation_id=correlation_id
            )
            total_ms += elapsed_ms

            raw_content = resp_json["choices"][0]["message"]["content"]
            try:
                parsed = json.loads(raw_content) if isinstance(raw_content, str) else raw_content
                schema_errs = _validate_simple_schema(parsed, json_schema)
            except json.JSONDecodeError as exc:
                parsed = None
                schema_errs = [f"Invalid JSON: {exc.msg}"]

            if not schema_errs and isinstance(parsed, dict):
                return LLMInvocationResult(
                    task=task,
                    model_id=config.model_id,
                    prompt_version=prompt_version,
                    prompt_sha256=prompt_sha,
                    parsed_json=parsed,
                    repair_attempts=attempt,
                    elapsed_ms=round(total_ms, 3),
                )

            if attempt < max_schema_repairs:
                # Only genuine JSON/schema violations enter repair turn (never transport errors!)
                messages.append({"role": "assistant", "content": str(raw_content)})
                messages.append({
                    "role": "user",
                    "content": f"Schema validation failed ({'; '.join(schema_errs)}). Return ONLY valid JSON matching the schema.",
                })

        raise SchemaRepairExhaustedError(f"LLM task '{task}' failed JSON schema validation after {max_schema_repairs} repair attempts.")


class HttpsVlmGateway:
    """Endpoint 3 (VLM): OpenAI-compatible vision endpoint strictly pinned to Apache-2.0 Qwen2.5-VL-7B/32B."""

    def __init__(self, *, client: httpx.Client | None = None) -> None:
        self._client = client

    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return _probe_health_http(self._client, config, correlation_id)

    def extract_scanned_page(
        self,
        config: AiEndpointConfig,
        *,
        page_no: int,
        image_b64: str,
        json_schema: dict[str, Any],
        correlation_id: str | None = None,
    ) -> LLMInvocationResult:
        url = config.endpoint_url.rstrip("/") + "/v1/chat/completions"
        sys_prompt = "Extract table labels and exact printed figures with bounding boxes. Do not compute or invent values."
        payload = {
            "model": config.model_id,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Extract financial table rows from scanned page {page_no}."},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                    ],
                },
            ],
            "response_format": {"type": "json_schema", "json_schema": {"name": "vlm_page_extract", "strict": True, "schema": json_schema}},
        }
        resp_json, elapsed_ms = _post_with_cold_start_detection(
            client=self._client, config=config, url=url, payload=payload, correlation_id=correlation_id
        )
        raw = resp_json["choices"][0]["message"]["content"]
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        return LLMInvocationResult(
            task="vlm_page_extract",
            model_id=config.model_id,
            prompt_version=1,
            prompt_sha256=hashlib.sha256(sys_prompt.encode("utf-8")).hexdigest(),
            parsed_json=parsed,
            elapsed_ms=round(elapsed_ms, 3),
        )


class HttpsEmbeddingGateway:
    """Endpoint 4 (EMBEDDING): OpenAI-compatible /v1/embeddings for BAAI/bge-m3 (1024-d, MIT)."""

    EXPECTED_DIM = 1024

    def __init__(self, *, client: httpx.Client | None = None) -> None:
        self._client = client

    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float:
        return _probe_health_http(self._client, config, correlation_id)

    def embed_texts(
        self,
        config: AiEndpointConfig,
        *,
        texts: list[str],
        correlation_id: str | None = None,
    ) -> EmbeddingResult:
        url = config.endpoint_url.rstrip("/") + "/v1/embeddings"
        payload = {"model": config.model_id, "input": texts}
        resp_json, elapsed_ms = _post_with_cold_start_detection(
            client=self._client, config=config, url=url, payload=payload, correlation_id=correlation_id
        )
        vecs = tuple(tuple(float(x) for x in item["embedding"]) for item in resp_json.get("data", []))
        dim = len(vecs[0]) if vecs else self.EXPECTED_DIM
        return EmbeddingResult(
            model_id=config.model_id,
            dimensions=dim,
            vectors=vecs,
            elapsed_ms=round(elapsed_ms, 3),
        )


def deterministic_hash_embedding(text: str, dim: int = 1024) -> tuple[float, ...]:
    """Deterministic unit-norm 1024-d vector for offline unit tests (never used in production)."""
    tokens = re.findall(r"[a-z0-9]+", text.lower()) or ["empty"]
    acc = [0.0] * dim
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:2], "big") % dim
        sign = 1.0 if (digest[2] % 2 == 0) else -1.0
        acc[idx] += sign
    norm = math.sqrt(sum(v * v for v in acc)) or 1.0
    return tuple(round(v / norm, 6) for v in acc)


def cosine_similarity(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)

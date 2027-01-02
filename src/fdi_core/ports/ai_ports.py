"""Hexagonal Port protocols for the 4-Endpoint Sovereign HTTPS AI Plane (zero vendor SDKs)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

EndpointRole = Literal["PARSER", "LLM", "VLM", "EMBEDDING"]
ReadinessState = Literal["COLD", "WARMING", "READY", "ERROR"]
StatementType = Literal["BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW", "NOTES_TABLE", "OTHER"]


@dataclass(frozen=True)
class AiEndpointConfig:
    tenant_id: str
    endpoint_role: EndpointRole
    provider_type: str
    endpoint_url: str
    model_id: str
    api_key: str
    hmac_secret: str | None = None
    timeout_s: int = 120
    max_cold_start_wait_s: int = 180
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EndpointStatus:
    role: EndpointRole
    model_id: str
    readiness: ReadinessState
    last_warmed_at: str | None = None
    last_latency_ms: float | None = None
    last_error: str | None = None


@dataclass(frozen=True)
class CellBBox:
    page_no: int
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True)
class ParsedTableRow:
    row_ref: str
    label_orig: str
    period_values: dict[str, str]  # period_label -> exact decimal string
    bbox: CellBBox | None = None
    table_row_id: str | None = None  # Real UUID from fdi_core.fin_table_rows.id


@dataclass(frozen=True)
class ParsedTable:
    table_ref: str
    statement_type: Literal["BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW", "NOTES_TABLE", "OTHER"]
    pages: tuple[int, ...]
    currency: str
    scale: str  # decimal string e.g. "1" or "1000"
    periods: tuple[str, ...]
    rows: tuple[ParsedTableRow, ...]


@dataclass(frozen=True)
class ParsedPage:
    page_no: int
    page_type: str
    text: str
    has_text_layer: bool = True
    hidden_text_flagged: bool = False


@dataclass(frozen=True)
class ParsedDocumentAST:
    page_count: int
    language: str
    integrity_status: Literal["CLEAN", "INJECTION_FLAGGED", "QUARANTINED"]
    pages: tuple[ParsedPage, ...]
    tables: tuple[ParsedTable, ...]
    chunks_processed: int = 1


@dataclass(frozen=True)
class RowMappingCandidate:
    row_ref: str
    field_id: str
    confidence: float
    rationale: str = ""


@dataclass(frozen=True)
class LLMInvocationResult:
    task: str
    model_id: str
    prompt_version: int
    prompt_sha256: str
    parsed_json: dict[str, Any]
    repair_attempts: int = 0
    elapsed_ms: float = 0.0


@dataclass(frozen=True)
class EmbeddingResult:
    model_id: str
    dimensions: int
    vectors: tuple[tuple[float, ...], ...]
    elapsed_ms: float = 0.0


class ColdStartError(RuntimeError):
    """Raised on transport/502/503/504/timeout cold-start errors (NEVER appended to LLM prompts)."""

    def __init__(self, role: EndpointRole, detail: str, retry_after_s: int = 15) -> None:
        super().__init__(detail)
        self.role = role
        self.detail = detail
        self.retry_after_s = retry_after_s


class SchemaRepairExhaustedError(RuntimeError):
    """Raised when LLM JSON schema validation fails after bounded repair retries."""


class DocumentParserPort(Protocol):
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float: ...

    def parse_document(
        self,
        config: AiEndpointConfig,
        *,
        document_bytes: bytes,
        mime_type: str,
        filename: str,
        page_chunk_size: int = 25,
        correlation_id: str | None = None,
    ) -> ParsedDocumentAST: ...


class LLMProviderPort(Protocol):
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float: ...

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
    ) -> LLMInvocationResult: ...


class VLMProviderPort(Protocol):
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float: ...

    def extract_scanned_page(
        self,
        config: AiEndpointConfig,
        *,
        page_no: int,
        image_b64: str,
        json_schema: dict[str, Any],
        correlation_id: str | None = None,
    ) -> LLMInvocationResult: ...


class EmbeddingProviderPort(Protocol):
    def probe_health(self, config: AiEndpointConfig, *, correlation_id: str | None = None) -> float: ...

    def embed_texts(
        self,
        config: AiEndpointConfig,
        *,
        texts: list[str],
        correlation_id: str | None = None,
    ) -> EmbeddingResult: ...

"""Contratos do processamento de documentos, sem comandos ou caminhos remotos."""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
DocumentKind = Literal["pdf", "image"]


class ClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    capabilities: list[DocumentKind] = Field(min_length=1, max_length=2)


class LeaseIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lease_id: str = Field(min_length=20, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    source_sha256: Digest


class ComputeJob(LeaseIdentity):
    protocol_version: Literal[1] = 1
    job_id: Digest
    expires_at: datetime
    kind: DocumentKind
    size_bytes: int = Field(gt=0, le=20_000_000)
    limits: dict[str, int | float]


class ExtractedPage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    page: int = Field(ge=1, le=200)
    route: Literal["text", "empty", "ocr"]
    text: str = Field(max_length=2_000_000)
    confidence: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    warning: Literal["no_embedded_image"] | None = None


class CompleteRequest(LeaseIdentity):
    pages: list[ExtractedPage] = Field(default_factory=list, max_length=200)
    error: (
        Literal[
            "timeout",
            "parser_failure",
            "dependency",
            "ocr_dependency",
            "ocr_failure",
            "invalid",
            "encrypted",
            "page_limit",
            "character_limit",
            "pixels",
            "image_limit",
            "image_type",
            "image_frames",
            "invalid_output",
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def result_or_failure(self) -> Self:
        if bool(self.pages) != (self.error is None):
            raise ValueError("Informe páginas ou um código de falha.")
        return self

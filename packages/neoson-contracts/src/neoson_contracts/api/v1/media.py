"""Contratos de entrada/saída para ativos de mídia."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MediaSource = Literal["whatsapp", "generated", "edited"]


class MediaAssetResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9]+$")
    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]{64}$")
    mime_type: str = Field(min_length=3, max_length=128)
    file_name: str = Field(min_length=1, max_length=160)
    kind: str = Field(min_length=1, max_length=40)
    size_bytes: int = Field(gt=0, le=20_000_000)


class MediaMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mime_type: str = Field(min_length=3, max_length=128)
    file_name: str = Field(min_length=1, max_length=160)
    source: MediaSource = "whatsapp"


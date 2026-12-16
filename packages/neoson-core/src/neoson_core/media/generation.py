"""Porta de geração/edição de imagens no núcleo de mídia."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class TextRegion:
    """Região normalizada onde uma legenda pode caber sem cobrir o assunto."""

    x: float
    y: float
    width: float
    height: float


class ImageProviderError(RuntimeError):
    """O fornecedor não conseguiu gerar ou editar a imagem."""


class ImageProvider(Protocol):
    async def generate(self, prompt: str, count: int) -> list[bytes]: ...

    async def edit(self, source: bytes, prompt: str) -> bytes: ...


class StickerVision(Protocol):
    async def place(self, source: bytes, caption: str) -> tuple[float, float]: ...


class TextRegionFinder(Protocol):
    async def analyze(self, source: bytes, caption: str) -> tuple[TextRegion, ...]:
        """Regiões livres da foto onde a legenda cabe."""
        ...

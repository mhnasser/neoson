"""Porta de geração/edição de imagens no núcleo de mídia."""

from typing import Protocol


class ImageProviderError(RuntimeError):
    """O fornecedor não conseguiu gerar ou editar a imagem."""


class ImageProvider(Protocol):
    async def generate(self, prompt: str, count: int) -> list[bytes]: ...

    async def edit(self, source: bytes, prompt: str) -> bytes: ...


class StickerVision(Protocol):
    async def place(self, source: bytes, caption: str) -> tuple[float, float]: ...

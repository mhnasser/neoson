"""Porta de geraÃ§Ã£o/ediÃ§Ã£o de imagens no nÃºcleo de mÃ­dia."""

from typing import Protocol


class ImageProviderError(RuntimeError):
    """O fornecedor nÃ£o conseguiu gerar ou editar a imagem."""


class ImageProvider(Protocol):
    async def generate(self, prompt: str, count: int) -> list[bytes]: ...

    async def edit(self, source: bytes, prompt: str) -> bytes: ...


class StickerVision(Protocol):
    async def place(self, source: bytes, caption: str) -> tuple[float, float]: ...

    async def review(
        self, preview: bytes, caption: str
    ) -> tuple[bool, float, float]: ...

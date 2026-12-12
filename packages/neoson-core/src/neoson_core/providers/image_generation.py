"""Porta de geração/edição de imagens, sem acoplar o motor a um fornecedor."""

from typing import Protocol


class ImageProviderError(RuntimeError):
    """O fornecedor não conseguiu gerar ou editar a imagem."""


class ImageProvider(Protocol):
    async def generate(self, prompt: str, count: int) -> list[bytes]: ...

    async def edit(self, source: bytes, prompt: str) -> bytes: ...


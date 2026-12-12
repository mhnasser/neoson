"""Adaptador opcional de imagens da OpenAI."""

import base64
import io
from typing import Any

from openai import AsyncOpenAI

from neoson_core.providers.image_generation import ImageProviderError


class OpenAIImageProvider:
    def __init__(self, client: AsyncOpenAI, model: str) -> None:
        self._client = client
        self._model = model

    @classmethod
    def from_api_key(
        cls, api_key: str, model: str, timeout_seconds: float
    ) -> "OpenAIImageProvider":
        return cls(AsyncOpenAI(api_key=api_key, timeout=timeout_seconds), model)

    async def generate(self, prompt: str, count: int) -> list[bytes]:
        try:
            response = await self._client.images.generate(
                model=self._model,
                prompt=prompt,
                n=count,
                size="1024x1024",
                response_format="b64_json",
            )
            return [
                _decode(item.b64_json)
                for item in (response.data or [])
                if item.b64_json
            ]
        except Exception as error:
            raise ImageProviderError("O provedor não gerou as imagens.") from error

    async def edit(self, source: bytes, prompt: str) -> bytes:
        try:
            response = await self._client.images.edit(
                model=self._model,
                image=io.BytesIO(source),
                prompt=prompt,
                size="1024x1024",
                response_format="b64_json",
            )
            item = next(
                (item for item in (response.data or []) if item.b64_json), None
            )
            if item is None:
                raise ImageProviderError("O provedor não devolveu uma imagem.")
            return _decode(item.b64_json)
        except ImageProviderError:
            raise
        except Exception as error:
            raise ImageProviderError("O provedor não editou a imagem.") from error


def _decode(value: Any) -> bytes:
    if not isinstance(value, str) or not value:
        raise ImageProviderError("O provedor devolveu uma imagem inválida.")
    try:
        return base64.b64decode(value, validate=True)
    except ValueError:
        raise ImageProviderError("O provedor devolveu uma imagem inválida.") from None

from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace
from typing import Any, cast

from openai import AsyncOpenAI

from neoson_core.providers.openai_images import OpenAIImageProvider


class FakeImages:
    def __init__(self) -> None:
        self.generate_calls: list[dict[str, Any]] = []
        self.edit_calls: list[dict[str, Any]] = []

    async def generate(self, **kwargs: Any) -> Any:
        self.generate_calls.append(kwargs)
        encoded = base64.b64encode(b"image").decode()
        return SimpleNamespace(
            data=[SimpleNamespace(b64_json=encoded) for _ in range(kwargs["n"])]
        )

    async def edit(self, **kwargs: Any) -> Any:
        self.edit_calls.append(kwargs)
        return SimpleNamespace(
            data=[SimpleNamespace(b64_json=base64.b64encode(b"edited").decode())]
        )


class FakeClient:
    def __init__(self, images: FakeImages) -> None:
        self.images = images


def test_generation_chunks_current_api_limit_without_legacy_response_format() -> None:
    images = FakeImages()
    provider = OpenAIImageProvider(
        cast(AsyncOpenAI, FakeClient(images)), "gpt-image-2.5-sunburst"
    )

    result = asyncio.run(provider.generate("monkey", 12))

    assert result == [b"image"] * 12
    assert [call["n"] for call in images.generate_calls] == [10, 2]
    assert all("response_format" not in call for call in images.generate_calls)


def test_edit_uses_base64_default_for_current_api() -> None:
    images = FakeImages()
    provider = OpenAIImageProvider(
        cast(AsyncOpenAI, FakeClient(images)), "gpt-image-2.5-sunburst"
    )

    assert asyncio.run(provider.edit(b"source", "remove background")) == b"edited"
    assert "response_format" not in images.edit_calls[0]

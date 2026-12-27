from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace
from typing import Any, cast

from openai import AsyncOpenAI

from neoson_core.providers.openai_images import OpenAIImageProvider, OpenAIStickerVision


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


class FakeResponses:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return SimpleNamespace(
            output_text='{"safe_regions":[{"x":0.1,"y":0.75,"width":0.8,"height":0.2}]}'
        )


class FakeVisionClient:
    def __init__(self, responses: FakeResponses) -> None:
        self.responses = responses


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
    assert images.edit_calls[0]["image"].name == "input.png"
    assert images.edit_calls[0]["size"] == "auto"


def test_vision_analyzes_safe_regions_with_structured_output() -> None:
    responses = FakeResponses()
    vision = OpenAIStickerVision(
        cast(AsyncOpenAI, FakeVisionClient(responses)), "gpt-4.1-mini"
    )

    regions = asyncio.run(vision.analyze(b"\x89PNG image", "Oi"))

    assert len(regions) == 1
    assert regions[0].y == 0.75 and regions[0].width == 0.8
    assert responses.calls[0]["text"]["format"]["name"] == "sticker_regions"

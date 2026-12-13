import asyncio
import io
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from neoson_core.engine.tools import ToolContext
from neoson_core.media.assets import MediaAssetStore
from neoson_core.media.stickers import render_sticker
from neoson_core.tools.media import (
    StickerBatch,
    StickerBatchArguments,
    StickerCreate,
    StickerCreateArguments,
)
from neoson_gateway.app import create_app

TOKEN = "media-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def png_bytes() -> bytes:
    image = pytest.importorskip("PIL.Image").new("RGBA", (80, 40), (20, 120, 240, 255))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_assets_are_hashed_deduplicated_and_read_back(tmp_path: Path) -> None:
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    first = store.save(png_bytes(), mime_type="image/png", file_name="foto.png")
    again = store.save(png_bytes(), mime_type="image/png", file_name="outra.png")

    assert first.id == again.id
    assert store.read(first.id) == png_bytes()
    assert store.get("f" * 32) is None


def test_sticker_renderer_outputs_transparent_512_webp() -> None:
    data = render_sticker(png_bytes(), caption="olá")
    image = pytest.importorskip("PIL.Image").open(io.BytesIO(data))

    assert image.format == "WEBP"
    assert image.size == (512, 512)
    assert image.mode == "RGBA"
    assert len(data) <= 100 * 1024


def test_sticker_renderer_compresses_complex_images_under_whatsapp_limit() -> None:
    image_type = pytest.importorskip("PIL.Image")
    image = image_type.effect_noise((512, 512), 100).convert("RGBA")
    source = io.BytesIO()
    image.save(source, format="PNG")

    data = render_sticker(source.getvalue())

    assert len(data) <= 100 * 1024


def test_sticker_tools_persist_outputs_for_the_run(tmp_path: Path) -> None:
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    source = store.save(png_bytes(), mime_type="image/png", file_name="foto.png")
    context = ToolContext(uuid4(), uuid4())

    result = asyncio.run(
        StickerCreate(store).run(
            StickerCreateArguments(asset_id=source.id, caption="NeoSon"), context
        )
    )

    assert result.data["kind"] == "sticker"
    assert len(store.outputs_for_run(str(context.run_id))) == 1


class FakeImageProvider:
    async def generate(self, prompt: str, count: int) -> list[bytes]:
        return [png_bytes() for _ in range(count)]

    async def edit(self, source: bytes, prompt: str) -> bytes:
        return source


def test_sticker_batch_creates_exactly_requested_count(tmp_path: Path) -> None:
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    context = ToolContext(uuid4(), uuid4())
    result = asyncio.run(
        StickerBatch(store, FakeImageProvider()).run(
            StickerBatchArguments(prompt="macacos alegres", count=3), context
        )
    )

    assert len(cast(list[str], result.data["asset_ids"])) == 3
    assert len(store.outputs_for_run(str(context.run_id))) == 3


def test_media_upload_and_download_are_authenticated(tmp_path: Path) -> None:
    from neoson_core.engine import EchoEngine

    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    client = TestClient(create_app(EchoEngine(), TOKEN, media_store=store))
    response = client.post(
        "/api/v1/media/assets",
        content=png_bytes(),
        headers={
            **AUTH,
            "Content-Type": "image/png",
            "X-Neoson-Mime": "image/png",
            "X-Neoson-Name": "foto.png",
        },
    )

    assert response.status_code == 201
    asset_id = response.json()["id"]
    downloaded = client.get(f"/api/v1/media/assets/{asset_id}", headers=AUTH)
    assert downloaded.status_code == 200
    assert downloaded.content == png_bytes()
    assert client.get(f"/api/v1/media/assets/{asset_id}").status_code == 401

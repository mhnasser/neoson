import asyncio
import io
from pathlib import Path
from typing import Any, cast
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
    StickerOverlay,
    StickerTextBlock,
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


def test_captioned_sticker_uses_large_text_and_adapts_to_source_ratio() -> None:
    image_type = pytest.importorskip("PIL.Image")
    portrait = image_type.new("RGBA", (300, 420), (120, 180, 230, 255))
    landscape = image_type.new("RGBA", (640, 420), (230, 180, 120, 255))

    portrait_output = image_type.open(
        io.BytesIO(render_sticker(_png(portrait), caption="Quer brigar?"))
    )
    landscape_output = image_type.open(
        io.BytesIO(render_sticker(_png(landscape), caption="boa noite, filhinhas!"))
    )

    dark_pixels = [
        pixel
        for pixel in portrait_output.crop((0, 350, 512, 512)).getdata()
        if pixel[3] and max(pixel[:3]) < 80
    ]
    assert len(dark_pixels) > 100
    portrait_box = portrait_output.getbbox()
    landscape_box = landscape_output.getbbox()
    assert portrait_box and 0 < portrait_box[0] < portrait_box[2] <= 512
    assert landscape_box and landscape_box[2] - landscape_box[0] >= 480


def _png(image: Any) -> bytes:
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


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
    assert not result.unmetered


def test_sticker_layers_combine_photos_and_two_text_blocks(tmp_path: Path) -> None:
    image_type = pytest.importorskip("PIL.Image")
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    base = image_type.new("RGBA", (512, 512), "blue")
    overlay = image_type.new("RGBA", (100, 100), "red")
    primary = store.save(_png(base), mime_type="image/png", file_name="base.png")
    extra = store.save(_png(overlay), mime_type="image/png", file_name="extra.png")
    context = ToolContext(uuid4(), uuid4())
    result = asyncio.run(
        StickerCreate(store).run(
            StickerCreateArguments(
                asset_id=primary.id,
                overlays=[StickerOverlay(asset_id=extra.id, x=0.25, y=0.25)],
                text_blocks=[
                    StickerTextBlock(text="FOI MAL", x=0.75, y=0.4),
                    StickerTextBlock(text="TDAH BATEU", x=0.75, y=0.65),
                ],
            ),
            context,
        )
    )

    assert result.data["kind"] == "sticker"
    output = image_type.open(io.BytesIO(store.read(cast(str, result.data["asset_id"]))))
    assert output.size == (512, 512)
    assert output.getpixel((128, 128))[0] > output.getpixel((128, 128))[2]
    assert len(store.outputs_for_run(str(context.run_id))) == 1


def test_caption_with_overlay_goes_to_a_band_without_covering_photos(
    tmp_path: Path,
) -> None:
    image_type = pytest.importorskip("PIL.Image")
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    base = image_type.new("RGBA", (512, 512), "blue")
    overlay = image_type.new("RGBA", (120, 120), "red")
    primary = store.save(_png(base), mime_type="image/png", file_name="base.png")
    extra = store.save(_png(overlay), mime_type="image/png", file_name="extra.png")
    result = asyncio.run(
        StickerCreate(store).run(
            StickerCreateArguments(
                asset_id=primary.id,
                caption="Bom dia grupo",
                overlays=[StickerOverlay(asset_id=extra.id, x=0.5, y=0.9)],
            ),
            ToolContext(uuid4(), uuid4()),
        )
    )

    output = image_type.open(io.BytesIO(store.read(cast(str, result.data["asset_id"]))))
    pixels = output.convert("RGB").getdata()
    red = sum(1 for r, g, b in pixels if r > 200 and g < 60 and b < 60)
    # A foto extra encolhe com o cartão, mas continua visível por inteiro.
    assert red > 120 * 120 * 0.4
    assert not result.unmetered


def test_sticker_create_rejects_bad_layers_before_paid_edits(tmp_path: Path) -> None:
    class CountingProvider(FakeImageProvider):
        calls = 0

        async def edit(self, source: bytes, prompt: str) -> bytes:
            CountingProvider.calls += 1
            return source

    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    primary = store.save(png_bytes(), mime_type="image/png", file_name="base.png")
    result = asyncio.run(
        StickerCreate(store, CountingProvider()).run(
            StickerCreateArguments(
                asset_id=primary.id,
                edit_prompt="adicione um chapéu",
                overlays=[StickerOverlay(asset_id="f" * 64, x=0.5, y=0.5)],
            ),
            ToolContext(uuid4(), uuid4()),
        )
    )

    assert result.summary == "Não encontrei uma foto adicional."
    assert CountingProvider.calls == 0


class FakeStickerVision:
    def __init__(self) -> None:
        self.reviewed: list[bytes] = []

    async def place(self, source: bytes, caption: str) -> tuple[float, float]:
        return 0.5, 0.4

    async def review(self, preview: bytes, caption: str) -> tuple[bool, float, float]:
        self.reviewed.append(preview)
        return len(self.reviewed) == 2, 0.5, 0.85


def test_sticker_auto_composition_reviews_and_repositions(tmp_path: Path) -> None:
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    source = store.save(png_bytes(), mime_type="image/png", file_name="foto.png")
    context = ToolContext(uuid4(), uuid4())
    vision = FakeStickerVision()

    result = asyncio.run(
        StickerCreate(store, vision=vision).run(
            StickerCreateArguments(asset_id=source.id, caption="Quer brigar?"), context
        )
    )

    assert result.data["kind"] == "sticker"
    assert len(vision.reviewed) == 2
    assert vision.reviewed[0] != vision.reviewed[1]
    assert len(store.outputs_for_run(str(context.run_id))) == 1
    assert store.read(cast(str, result.data["asset_id"])) == vision.reviewed[1]
    assert result.unmetered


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
    assert result.unmetered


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

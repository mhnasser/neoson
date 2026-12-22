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


PHOTO = (90, 140, 200, 255)


def _regions(data: bytes) -> tuple[Any, Any, Any]:
    """Caixa da figurinha, caixa da foto (cor PHOTO) e máscara dos pixels escuros."""
    image_type = pytest.importorskip("PIL.Image")
    chops = pytest.importorskip("PIL.ImageChops")
    image = image_type.open(io.BytesIO(data)).convert("RGBA")
    opaque = image.getchannel("A").point(lambda a: 255 if a > 200 else 0)
    rgb = image.convert("RGB")
    solid = image_type.new("RGB", image.size, PHOTO[:3])
    photo = (
        chops.difference(rgb, solid).convert("L").point(lambda v: 255 if v < 12 else 0)
    )
    dark = rgb.convert("L").point(lambda v: 255 if v < 60 else 0)
    return (
        opaque.getbbox(),
        chops.multiply(photo, opaque).getbbox(),
        chops.multiply(dark, opaque),
    )


def test_band_layout_matches_photo_width_and_keeps_text_off_the_photo() -> None:
    image_type = pytest.importorskip("PIL.Image")
    data = render_sticker(
        _png(image_type.new("RGBA", (640, 420), PHOTO)),
        caption_top="Quando chega sexta",
        caption="EU:",
        layout="band",
    )

    card, photo, dark = _regions(data)
    assert (card[0], card[2]) == (photo[0], photo[2])
    assert card[1] < photo[1] and card[3] > photo[3]
    assert dark.getbbox() is not None
    assert dark.crop(photo).getbbox() is None


@pytest.mark.parametrize("theme, light", [("white", True), ("black", False)])
def test_band_theme_colors_the_band(theme: str, light: bool) -> None:
    image_type = pytest.importorskip("PIL.Image")
    data = render_sticker(
        _png(image_type.new("RGBA", (640, 420), PHOTO)),
        caption="Bom dia grupo",
        layout="band",
        theme=cast(Any, theme),
    )

    card, _, _ = _regions(data)
    pixel = (
        image_type.open(io.BytesIO(data)).convert("RGB").getpixel((256, card[3] - 4))
    )
    assert (min(pixel) > 230) if light else (max(pixel) < 40)


def test_auto_layout_puts_portrait_text_in_a_side_panel() -> None:
    image_type = pytest.importorskip("PIL.Image")
    data = render_sticker(
        _png(image_type.new("RGBA", (900, 1600), PHOTO)), caption="quero Tete neça"
    )

    card, photo, dark = _regions(data)
    assert (photo[1], photo[3]) == (card[1], card[3])
    assert dark.getbbox()[0] >= photo[2]


def test_meme_layout_writes_outlined_text_on_the_photo() -> None:
    image_type = pytest.importorskip("PIL.Image")
    data = render_sticker(
        _png(image_type.new("RGBA", (600, 600), PHOTO)),
        caption_top="Tralalero",
        caption="Tralala",
        layout="meme",
    )

    card, photo, dark = _regions(data)
    assert card == photo
    assert dark.crop(photo).getbbox() is not None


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
                layout="band",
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
    def __init__(self, y: float) -> None:
        self.y = y
        self.calls = 0

    async def place(self, source: bytes, caption: str) -> tuple[float, float]:
        self.calls += 1
        return 0.5, self.y


@pytest.mark.parametrize("y, on_top", [(0.2, True), (0.8, False)])
def test_meme_caption_goes_where_vision_finds_room(
    tmp_path: Path, y: float, on_top: bool
) -> None:
    image_type = pytest.importorskip("PIL.Image")
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    source = store.save(
        _png(image_type.new("RGBA", (512, 512), PHOTO)),
        mime_type="image/png",
        file_name="foto.png",
    )
    vision = FakeStickerVision(y)

    result = asyncio.run(
        StickerCreate(store, vision=vision).run(
            StickerCreateArguments(
                asset_id=source.id, caption="Tralala", layout="meme"
            ),
            ToolContext(uuid4(), uuid4()),
        )
    )

    _, _, dark = _regions(store.read(cast(str, result.data["asset_id"])))
    assert (dark.getbbox()[3] < 256) is on_top
    assert vision.calls == 1 and result.unmetered


def test_band_caption_does_not_call_vision(tmp_path: Path) -> None:
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    source = store.save(png_bytes(), mime_type="image/png", file_name="foto.png")
    vision = FakeStickerVision(0.2)

    result = asyncio.run(
        StickerCreate(store, vision=vision).run(
            StickerCreateArguments(
                asset_id=source.id, caption="Quer brigar?", layout="band"
            ),
            ToolContext(uuid4(), uuid4()),
        )
    )

    assert result.data["kind"] == "sticker"
    assert vision.calls == 0 and not result.unmetered


@pytest.mark.parametrize("remove, cuts", [(None, 1), (False, 0), (True, 1)])
def test_sticker_create_cuts_out_by_default_and_keeps_background_on_request(
    tmp_path: Path, remove: bool | None, cuts: int
) -> None:
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    source = store.save(png_bytes(), mime_type="image/png", file_name="foto.png")
    calls: list[bytes] = []

    def cutout(data: bytes) -> bytes:
        calls.append(data)
        return data

    result = asyncio.run(
        StickerCreate(store, cutout=cutout).run(
            StickerCreateArguments(
                asset_id=source.id, caption="caba safado", remove_background=remove
            ),
            ToolContext(uuid4(), uuid4()),
        )
    )

    assert result.data["kind"] == "sticker"
    assert len(calls) == cuts and not result.unmetered


def test_sticker_create_without_cutout_keeps_default_and_refuses_explicit_request(
    tmp_path: Path,
) -> None:
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    source = store.save(png_bytes(), mime_type="image/png", file_name="foto.png")
    tool, context = StickerCreate(store), ToolContext(uuid4(), uuid4())

    plain = asyncio.run(tool.run(StickerCreateArguments(asset_id=source.id), context))
    asked = asyncio.run(
        tool.run(
            StickerCreateArguments(asset_id=source.id, remove_background=True),
            context,
        )
    )

    assert plain.data["kind"] == "sticker"
    assert asked.summary == "A remoção de fundo está desativada na configuração."


def test_birefnet_cutout_masks_and_crops_to_the_subject() -> None:
    np = pytest.importorskip("numpy")
    image_type = pytest.importorskip("PIL.Image")
    from neoson_core.media.cutout import BiRefNetCutout

    class FakeSession:
        def get_inputs(self) -> list[Any]:
            entry = {"name": "input_image", "shape": [1, 3, 512, 512]}
            return [type("Input", (), entry)()]

        def run(self, _: object, feed: dict[str, Any]) -> list[Any]:
            assert feed["input_image"].shape == (1, 3, 512, 512)
            assert feed["input_image"].dtype == np.float32
            logits = np.full((1, 1, 512, 512), -20.0, dtype=np.float32)
            logits[0, 0, 128:384, 128:384] = 20.0
            return [logits]

    cutout = BiRefNetCutout(Path("modelo.onnx"))
    cutout._session = FakeSession()
    image = image_type.open(
        io.BytesIO(cutout(_png(image_type.new("RGB", (400, 200), PHOTO))))
    )

    assert image.mode == "RGBA"
    assert abs(image.width - 200) <= 4 and abs(image.height - 100) <= 4
    assert image.getpixel((image.width // 2, image.height // 2))[3] == 255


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

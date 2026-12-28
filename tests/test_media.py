import asyncio
import io
import shutil
import sys
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from neoson_core.engine.tools import ToolContext
from neoson_core.media.assets import MediaAssetStore
from neoson_core.media.generation import ImageProviderError, TextRegion
from neoson_core.media.stickers import (
    StickerError,
    render_animated_sticker,
    render_sticker,
)
from neoson_core.media.studio import StudioDraftStore
from neoson_core.tools.media import (
    StickerBatch,
    StickerBatchArguments,
    StickerCreate,
    StickerCreateArguments,
    StickerOverlay,
    StickerTextBlock,
)
from neoson_core.tools.media_studio import PhotoStudio, PhotoStudioArguments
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
        _png(image_type.new("RGBA", (900, 1600), PHOTO)),
        caption="quero Tete neça",
        layout="auto",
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


def framed_photo() -> bytes:
    """Assunto vermelho no meio de um fundo verde."""
    image = pytest.importorskip("PIL.Image").new("RGB", (100, 100), "lime")
    image.paste("red", (25, 25, 75, 75))
    return _png(image)


def center_cut(data: bytes, *, crop: bool = True) -> bytes:
    """Faz o papel do recorte: só a metade central é o assunto."""
    image_type = pytest.importorskip("PIL.Image")
    with image_type.open(io.BytesIO(data)) as opened:
        image = opened.convert("RGB")
    w, h = image.size
    box = (w // 4, h // 4, 3 * w // 4, 3 * h // 4)
    mask = image_type.new("L", image.size, 0)
    mask.paste(255, box)
    image.putalpha(mask)
    return _png(image.crop(box) if crop else image)


def green_and_red(image: Any) -> tuple[int, int]:
    colors = image.convert("RGB").getcolors(1 << 24)
    return (
        sum(n for n, (r, g, b) in colors if g > 150 and r < 100 and b < 100),
        sum(n for n, (r, g, b) in colors if r > 150 and g < 100 and b < 100),
    )


@pytest.mark.parametrize("keep", [False, True])
def test_an_extra_photo_enters_the_sticker_cut_out_unless_asked(
    tmp_path: Path, keep: bool
) -> None:
    image_type = pytest.importorskip("PIL.Image")
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    base = store.save(
        _png(image_type.new("RGB", (512, 512), "blue")), mime_type="image/png"
    )
    extra = store.save(framed_photo(), mime_type="image/png")
    layer = StickerOverlay(asset_id=extra.id, x=0.5, y=0.5, keep_background=keep)
    result = asyncio.run(
        StickerCreate(store, cutout=center_cut).run(
            StickerCreateArguments(asset_id=base.id, overlays=[layer]),
            ToolContext(uuid4(), uuid4()),
        )
    )
    image = image_type.open(io.BytesIO(store.read(cast(str, result.data["asset_id"]))))
    green, red = green_and_red(image)
    assert red > 1000
    assert (green > 1000) is keep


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


def test_birefnet_cutout_masks_crops_and_reuses_the_last_cuts() -> None:
    np = pytest.importorskip("numpy")
    image_type = pytest.importorskip("PIL.Image")
    from neoson_core.media.cutout import BiRefNetCutout

    class FakeSession:
        runs = 0

        def get_inputs(self) -> list[Any]:
            entry = {"name": "input_image", "shape": [1, 3, 512, 512]}
            return [type("Input", (), entry)()]

        def run(self, _: object, feed: dict[str, Any]) -> list[Any]:
            self.runs += 1
            assert feed["input_image"].shape == (1, 3, 512, 512)
            assert feed["input_image"].dtype == np.float32
            logits = np.full((1, 1, 512, 512), -20.0, dtype=np.float32)
            logits[0, 0, 128:384, 128:384] = 20.0
            return [logits]

    cutout = BiRefNetCutout(Path("modelo.onnx"))
    cutout._session = FakeSession()
    photo = _png(image_type.new("RGB", (400, 200), PHOTO))
    image = image_type.open(io.BytesIO(cutout(photo)))

    assert image.mode == "RGBA"
    assert abs(image.width - 200) <= 4 and abs(image.height - 100) <= 4
    assert image.getpixel((image.width // 2, image.height // 2))[3] == 255
    # Trocar só o texto ou o tamanho repete a mesma foto: não recorta de novo.
    assert cutout(photo) == cutout(photo)
    assert cutout._session.runs == 1
    assert image_type.open(io.BytesIO(cutout(photo, crop=False))).size == (400, 200)
    assert cutout._session.runs == 2

    turned = image_type.new("RGB", (400, 200), PHOTO)
    exif = turned.getexif()
    exif[0x0112] = 6
    output = io.BytesIO()
    turned.save(output, format="JPEG", exif=exif)
    whole = cutout(output.getvalue(), crop=False)
    assert image_type.open(io.BytesIO(whole)).size == (200, 400)


class Studio:
    """Studio com recorte falso: o sujeito é o retângulo central da foto."""

    def __init__(self, tmp_path: Path, vision: Any = None, cutout: bool = True) -> None:
        self.db = tmp_path / "db.sqlite"
        self.store = MediaAssetStore(self.db, tmp_path / "media")
        self.session = uuid4()
        self.vision = vision
        self.cuts = 0
        self.cutout = self._cut if cutout else None

    def _cut(self, data: bytes, *, crop: bool = True) -> bytes:
        self.cuts += 1
        return center_cut(data, crop=crop)

    def photo(self, size: tuple[int, int], color: Any = PHOTO) -> str:
        image_type = pytest.importorskip("PIL.Image")
        output = io.BytesIO()
        image_type.new("RGB", size, color).save(output, format="JPEG")
        return self.store.save(
            output.getvalue(), mime_type="image/jpeg", file_name="foto.jpg"
        ).id

    def do(self, run_id: Any = None, **arguments: Any) -> Any:
        # Ferramenta e rascunho novos a cada passo, como depois de um reinício.
        studio = PhotoStudio(
            self.store, StudioDraftStore(self.db), None, self.vision, self.cutout
        )
        return asyncio.run(
            studio.run(
                PhotoStudioArguments(**arguments),
                ToolContext(run_id or uuid4(), self.session),
            )
        )

    def image(self, result: Any) -> Any:
        image_type = pytest.importorskip("PIL.Image")
        image = image_type.open(io.BytesIO(self.store.read(result.data["asset_id"])))
        assert image.format in ("PNG", "WEBP")
        return image.convert("RGBA")


def test_studio_keeps_the_draft_across_restarts_and_undoes(tmp_path: Path) -> None:
    studio = Studio(tmp_path)
    studio.do(operation="start", asset_id=studio.photo((300, 600), "blue"))
    layered = studio.image(
        studio.do(operation="add_layer", asset_id=studio.photo((80, 80), "red"))
    )
    assert layered.size == (512, 1024)
    assert layered.getpixel((256, 512))[0] > 200

    undone = studio.do(operation="undo")
    assert studio.image(undone).getpixel((256, 512))[2] > 200
    assert "Desfiz" in undone.summary
    assert "Não há alteração" in studio.do(operation="undo").summary


def test_studio_cuts_out_an_added_photo_unless_it_should_enter_whole(
    tmp_path: Path,
) -> None:
    studio = Studio(tmp_path)
    studio.do(operation="start", asset_id=studio.photo((400, 400), "blue"))
    extra = studio.store.save(framed_photo(), mime_type="image/png").id
    green, red = green_and_red(
        studio.image(studio.do(operation="add_layer", asset_id=extra))
    )
    assert red > 1000 and green == 0
    studio.do(operation="undo")
    whole = studio.do(operation="add_layer", asset_id=extra, keep_background=True)
    assert green_and_red(studio.image(whole))[0] > 1000
    assert studio.cuts == 1

    # Uma figurinha ou PNG já recortado não passa pelo recorte de novo.
    ready = studio.store.save(
        center_cut(framed_photo(), crop=False), mime_type="image/png"
    )
    assert studio.do(operation="add_layer", asset_id=ready.id).data
    assert studio.cuts == 1


def test_a_photo_taken_upright_stays_upright_everywhere(tmp_path: Path) -> None:
    image_type = pytest.importorskip("PIL.Image")
    turned = image_type.new("RGB", (300, 150), "red")
    exif = turned.getexif()
    exif[0x0112] = 6  # Gravada deitada, com a rotação só nos metadados.
    output = io.BytesIO()
    turned.save(output, format="JPEG", exif=exif)
    photo = output.getvalue()

    def upright(image: Any) -> bool:
        red = image.convert("RGBA").getchannel("R").point(lambda v: 255 * (v > 200))
        left, top, right, bottom = red.getbbox()
        return bool(bottom - top > right - left)

    studio = Studio(tmp_path)
    extra = studio.store.save(photo, mime_type="image/jpeg").id
    assert upright(studio.image(studio.do(operation="start", asset_id=extra)))
    studio.do(operation="start", asset_id=studio.photo((400, 400), "blue"))
    layer = {"operation": "add_layer", "asset_id": extra, "keep_background": True}
    assert upright(studio.image(studio.do(**layer)))
    sticker = image_type.open(io.BytesIO(render_sticker(photo, caption="oi")))
    assert upright(sticker)


def test_studio_survives_a_broken_layer(tmp_path: Path) -> None:
    studio = Studio(tmp_path)
    studio.do(operation="start", asset_id=studio.photo((200, 200)))
    broken = studio.store.save(b"nada", mime_type="image/png", file_name="x.png")
    assert not studio.do(operation="add_layer", asset_id=broken.id).data
    assert studio.do(operation="add_layer", asset_id=studio.photo((50, 50))).data


def test_studio_background_cuts_the_subject_and_keeps_the_framing(
    tmp_path: Path,
) -> None:
    studio = Studio(tmp_path)
    studio.do(operation="start", asset_id=studio.photo((600, 300)))
    result = studio.do(operation="replace_background", background="#00FF00")
    image = studio.image(result)
    assert studio.cuts == 1 and not result.unmetered
    assert image.size == (1024, 512)
    assert image.getpixel((5, 5)) == (0, 255, 0, 255)
    assert image.getpixel((512, 256))[1] < 250


def test_studio_without_cutout_refuses_and_keeps_the_draft(tmp_path: Path) -> None:
    studio = Studio(tmp_path, cutout=False)
    studio.do(operation="start", asset_id=studio.photo((200, 200)))
    refused = studio.do(operation="remove_background")
    assert refused.summary == "A remoção de fundo está desativada na configuração."
    assert studio.do(operation="preview").data["kind"] == "image"


def test_studio_run_delivers_only_the_last_version(tmp_path: Path) -> None:
    studio = Studio(tmp_path)
    run = uuid4()
    studio.do(run, operation="start", asset_id=studio.photo((200, 200)))
    cut = studio.do(run, operation="remove_background")
    outputs = studio.store.outputs_for_run(str(run))
    assert [asset.id for asset in outputs] == [cut.data["asset_id"]]

    final = studio.do(run, operation="finalize", output="sticker")
    outputs = studio.store.outputs_for_run(str(run))
    assert [asset.id for asset in outputs] == [final.data["asset_id"]]
    assert final.data["kind"] == "sticker"
    # O sujeito enche a figurinha, sem a margem transparente do recorte.
    assert studio.image(final).getbbox()[0] < 40
    assert "Não há um studio ativo" in studio.do(operation="preview").summary


class FakeRegionFinder:
    def __init__(self) -> None:
        self.calls = 0

    async def analyze(self, source: bytes, caption: str) -> tuple[TextRegion, ...]:
        self.calls += 1
        return (TextRegion(0, 0, 0.2, 0.1), TextRegion(0.1, 0.05, 0.8, 0.2))


@pytest.mark.parametrize("size", [(300, 600), (600, 300), (400, 400)])
def test_studio_text_stays_inside_the_safe_region(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    chops = pytest.importorskip("PIL.ImageChops")
    vision = FakeRegionFinder()
    studio = Studio(tmp_path, vision)
    before = studio.image(studio.do(operation="start", asset_id=studio.photo(size)))
    after = studio.image(studio.do(operation="text", text="boa noite"))
    left, top, right, bottom = chops.difference(
        before.convert("RGB"), after.convert("RGB")
    ).getbbox()
    w, h = after.size
    assert vision.calls == 1 and max(w, h) == 1024
    assert left >= 0.1 * w - 1 and right <= 0.9 * w + 1
    assert top >= 0.05 * h - 1 and bottom <= 0.25 * h + 1
    assert bottom - top > 30


def test_studio_band_text_is_honored_without_vision(tmp_path: Path) -> None:
    vision = FakeRegionFinder()
    studio = Studio(tmp_path, vision)
    studio.do(operation="start", asset_id=studio.photo((600, 300)))
    result = studio.do(operation="text", text="oi", layout="band", theme="black")
    assert vision.calls == 0 and not result.unmetered
    assert studio.image(result).height > 512


def _fake_ffmpeg(tmp_path: Path, bytes_per_quality: int) -> tuple[list[str], Path]:
    """Grava um arquivo proporcional à qualidade e anota cada tentativa."""
    script, log = tmp_path / "ffmpeg.py", tmp_path / "log.txt"
    script.write_text(
        "import sys\n"
        "args = sys.argv[1:]\n"
        "quality = int(args[args.index('-quality') + 1])\n"
        f"open({str(log)!r}, 'a').write(f'{{quality}} ')\n"
        f"open(args[-1], 'wb').write(b'x' * quality * {bytes_per_quality})\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)], log


def test_animated_sticker_lowers_quality_only_until_it_fits(tmp_path: Path) -> None:
    ffmpeg, log = _fake_ffmpeg(tmp_path, 10)
    assert len(render_animated_sticker(b"gif", ffmpeg=ffmpeg, max_bytes=800)) == 750
    assert log.read_text() == "75 "

    log.unlink()
    assert len(render_animated_sticker(b"gif", ffmpeg=ffmpeg, max_bytes=300)) == 250
    assert log.read_text() == "75 50 25 "

    with pytest.raises(StickerError, match="limite de tamanho"):
        render_animated_sticker(b"gif", ffmpeg=ffmpeg, max_bytes=10)


def test_animated_sticker_puts_the_text_over_every_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image_type = pytest.importorskip("PIL.Image")
    script, copy = tmp_path / "ffmpeg.py", tmp_path / "texto.png"
    script.write_text(
        "import shutil, sys\n"
        "args = sys.argv[1:]\n"
        "inputs = [args[i + 1] for i, a in enumerate(args) if a == '-i']\n"
        "assert '[1:v]overlay' in args[args.index('-filter_complex') + 1]\n"
        f"shutil.copy(inputs[1], {str(copy)!r})\n"
        "open(args[-1], 'wb').write(b'webp')\n",
        encoding="utf-8",
    )
    ffmpeg = [sys.executable, str(script)]
    assert render_animated_sticker(b"gif", caption="tchau", ffmpeg=ffmpeg) == b"webp"
    with image_type.open(copy) as layer:
        assert layer.size == (512, 512)
        left, top, right, bottom = layer.getchannel("A").getbbox()
    assert top > 300 and right - left > 100  # Só o texto, embaixo.

    # A ferramenta repassa o texto pedido em vez de perdê-lo.
    seen: dict[str, Any] = {}

    def render(source: bytes, **options: Any) -> bytes:
        seen.update(options)
        return b"webp"

    monkeypatch.setattr("neoson_core.tools.media.render_animated_sticker", render)
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    clip = store.save(b"mp4", mime_type="video/mp4", file_name="received.gif")
    arguments = StickerCreateArguments(
        asset_id=clip.id, animated=True, caption="tchau", caption_top="oi"
    )
    context = ToolContext(uuid4(), uuid4())
    assert asyncio.run(StickerCreate(store).run(arguments, context)).data
    assert (seen["caption"], seen["caption_top"]) == ("tchau", "oi")


def test_animated_sticker_reports_a_broken_input(tmp_path: Path) -> None:
    script = tmp_path / "ffmpeg.py"
    script.write_text("raise SystemExit(1)", encoding="utf-8")
    with pytest.raises(StickerError, match="figurinha animada"):
        render_animated_sticker(b"x", ffmpeg=[sys.executable, str(script)])


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg não instalado")
def test_animated_sticker_from_a_real_gif_fits_and_keeps_transparency(
    tmp_path: Path,
) -> None:
    image_type = pytest.importorskip("PIL.Image")
    frames = [
        image_type.effect_noise((320, 160), 40 + 20 * i).convert("RGB")
        for i in range(12)
    ]
    source = io.BytesIO()
    frames[0].save(
        source, format="GIF", save_all=True, append_images=frames[1:], duration=100
    )
    data = render_animated_sticker(source.getvalue(), caption="oi")
    image = image_type.open(io.BytesIO(data))
    assert image.format == "WEBP" and image.size == (512, 512) and image.n_frames > 1
    assert len(data) <= 500 * 1024
    assert image.convert("RGBA").getpixel((256, 2))[3] == 0


class FakeImageProvider:
    async def generate(self, prompt: str, count: int) -> list[bytes]:
        return [png_bytes() for _ in range(count)]

    async def edit(self, source: bytes, prompt: str) -> bytes:
        return source


@pytest.mark.parametrize("from_photo", [False, True])
def test_sticker_batch_draws_each_variation_in_its_own_image(
    tmp_path: Path, from_photo: bool
) -> None:
    class Provider(FakeImageProvider):
        prompts: list[str] = []

        async def generate(self, prompt: str, count: int) -> list[bytes]:
            assert count == 1 and not from_photo
            return [await self.edit(png_bytes(), prompt)]

        async def edit(self, source: bytes, prompt: str) -> bytes:
            Provider.prompts.append(prompt)
            if "dormindo" in prompt:
                raise ImageProviderError("O provedor não gerou as imagens.")
            return source

    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    photo = store.save(png_bytes(), mime_type="image/png").id if from_photo else None
    context = ToolContext(uuid4(), uuid4())
    arguments = StickerBatchArguments(
        prompt="macaco alegre",
        variations=["pulando", "dormindo", "comendo banana"],
        source_asset_id=photo,
    )
    result = asyncio.run(StickerBatch(store, Provider()).run(arguments, context))

    assert ["pulando" in p for p in Provider.prompts] == [True, False, False]
    assert all("macaco alegre" in p for p in Provider.prompts)
    # A que falhou não derruba as que já ficaram prontas.
    assert "2 de 3" in result.summary
    assert len(store.outputs_for_run(str(context.run_id))) == 2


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

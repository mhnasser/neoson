"""Safe and deterministic rendering of WhatsApp stickers."""

import io
from collections.abc import Sequence
from pathlib import Path
from subprocess import DEVNULL, PIPE, TimeoutExpired, run
from typing import Any, Literal

from neoson_core.media.generation import TextRegion

Layout = Literal["auto", "band", "side", "meme"]
Theme = Literal["white", "black"]

_THEMES = {
    "white": ((255, 255, 255, 255), (17, 17, 17, 255)),
    "black": ((17, 17, 17, 255), (255, 255, 255, 255)),
}
_PAD = 14


class StickerError(ValueError):
    """Media could not be converted to a sticker."""


def open_upright(source: bytes) -> Any:
    """RGBA em pé: o celular pode gravar deitado e deixar o giro nos metadados."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(source)) as opened:
        return ImageOps.exif_transpose(opened).convert("RGBA")


def render_sticker(
    source: bytes,
    *,
    caption: str | None = None,
    caption_top: str | None = None,
    layout: Layout = "meme",
    theme: Theme = "white",
    text_blocks: Sequence[tuple[str, float, float]] = (),
    overlays: Sequence[tuple[bytes, float, float, float]] = (),
    size: int = 512,
    max_bytes: int = 100 * 1024,
) -> bytes:
    """`caption_top` fica em cima e `caption` embaixo; `layout` escolhe o estilo."""
    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageFont
    except ImportError:
        raise StickerError("Instale o extra de midia com Pillow.") from None
    top, bottom = _clean(caption_top), _clean(caption)
    try:
        image = open_upright(source)
        layered = bool(text_blocks or overlays)
        if layered:
            image = _layered_sticker(
                image,
                text_blocks,
                overlays,
                size,
                Image,
                ImageDraw,
                ImageFont,
            )
        if top or bottom:
            canvas = _text_layout(image, top, bottom, layout, theme, size)
        elif layered:
            canvas = image
        else:
            canvas = _plain_sticker(image, size, Image, ImageFilter)
    except Exception as error:
        raise StickerError("A imagem nao pode virar figurinha.") from error
    for quality in (None, 82, 70, 55, 40, 30, 20, 10):
        output = io.BytesIO()
        if quality is None:
            canvas.save(output, format="WEBP", lossless=True, method=6)
        else:
            canvas.save(
                output,
                format="WEBP",
                lossless=False,
                quality=quality,
                method=6,
            )
        data = bytes(output.getvalue())
        if len(data) <= max_bytes:
            return data
    raise StickerError("A figurinha ficou acima do limite de tamanho.")


def render_photo(
    source: bytes,
    *,
    caption: str | None = None,
    caption_top: str | None = None,
    region: TextRegion | None = None,
    layout: Layout = "meme",
    theme: Theme = "white",
    overlays: Sequence[tuple[bytes, float, float, float]] = (),
    size: int = 1024,
) -> bytes:
    """PNG na proporção da foto, com o lado maior em `size`.

    `region` põe `caption` em estilo meme dentro dessa área da foto.
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        raise StickerError("Instale o extra de mídia com Pillow.") from None
    top, bottom = _clean(caption_top), _clean(caption)
    try:
        image = _fit_photo(open_upright(source), size)
        _paste_layers(image, overlays, Image)
        if region is not None and bottom:
            left, upper = round(region.x * image.width), round(region.y * image.height)
            width = round(region.width * image.width)
            height = round(region.height * image.height)
            draw = ImageDraw.Draw(image)
            block = _fit_text(draw, bottom, width, height, True, size / 512)
            _draw_text(
                draw, block, (left, upper, width, height), (255, 255, 255, 255), True
            )
        elif top or bottom:
            image = _text_card(image, top, bottom, layout, theme, size)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()
    except Exception as error:
        raise StickerError(
            "A composição não pode ser renderizada como foto."
        ) from error


def _clean(text: str | None) -> str | None:
    return " ".join((text or "").split())[:120] or None


def _text_layout(
    image: Any,
    top: str | None,
    bottom: str | None,
    layout: Layout,
    theme: Theme,
    size: int,
) -> Any:
    """Cartão de texto com cantos arredondados no centro da figurinha quadrada."""
    from PIL import Image, ImageChops, ImageDraw

    card = _text_card(image, top, bottom, layout, theme, size)
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, card.width - 1, card.height - 1), radius=18, fill=255
    )
    card.putalpha(ImageChops.multiply(card.getchannel("A"), mask))
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.alpha_composite(card, ((size - card.width) // 2, (size - card.height) // 2))
    return canvas


def _text_card(
    image: Any,
    top: str | None,
    bottom: str | None,
    layout: Layout,
    theme: Theme,
    size: int,
) -> Any:
    """Faixas da largura da foto, painel lateral ou texto de meme sobre a foto."""
    if layout == "auto":
        portrait = image.height / image.width > 1.25
        layout = "side" if portrait and not top else "band"
    if layout == "side":
        text = " ".join(t for t in (top, bottom) if t)
        return _side_card(image, text, theme, size)
    if layout == "meme":
        return _meme_card(image, top, bottom, size)
    return _band_card(image, top, bottom, theme, size)


def _fit_photo(image: Any, size: int) -> Any:
    from PIL import Image

    scale = min(size / image.width, size / image.height)
    return image.resize(
        (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
        Image.Resampling.LANCZOS,
    )


def _band_card(
    image: Any, top: str | None, bottom: str | None, theme: Theme, size: int
) -> Any:
    from PIL import Image, ImageDraw

    background, ink = _THEMES[theme]
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    ratio = image.height / image.width
    limit = int(size * (0.22 if top and bottom else 0.3))
    width = min(size, round(size / ratio))
    while True:
        # A faixa tem a largura da foto; a foto encolhe até foto + faixas caberem.
        blocks = [
            _fit_text(draw, text, width - 2 * _PAD, limit - 2 * _PAD, scale=size / 512)
            if text
            else None
            for text in (top, bottom)
        ]
        heights = [
            block[2] * len(block[1]) + 2 * _PAD if block else 0 for block in blocks
        ]
        if width <= 96 or round(width * ratio) + sum(heights) <= size:
            break
        width -= 8
    photo_height = max(1, min(size - sum(heights), round(width * ratio)))
    card = Image.new("RGBA", (width, photo_height + sum(heights)), background)
    card.alpha_composite(
        image.resize((width, photo_height), Image.Resampling.LANCZOS), (0, heights[0])
    )
    draw = ImageDraw.Draw(card)
    for block, y, height in zip(
        blocks, (0, heights[0] + photo_height), heights, strict=True
    ):
        if block:
            _draw_text(draw, block, (0, y, width, height), ink)
    return card


def _side_card(image: Any, text: str, theme: Theme, size: int) -> Any:
    from PIL import Image, ImageDraw

    background, ink = _THEMES[theme]
    ratio = image.height / image.width
    if size / ratio <= size * 0.6:
        photo_width, photo_height = round(size / ratio), size
    else:
        photo_width = size - int(size * 0.4)
        photo_height = round(photo_width * ratio)
    panel = size - photo_width
    card = Image.new("RGBA", (size, photo_height), background)
    card.alpha_composite(
        image.resize((photo_width, photo_height), Image.Resampling.LANCZOS), (0, 0)
    )
    draw = ImageDraw.Draw(card)
    block = _fit_text(
        draw, text, panel - 2 * _PAD, photo_height - 2 * _PAD, scale=size / 512
    )
    _draw_text(draw, block, (photo_width, 0, panel, photo_height), ink)
    return card


def _meme_card(image: Any, top: str | None, bottom: str | None, size: int) -> Any:
    from PIL import ImageDraw

    card = _fit_photo(image, size)
    draw = ImageDraw.Draw(card)
    limit = int(card.height * 0.3)
    for text, at_top in ((top, True), (bottom, False)):
        if not text:
            continue
        block = _fit_text(draw, text, card.width - 2 * _PAD, limit, True, size / 512)
        height = block[2] * len(block[1])
        y = _PAD if at_top else card.height - _PAD - height
        _draw_text(draw, block, (0, y, card.width, height), (255, 255, 255, 255), True)
    return card


def _fit_text(
    draw: Any,
    text: str,
    max_width: int,
    max_height: int,
    stroke: bool = False,
    scale: float = 1,
) -> tuple[Any, list[str], int]:
    """Maior fonte em que o texto cabe na largura e na altura dadas."""
    from PIL import ImageFont

    for base in (64, 58, 52, 46, 40, 36, 32, 28, 24, 20, 16):
        font_size = round(base * scale)
        font = _load_font(ImageFont, font_size)
        lines = _wrap_caption(draw, text, font, max_width)
        line_height = round(font_size * 1.2)
        widest = max(
            draw.textbbox(
                (0, 0), line, font=font, stroke_width=_stroke(font_size, stroke)
            )[2]
            for line in lines
        )
        if widest <= max_width and line_height * len(lines) <= max_height:
            break
    return font, lines, line_height


def _draw_text(
    draw: Any,
    block: tuple[Any, list[str], int],
    box: tuple[int, int, int, int],
    ink: tuple[int, int, int, int],
    stroke: bool = False,
) -> None:
    font, lines, line_height = block
    left, top, width, height = box
    first = top + (height - line_height * len(lines)) // 2 + line_height // 2
    for index, line in enumerate(lines):
        draw.text(
            (left + width // 2, first + index * line_height),
            line,
            font=font,
            fill=ink,
            anchor="mm",
            stroke_width=_stroke(font.size, stroke),
            stroke_fill=(0, 0, 0, 255),
        )


def _stroke(font_size: int, stroke: bool) -> int:
    return max(2, font_size // 12) if stroke else 0


def _paste_layers(
    canvas: Any,
    overlays: Sequence[tuple[bytes, float, float, float]],
    image_type: Any,
) -> None:
    """Cola cada camada inteira dentro da base, com tamanho relativo ao lado menor."""
    for data, x, y, fraction in overlays:
        layer = open_upright(data)
        side = min(canvas.size)
        limit = min(side, max(24, int(side * fraction)))
        layer.thumbnail((limit, limit), image_type.Resampling.LANCZOS)
        left = int(canvas.width * x) - layer.width // 2
        top = int(canvas.height * y) - layer.height // 2
        canvas.alpha_composite(
            layer,
            (
                min(canvas.width - layer.width, max(0, left)),
                min(canvas.height - layer.height, max(0, top)),
            ),
        )


def _layered_sticker(
    image: Any,
    text_blocks: Sequence[tuple[str, float, float]],
    overlays: Sequence[tuple[bytes, float, float, float]],
    size: int,
    image_type: Any,
    draw_type: Any,
    font_type: Any,
) -> Any:
    """Compose independently positioned image and text layers on a 512px canvas."""
    canvas = image_type.new("RGBA", (size, size), (0, 0, 0, 0))
    image.thumbnail((size - 16, size - 16), image_type.Resampling.LANCZOS)
    canvas.alpha_composite(
        image, ((size - image.width) // 2, (size - image.height) // 2)
    )
    _paste_layers(canvas, overlays, image_type)
    draw = draw_type.Draw(canvas)
    for text, x, y in text_blocks:
        clean = _clean(text)
        if not clean:
            continue
        # Texto de meme (branco com contorno), sem caixa que vaze da foto.
        block = _fit_text(draw, clean, size - 2 * _PAD, int(size * 0.3), stroke=True)
        font, lines, line_height = block
        width = max(
            draw.textbbox(
                (0, 0), line, font=font, stroke_width=_stroke(font.size, True)
            )[2]
            for line in lines
        )
        height = line_height * len(lines)
        # O bloco inteiro fica dentro da figurinha, o mais perto possível de x,y.
        left = min(size - _PAD - width, max(_PAD, int(size * x) - width // 2))
        top = min(size - _PAD - height, max(_PAD, int(size * y) - height // 2))
        _draw_text(draw, block, (left, top, width, height), (255, 255, 255, 255), True)
    return canvas


def render_animated_sticker(
    source: bytes,
    *,
    caption: str | None = None,
    caption_top: str | None = None,
    input_suffix: str = ".gif",
    max_seconds: float = 6.0,
    fps: int = 12,
    size: int = 512,
    max_bytes: int = 500 * 1024,
    ffmpeg: Sequence[str] = ("ffmpeg",),
) -> bytes:
    """Convert a GIF or video with FFmpeg and limit duration and frames.

    O texto fica parado, em estilo meme, sobre todos os quadros.
    """
    import tempfile

    top, bottom = _clean(caption_top), _clean(caption)
    with tempfile.TemporaryDirectory(prefix="neoson-sticker-") as folder:
        root = Path(folder)
        incoming = root / (
            "input" + (input_suffix if input_suffix.startswith(".") else ".bin")
        )
        output = root / "sticker.webp"
        incoming.write_bytes(source)
        text = root / "text.png"
        if top or bottom:
            from PIL import Image

            blank = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            _meme_card(blank, top, bottom, size).save(text)
        # Com perdas: sem perdas, qualquer GIF com movimento passa do limite.
        slow = min(fps, 8)
        for quality, rate in ((75, fps), (50, fps), (25, fps), (25, slow), (5, slow)):
            command = [
                *ffmpeg,
                "-y",
                "-v",
                "error",
                "-t",
                str(max_seconds),
                "-i",
                str(incoming),
                *(("-i", str(text)) if top or bottom else ()),
                "-filter_complex",
                f"fps={rate},"
                f"scale={size}:{size}:force_original_aspect_ratio=decrease,"
                f"format=yuva420p,"
                f"pad={size}:{size}:(ow-iw)/2:(oh-ih)/2:color=black@0"
                + ("[clip];[clip][1:v]overlay" if top or bottom else ""),
                "-an",
                "-c:v",
                "libwebp",
                "-loop",
                "0",
                "-quality",
                str(quality),
                str(output),
            ]
            try:
                result = run(
                    command, stdout=PIPE, stderr=DEVNULL, check=False, timeout=30
                )
            except (OSError, TimeoutExpired):
                raise StickerError(
                    "Não consegui converter o GIF/vídeo em figurinha animada."
                ) from None
            if result.returncode != 0 or not output.exists():
                raise StickerError("O GIF/video nao pode virar figurinha animada.")
            data = output.read_bytes()
            if len(data) <= max_bytes:
                return data
    raise StickerError("A figurinha animada ficou acima do limite de tamanho.")


def _plain_sticker(image: Any, size: int, image_type: Any, filter_type: Any) -> Any:
    """Keep no-caption cutouts compact and preserve their existing appearance."""
    image.thumbnail((size - 32, size - 32), image_type.Resampling.LANCZOS)
    canvas = image_type.new("RGBA", (size, size), (0, 0, 0, 0))
    left = (size - image.width) // 2
    top = (size - image.height) // 2
    canvas.alpha_composite(image, (left, top))
    alpha = canvas.getchannel("A")
    outline = alpha.filter(filter_type.MaxFilter(9))
    stroke = image_type.new("RGBA", canvas.size, (255, 255, 255, 0))
    stroke.putalpha(outline)
    return image_type.alpha_composite(stroke, canvas)


def _wrap_caption(draw: Any, text: str, font: Any, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        width = draw.textbbox((0, 0), candidate, font=font, stroke_width=1)[2]
        if current and width > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [text]


def _load_font(font_type: Any, size: int) -> Any:
    for path in (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"),
        Path("C:/Windows/Fonts/arialbd.ttf"),
    ):
        if path.is_file():
            return font_type.truetype(str(path), size)
    try:
        return font_type.load_default(size=size)
    except TypeError:
        return font_type.load_default()

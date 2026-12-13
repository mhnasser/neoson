"""Safe and deterministic rendering of WhatsApp stickers."""

from collections.abc import Sequence
from pathlib import Path
from subprocess import DEVNULL, PIPE, run
from typing import Any


class StickerError(ValueError):
    """Media could not be converted to a sticker."""


def render_sticker(
    source: bytes,
    *,
    caption: str | None = None,
    text_blocks: Sequence[tuple[str, float, float]] = (),
    overlays: Sequence[tuple[bytes, float, float, float]] = (),
    size: int = 512,
    max_bytes: int = 100 * 1024,
) -> bytes:
    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageFont
    except ImportError:
        raise StickerError("Instale o extra de midia com Pillow.") from None
    try:
        with Image.open(__import__("io").BytesIO(source)) as opened:
            image = opened.convert("RGBA")
            layered = bool(text_blocks or overlays)
            if layered:
                image = _layered_sticker(
                    image, text_blocks, overlays, size, Image, ImageDraw, ImageFont
                )
            if caption and caption.strip():
                # Legenda em faixa própria, abaixo das camadas, sem cobrir fotos.
                canvas = _captioned_card(
                    image, caption, size, Image, ImageDraw, ImageFont
                )
            elif layered:
                canvas = image
            else:
                canvas = _plain_sticker(image, size, Image, ImageFilter)
    except Exception as error:
        raise StickerError("A imagem nao pode virar figurinha.") from error
    for quality in (None, 82, 70, 55, 40, 30, 20, 10):
        output = __import__("io").BytesIO()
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
    for data, x, y, fraction in overlays:
        with image_type.open(__import__("io").BytesIO(data)) as opened:
            layer = opened.convert("RGBA")
        limit = max(24, int(size * fraction))
        layer.thumbnail((limit, limit), image_type.Resampling.LANCZOS)
        left = min(size - layer.width, max(0, int(size * x) - layer.width // 2))
        top = min(size - layer.height, max(0, int(size * y) - layer.height // 2))
        canvas.alpha_composite(layer, (left, top))
    draw = draw_type.Draw(canvas)
    for text, x, y in text_blocks:
        clean = " ".join(text.split())[:80]
        if not clean:
            continue
        font, lines, line_height = _fit_caption(draw, font_type, clean, size - 44)
        width = min(
            size - 12,
            max(draw.textbbox((0, 0), line, font=font)[2] for line in lines) + 24,
        )
        height = line_height * len(lines) + 16
        if height > size - 12:
            raise StickerError("Texto longo demais para a figurinha.")
        left = min(size - width - 6, max(6, int(size * x) - width // 2))
        top = min(size - height - 6, max(6, int(size * y) - height // 2))
        draw.rounded_rectangle(
            (left, top, left + width, top + height), radius=10, fill="white"
        )
        for index, line in enumerate(lines):
            box = draw.textbbox((0, 0), line, font=font)
            draw.text(
                (
                    left + (width - (box[2] - box[0])) // 2 - box[0],
                    top + 8 + index * line_height - box[1],
                ),
                line,
                font=font,
                fill="black",
            )
    return canvas


def render_animated_sticker(
    source: bytes,
    *,
    input_suffix: str = ".gif",
    caption: str | None = None,
    max_seconds: float = 6.0,
    fps: int = 12,
    size: int = 512,
    max_bytes: int = 500 * 1024,
    ffmpeg: Sequence[str] = ("ffmpeg",),
) -> bytes:
    """Convert a GIF or video with FFmpeg and limit duration and frames."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="neoson-sticker-") as folder:
        root = Path(folder)
        incoming = root / (
            "input" + (input_suffix if input_suffix.startswith(".") else ".bin")
        )
        output = root / "sticker.webp"
        incoming.write_bytes(source)
        filter_graph = (
            f"fps={fps},scale={size}:{size}:force_original_aspect_ratio=decrease,"
            f"pad={size}:{size}:(ow-iw)/2:(oh-ih)/2:color=black@0,format=rgba"
        )
        extracted = [
            *ffmpeg,
            "-y",
            "-v",
            "error",
            "-t",
            str(max_seconds),
            "-i",
            str(incoming),
            "-vf",
            filter_graph,
            "-an",
            "-c:v",
            "libwebp",
            "-loop",
            "0",
            "-lossless",
            "1",
            str(output),
        ]
        result = run(extracted, stdout=PIPE, stderr=DEVNULL, check=False, timeout=30)
        if result.returncode != 0 or not output.exists():
            raise StickerError("O GIF/video nao pode virar figurinha animada.")
        data = output.read_bytes()
        if len(data) > max_bytes:
            raise StickerError("A figurinha animada ficou acima do limite de tamanho.")
        if caption:
            raise StickerError("Texto em figurinha animada ainda nao esta disponivel.")
        return data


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


def _captioned_card(
    image: Any, caption: str, size: int, image_type: Any, draw_type: Any, font_type: Any
) -> Any:
    """Put text in a readable band outside the subject instead of over the photo."""
    text = " ".join(caption.split())[:120]
    probe = image_type.new("RGBA", (1, 1), (0, 0, 0, 0))
    probe_draw = draw_type.Draw(probe)
    font, lines, line_height = _fit_caption(probe_draw, font_type, text, size - 48)
    band_height = line_height * len(lines) + 36
    max_image_height = max(96, size - band_height - 32)
    max_image_width = size - 32
    scale = min(max_image_width / image.width, max_image_height / image.height)
    dimensions = (
        max(1, round(image.width * scale)),
        max(1, round(image.height * scale)),
    )
    image = image.resize(dimensions, image_type.Resampling.LANCZOS)
    line_widths = [
        probe_draw.textbbox((0, 0), line, font=font, stroke_width=1)[2]
        for line in lines
    ]
    card_width = max(image.width + 16, max(line_widths, default=0) + 32, 220)
    card_height = image.height + band_height + 8
    card = image_type.new("RGBA", (card_width, card_height), (0, 0, 0, 0))
    card_draw = draw_type.Draw(card)
    card_draw.rounded_rectangle(
        (0, 0, card_width - 1, card_height - 1),
        radius=18,
        fill=(255, 255, 255, 255),
    )
    card.alpha_composite(image, ((card_width - image.width) // 2, 8))
    text_top = 8 + image.height + (band_height - line_height * len(lines)) // 2
    for line_number, line in enumerate(lines):
        box = card_draw.textbbox((0, 0), line, font=font, stroke_width=1)
        x = (card_width - (box[2] - box[0])) // 2 - box[0]
        y = text_top + line_number * line_height - box[1]
        card_draw.text(
            (x, y),
            line,
            fill=(20, 20, 20, 255),
            font=font,
            stroke_width=1,
            stroke_fill=(255, 255, 255, 255),
        )
    canvas = image_type.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.alpha_composite(
        card,
        ((size - card_width) // 2, (size - card_height) // 2),
    )
    return canvas


def _fit_caption(
    draw: Any, font_type: Any, text: str, max_width: int
) -> tuple[Any, list[str], int]:
    for font_size in (64, 58, 52, 46, 40, 36, 32, 28, 24):
        font = _load_font(font_type, font_size)
        lines = _wrap_caption(draw, text, font, max_width)
        heights = [
            draw.textbbox((0, 0), line, font=font, stroke_width=1) for line in lines
        ]
        line_height = max(box[3] - box[1] for box in heights) + 8
        if len(lines) <= 3:
            return font, lines, line_height
    font = _load_font(font_type, 20)
    lines = _wrap_caption(draw, text, font, max_width)[:4]
    return font, lines, 28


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

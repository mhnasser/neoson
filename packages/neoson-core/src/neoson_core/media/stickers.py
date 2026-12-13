"""Renderização segura e determinística de stickers.

O módulo não chama provedores de IA. Geração/remoção de fundo entra por uma porta
separada; aqui ficam normalização, composição e conversão de formatos.
"""

from collections.abc import Sequence
from pathlib import Path
from subprocess import DEVNULL, PIPE, run
from typing import Any


class StickerError(ValueError):
    """Mídia não pôde ser convertida para sticker."""


def render_sticker(
    source: bytes,
    *,
    caption: str | None = None,
    size: int = 512,
    max_bytes: int = 100 * 1024,
) -> bytes:
    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageFont
    except ImportError:
        raise StickerError("Instale o extra de mídia com Pillow.") from None
    try:
        with Image.open(__import__("io").BytesIO(source)) as opened:
            image = opened.convert("RGBA")
            image.thumbnail((size - 32, size - 32), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            left = (size - image.width) // 2
            top = (size - image.height) // 2
            canvas.alpha_composite(image, (left, top))
            if caption:
                _caption(canvas, caption, ImageDraw, ImageFont)
            alpha = canvas.getchannel("A")
            outline = alpha.filter(ImageFilter.MaxFilter(9))
            stroke = Image.new("RGBA", canvas.size, (255, 255, 255, 0))
            stroke.putalpha(outline)
            canvas = Image.alpha_composite(stroke, canvas)
    except Exception as error:
        raise StickerError("A imagem não pôde virar figurinha.") from error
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
    """Converte GIF ou vídeo usando FFmpeg e limita duração/quadros."""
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
            raise StickerError("O GIF/vídeo não pôde virar figurinha animada.")
        data = output.read_bytes()
        if len(data) > max_bytes:
            raise StickerError("A figurinha animada ficou acima do limite de tamanho.")
        if caption:
            # A composição textual animada será adicionada pelo provedor/editor em uma
            # etapa posterior; não fingimos que um caption foi aplicado parcialmente.
            raise StickerError("Texto em figurinha animada ainda não está disponível.")
        return data


def _caption(canvas: Any, caption: str, draw_type: Any, font_type: Any) -> None:
    # Imports locais e tipos genéricos mantêm o pacote importável sem Pillow instalado.
    draw = draw_type.Draw(canvas)
    font = font_type.load_default()
    text = " ".join(caption.split())[:120]
    box = draw.textbbox((0, 0), text, font=font, stroke_width=2)
    x = (canvas.width - (box[2] - box[0])) // 2
    y = canvas.height - (box[3] - box[1]) - 18
    draw.text(
        (x, y), text, fill="white", font=font, stroke_width=2, stroke_fill="black"
    )

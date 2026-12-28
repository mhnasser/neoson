"""Recorte local do sujeito com o BiRefNet Lite (ONNX), sem enviar a foto para fora."""

import io
import os
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from neoson_core.media.stickers import StickerError

_MEAN = (0.485, 0.456, 0.406)
_STD = (0.229, 0.224, 0.225)


def subject_box(image: Any) -> tuple[int, int, int, int] | None:
    """Onde o sujeito está numa imagem RGBA, sem contar a névoa quase transparente."""
    alpha = image.getchannel("A").point(lambda a: 255 if a > 24 else 0)
    box: tuple[int, int, int, int] | None = alpha.getbbox()
    return box


def has_transparency(source: bytes) -> bool:
    """Fundo já recortado; alfa quase cheio do provedor não conta."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(source)) as image:
            alpha = image.convert("RGBA").getchannel("A")
    except Exception as error:
        raise StickerError("Essa imagem não pode ser usada.") from error
    return any(alpha.histogram()[:128])


class BiRefNetCutout:
    """Carrega o modelo no primeiro uso e faz um recorte por vez (memória da Pi)."""

    def __init__(self, model_path: Path) -> None:
        self._model_path = model_path
        self._session: Any = None
        self._lock = threading.Lock()
        # Ajustar texto ou tamanho repete a foto; na Pi, cada recorte leva ~20 s.
        self._recent = lru_cache(maxsize=4)(self._cut)

    def __call__(self, source: bytes, *, crop: bool = True) -> bytes:
        """PNG do sujeito com fundo transparente; `crop` corta rente ao sujeito."""
        return self._recent(source, crop)

    def _cut(self, source: bytes, crop: bool) -> bytes:
        try:
            import numpy as np
            from PIL import Image, ImageChops
        except ImportError:
            raise StickerError("Instale numpy e Pillow para remover o fundo.") from None
        try:
            with Image.open(io.BytesIO(source)) as opened:
                image = opened.convert("RGBA")
        except Exception as error:
            raise StickerError("A imagem não pode ter o fundo removido.") from error
        with self._lock:
            session = self._load()
            entry = session.get_inputs()[0]
            # O modelo exportado tem tamanho fixo (NCHW); o recorte segue o dele.
            height, width = entry.shape[2:]
            rgb = image.convert("RGB").resize(
                (width, height), Image.Resampling.BILINEAR
            )
            pixels = np.asarray(rgb, dtype=np.float32) / 255
            tensor = ((pixels - _MEAN) / _STD).transpose(2, 0, 1)[None]
            logits = session.run(None, {entry.name: tensor.astype(np.float32)})[0]
        alpha = 1 / (1 + np.exp(-logits[0, 0]))
        mask = Image.fromarray((alpha * 255).astype(np.uint8), "L").resize(
            image.size, Image.Resampling.LANCZOS
        )
        image.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
        box = subject_box(image)
        if box is None:
            raise StickerError("Não encontrei um sujeito para recortar nessa foto.")
        output = io.BytesIO()
        (image.crop(box) if crop else image).save(output, format="PNG")
        return output.getvalue()

    def _load(self) -> Any:
        if self._session is None:
            try:
                import onnxruntime  # type: ignore[import-untyped]
            except ImportError:
                raise StickerError(
                    "Instale onnxruntime para remover o fundo."
                ) from None
            options = onnxruntime.SessionOptions()
            # Sem arena, o pico do recorte volta ao sistema ao fim de cada uso.
            options.enable_cpu_mem_arena = False
            # Um núcleo fica livre para voz e câmera; na Pi 5, 3 de 4 não atrasam.
            options.intra_op_num_threads = max(1, (os.cpu_count() or 2) - 1)
            self._session = onnxruntime.InferenceSession(
                str(self._model_path), options, providers=["CPUExecutionProvider"]
            )
        return self._session

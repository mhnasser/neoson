"""Fotos vistas sob demanda: a da câmera local e as que o dono manda no WhatsApp."""

import asyncio
import io
from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.tools import (
    CAMERA_LOOK,
    CAMERA_PHOTO,
    PHOTO_LOOK,
    RiskLevel,
    ToolContext,
)
from neoson_core.media.assets import MediaAssetStore, MediaRejected
from neoson_core.media.stickers import open_upright
from neoson_core.providers.openai_images import describe_photos
from neoson_core.providers.openai_provider import fresh_client
from neoson_core.tools.registry import Tool, ToolOutput

MAX_JPEG_BYTES = 1_000_000
MAX_PHOTO_SIDE = 1536
CAMERA_COMMAND = (
    "rpicam-still",
    "-n",
    "-t",
    "1000",
    "--width",
    "640",
    "--height",
    "480",
    "--encoding",
    "jpg",
    "-o",
    "-",
)


async def capture_photo(attempts: int = 3, pause: float = 1.0) -> bytes:
    # O robô só solta a prévia ao vivo quando a foto já foi pedida: a câmera pode
    # estar ocupada nos primeiros instantes.
    for attempt in range(attempts):
        try:
            return await _capture_once()
        except ValueError:
            if attempt == attempts - 1:
                raise
            await asyncio.sleep(pause)
    raise ValueError("Foto inválida.")


async def _capture_once() -> bytes:
    process = await asyncio.create_subprocess_exec(
        *CAMERA_COMMAND,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        assert process.stdout is not None
        photo = bytearray()
        async with asyncio.timeout(8):
            while chunk := await process.stdout.read(65536):
                photo.extend(chunk)
                if len(photo) > MAX_JPEG_BYTES:
                    raise ValueError("Foto acima do limite.")
            await process.wait()
        if (
            process.returncode != 0
            or not photo.startswith(b"\xff\xd8")
            or not photo.endswith(b"\xff\xd9")
        ):
            raise ValueError("Foto inválida.")
        return bytes(photo)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


class CameraArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LookArguments(CameraArguments):
    question: str = Field(
        default="",
        max_length=300,
        description="O que o usuário quer saber da cena, numa pergunta completa (ex.: "
        "'O que está escrito no papel?'). Quem olha a foto só vê esta pergunta. Vazio "
        "quando ele só pediu para descrever o que há.",
    )


class CameraLook(Tool[LookArguments]):
    name = CAMERA_LOOK
    description = (
        "Captura uma foto atual da câmera do robô e descreve o que está visível. "
        "Use sempre que a resposta depender de ver: quando o usuário perguntar o que "
        "você vê, pedir para olhar algo ou perguntar sobre um objeto, cor, texto ou "
        "quantidade à sua frente. Não invente o que não viu. Nunca vigie "
        "continuamente nem reconheça pessoas."
    )
    risk = RiskLevel.READ
    arguments = LookArguments

    def __init__(
        self,
        api_key: str,
        model: str,
        capture: Callable[[], Awaitable[bytes]] = capture_photo,
        describe: Callable[[bytes, str], Awaitable[str]] | None = None,
    ) -> None:
        self.capture = capture
        self.describe = describe or self._describe
        self.client = fresh_client(api_key, 20, 0) if describe is None else None
        self.model = model

    async def run(self, arguments: LookArguments, context: ToolContext) -> ToolOutput:
        try:
            photo = await self.capture()
        except (OSError, TimeoutError, ValueError):
            return ToolOutput("Não consegui acessar a câmera agora. Não vi o ambiente.")
        try:
            description = await self.describe(photo, arguments.question.strip())
        except Exception:
            return ToolOutput("Não consegui analisar a foto. Não vi o ambiente.")
        return ToolOutput(
            description[:2000]
            if description.strip()
            else "Não consegui interpretar a foto."
        )

    async def _describe(self, photo: bytes, question: str) -> str:
        assert self.client is not None
        ask = "O que aparece nesta foto?"
        if question:
            ask += f" Dê atenção ao que responde a: {question}"
        return await describe_photos(self.client, self.model, [photo], ask, 250)


class CameraPhoto(Tool[CameraArguments]):
    name = CAMERA_PHOTO
    description = (
        "Tira uma foto agora com a câmera do robô e a envia ao dono nesta conversa "
        "do WhatsApp. Use quando ele pedir uma foto ou para mandar o que a câmera "
        "vê. Para saber o que aparece na foto, use camera_look. Uma foto por "
        "pedido; nunca vigie continuamente."
    )
    risk = RiskLevel.READ
    arguments = CameraArguments

    def __init__(
        self,
        store: MediaAssetStore,
        capture: Callable[[], Awaitable[bytes]] = capture_photo,
    ) -> None:
        self.store = store
        self.capture = capture

    async def run(self, arguments: CameraArguments, context: ToolContext) -> ToolOutput:
        try:
            self.store.save(
                await self.capture(),
                mime_type="image/jpeg",
                file_name="foto.jpg",
                kind="image",
                source="camera",
                run_id=str(context.run_id),
            )
        except (OSError, TimeoutError, ValueError):
            return ToolOutput(
                "Não consegui tirar a foto agora. Nenhuma foto foi enviada."
            )
        return ToolOutput("Foto tirada; ela vai junto com a sua resposta.")


class PhotoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]] = Field(
        min_length=1,
        max_length=4,
        description="asset_id das imagens; mais de uma só para comparar ou ver juntas.",
    )
    question: str = Field(
        min_length=2,
        max_length=500,
        description="O que o dono quer saber, numa pergunta completa e com o contexto "
        "da conversa. Quem olha as fotos só vê esta pergunta.",
    )


class PhotoLook(Tool[PhotoArguments]):
    name = PHOTO_LOOK
    description = (
        "Olha fotos ou figurinhas que o dono mandou nesta conversa e responde ao que "
        "ele quer saber. Use sempre que a resposta depender de ver a imagem: o que é, "
        "o que está escrito, quantos há, qual fica melhor, ou quando ele comentar a "
        "foto e esperar que você a tenha visto. Não use só para editar ou guardar a "
        "foto. Foto sem nenhum texto: não olhe ainda, pergunte o que ele quer. Não "
        "invente o que não viu nem reconheça pessoas."
    )
    risk = RiskLevel.READ
    arguments = PhotoArguments

    def __init__(
        self,
        api_key: str,
        model: str,
        store: MediaAssetStore,
        describe: Callable[[Sequence[bytes], str], Awaitable[str]] | None = None,
    ) -> None:
        self.store = store
        self.describe = describe or self._describe
        self.client = fresh_client(api_key, 40, 0)
        self.model = model

    async def run(self, arguments: PhotoArguments, context: ToolContext) -> ToolOutput:
        if any(self.store.get(asset_id) is None for asset_id in arguments.asset_ids):
            return ToolOutput("Não encontrei essa foto. Peça para o dono reenviar.")
        try:
            photos = [
                await asyncio.to_thread(_as_seen, self.store.read(asset_id))
                for asset_id in arguments.asset_ids
            ]
        except (MediaRejected, OSError, ValueError, ImportError):
            return ToolOutput("Só consigo olhar fotos e figurinhas. Não vi o arquivo.")
        try:
            answer = (await self.describe(photos, arguments.question)).strip()
        except Exception:
            return ToolOutput(
                "Não consegui analisar a foto agora. Não vi a imagem.", unmetered=True
            )
        return ToolOutput(
            answer[:4000] or "Não consegui interpretar a foto.", unmetered=True
        )

    async def _describe(self, photos: Sequence[bytes], question: str) -> str:
        return await describe_photos(self.client, self.model, photos, question, 1000)


def _as_seen(source: bytes) -> bytes:
    """JPEG em pé, reduzido e sem metadados (local, aparelho)."""
    from PIL import Image

    image = open_upright(source)
    image.thumbnail((MAX_PHOTO_SIDE, MAX_PHOTO_SIDE), Image.Resampling.LANCZOS)
    flat = Image.new("RGB", image.size, "white")
    flat.paste(image, mask=image.getchannel("A"))
    output = io.BytesIO()
    flat.save(output, format="JPEG", quality=88)
    return output.getvalue()

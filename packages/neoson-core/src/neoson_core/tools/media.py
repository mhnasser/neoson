"""Ferramentas do dono para criar e editar figurinhas."""

import asyncio
from collections.abc import Callable
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.media.assets import MediaAssetStore, MediaRejected
from neoson_core.media.cutout import has_transparency
from neoson_core.media.generation import (
    ImageProvider,
    ImageProviderError,
    StickerVision,
)
from neoson_core.media.stickers import (
    Layout,
    StickerError,
    Theme,
    render_animated_sticker,
    render_photo,
    render_sticker,
)
from neoson_core.tools.registry import Tool, ToolOutput


class StickerCreateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9]+$")
    caption: str | None = Field(default=None, max_length=120)
    caption_top: str | None = Field(default=None, max_length=120)
    layout: Layout = "meme"
    theme: Theme = "white"
    animated: bool = False
    # Omitido: recorta o sujeito se o recorte local estiver configurado.
    remove_background: bool | None = None
    text_blocks: list["StickerTextBlock"] = Field(default_factory=list, max_length=3)
    overlays: list["StickerOverlay"] = Field(default_factory=list, max_length=3)
    edit_prompt: str | None = Field(default=None, max_length=500)


class StickerTextBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=80)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class StickerOverlay(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9]+$")
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    size: float = Field(default=0.3, ge=0.05, le=0.8)
    # True só quando a foto deve entrar inteira, com o fundo dela.
    keep_background: bool = False


class StickerBatchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(
        min_length=2,
        max_length=500,
        description=(
            "O que é igual em todas, sem quantidade: tema, estilo e a aparência "
            "exata do personagem (cores, pelo ou cabelo, roupa), pois cada imagem é "
            "desenhada sem ver as outras."
        ),
    )
    count: int = Field(default=10, ge=1, le=20)
    variations: list[Annotated[str, Field(min_length=2, max_length=200)]] = Field(
        default_factory=list,
        max_length=20,
        description="A pose, ação ou cena de cada figurinha, uma por figurinha pedida.",
    )
    source_asset_id: str | None = Field(
        default=None, min_length=32, max_length=64, pattern=r"^[a-f0-9]+$"
    )
    caption: str | None = Field(default=None, max_length=200)


class StickerCreate(Tool[StickerCreateArguments]):
    name = "sticker_create"
    description = (
        "Transforma uma imagem ou GIF recebido em figurinha do WhatsApp. Use o "
        "asset_id indicado no anexo; animated deve ser true para GIF/vídeo (nele, o "
        "texto sai sempre em estilo meme). "
        "caption é o texto de baixo e caption_top o de cima. layout: meme "
        "(padrão: texto branco com contorno sobre a foto), band (faixa horizontal "
        "da largura da foto), side (painel vertical ao lado da foto) ou auto "
        "(escolhe pelo formato); use band/side só quando o dono pedir. theme: "
        "white ou black, para band e side. Por padrão o fundo é removido no "
        "próprio servidor; remove_background=false só quando o dono pedir para "
        "manter o fundo. edit_prompt usa o provedor de imagens. text_blocks põe "
        "até três textos em posições x,y entre 0 e 1; overlays compõe até três "
        "fotos adicionais, também sem o fundo, a não ser com keep_background=true."
    )
    risk = RiskLevel.READ
    arguments = StickerCreateArguments

    def __init__(
        self,
        store: MediaAssetStore,
        provider: ImageProvider | None = None,
        vision: StickerVision | None = None,
        cutout: Callable[..., bytes] | None = None,
    ) -> None:
        self._store = store
        self._provider = provider
        self._vision = vision
        self._cutout = cutout

    async def run(
        self, arguments: StickerCreateArguments, context: ToolContext
    ) -> ToolOutput:
        asset = self._store.get(arguments.asset_id)
        if asset is None:
            return ToolOutput(summary="Não encontrei esse arquivo recebido.")
        if arguments.animated and (
            arguments.text_blocks
            or arguments.overlays
            or arguments.edit_prompt
            or arguments.remove_background is True
        ):
            return ToolOutput(
                summary=(
                    "Camadas, remoção de fundo e edição por prompt ainda não estão "
                    "disponíveis em figurinhas animadas."
                )
            )
        caption, top = arguments.caption, arguments.caption_top
        if (caption or top) and arguments.text_blocks:
            return ToolOutput(
                summary="Use caption/caption_top ou text_blocks, não os dois."
            )
        if any(self._store.get(o.asset_id) is None for o in arguments.overlays):
            return ToolOutput(summary="Não encontrei uma foto adicional.")
        if self._cutout is None and arguments.remove_background is True:
            return ToolOutput(
                summary="A remoção de fundo está desativada na configuração."
            )
        if self._provider is None and arguments.edit_prompt:
            return ToolOutput(summary="A edição de imagens está desativada.")
        # A visão só decide se um texto de meme único vai em cima ou embaixo.
        vision = (
            self._vision
            if arguments.layout == "meme"
            and caption
            and not top
            and not arguments.animated
            else None
        )
        unmetered = bool(arguments.edit_prompt) or vision is not None
        try:
            source = self._store.read(asset.id)
            if (
                self._cutout is not None
                and arguments.remove_background is not False
                and not arguments.animated
            ):
                # Inferência local de alguns segundos: fora do laço de eventos.
                source = await asyncio.to_thread(self._cutout, source)
            layers = [
                (
                    await layer_photo(
                        self._store, o.asset_id, o.keep_background, self._cutout
                    ),
                    o.x,
                    o.y,
                    o.size,
                )
                for o in arguments.overlays
            ]
            if arguments.edit_prompt and self._provider is not None:
                source = await self._provider.edit(source, arguments.edit_prompt)
            if arguments.animated:
                # Alguns segundos de FFmpeg: fora do laço de eventos.
                result = await asyncio.to_thread(
                    render_animated_sticker,
                    source,
                    caption=caption,
                    caption_top=top,
                    input_suffix=_suffix(asset.file_name),
                )
                kind = "animated_sticker"
                name = "sticker-animada.webp"
            else:
                if (
                    vision is not None
                    and caption
                    and await _text_on_top(
                        vision, render_sticker(source, overlays=layers), caption
                    )
                ):
                    caption, top = None, caption
                result = render_sticker(
                    source,
                    caption=caption,
                    caption_top=top,
                    layout=arguments.layout,
                    theme=arguments.theme,
                    text_blocks=[(b.text, b.x, b.y) for b in arguments.text_blocks],
                    overlays=layers,
                )
                kind = "sticker"
                name = "sticker.webp"
            output = self._store.save(
                result,
                mime_type="image/webp",
                file_name=name,
                kind=kind,
                source="edited",
                parent_id=asset.id,
                run_id=str(context.run_id),
            )
        except (MediaRejected, StickerError, ImageProviderError) as error:
            return ToolOutput(summary=str(error), unmetered=unmetered)
        return ToolOutput(
            summary="Figurinha criada e pronta para envio pelo WhatsApp.",
            data={"asset_id": output.id, "kind": output.kind},
            unmetered=unmetered,
        )


async def layer_photo(
    store: MediaAssetStore,
    asset_id: str,
    keep_background: bool,
    cutout: Callable[..., bytes] | None,
) -> bytes:
    """Foto extra pronta para colar: só o assunto, a não ser que deva entrar inteira."""
    source = store.read(asset_id)
    if keep_background or cutout is None or has_transparency(source):
        return source
    return await asyncio.to_thread(cutout, source)


async def _text_on_top(vision: StickerVision, preview: bytes, caption: str) -> bool:
    """True quando a visão sugere o texto em cima; erro mantém o texto embaixo."""
    try:
        _, y = await vision.place(preview, caption)
    except ImageProviderError:
        return False
    return y < 0.5


class StickerBatch(Tool[StickerBatchArguments]):
    name = "sticker_batch"
    description = (
        "Cria um lote de figurinhas a partir de uma descrição, como '10 macacos' "
        "ou '10 heróis em poses diferentes'. Invente em variations uma cena diferente "
        "para cada figurinha pedida. Use source_asset_id para criar variações de uma "
        "imagem recebida. O lote é enviado como mensagens individuais."
    )
    risk = RiskLevel.READ
    arguments = StickerBatchArguments

    def __init__(
        self, store: MediaAssetStore, provider: ImageProvider | None = None
    ) -> None:
        self._store = store
        self._provider = provider

    async def run(
        self, arguments: StickerBatchArguments, context: ToolContext
    ) -> ToolOutput:
        if self._provider is None:
            return ToolOutput(
                summary="A geração de imagens está desativada na configuração."
            )
        provider = self._provider
        prompt = (
            "Crie uma única figurinha para o WhatsApp, com fundo transparente e "
            f"composição clara. Tema: {arguments.prompt}."
        )
        if arguments.caption:
            prompt += f" Use este texto quando fizer sentido: {arguments.caption}."
        source: bytes | None = None
        if arguments.source_asset_id:
            try:
                # Em pé e sem os metadados da foto, que vai ao provedor.
                source = render_photo(self._store.read(arguments.source_asset_id))
            except (MediaRejected, StickerError):
                return ToolOutput(summary="Não encontrei a imagem de referência.")
        slots = asyncio.Semaphore(5)

        async def draw(scene: str) -> bytes:
            # Uma imagem por cena: num pedido só, o provedor junta as poses.
            ask = f"{prompt} Cena: {scene}." if scene else prompt
            async with slots:
                image = (
                    (await provider.generate(ask, 1))[0]
                    if source is None
                    else await provider.edit(source, ask)
                )
            return render_sticker(image, caption=arguments.caption)

        scenes = arguments.variations or [""] * arguments.count
        drawn = await asyncio.gather(*map(draw, scenes), return_exceptions=True)
        errors = [item for item in drawn if isinstance(item, BaseException)]
        for error in errors:
            if not isinstance(error, StickerError | ImageProviderError):
                raise error
        if len(errors) == len(scenes):
            return ToolOutput(summary=str(errors[0]), unmetered=True)
        ready = [item for item in drawn if isinstance(item, bytes)]
        outputs = [
            self._store.save(
                sticker,
                mime_type="image/webp",
                file_name=f"sticker-{index:02d}.webp",
                kind="sticker",
                source="generated",
                parent_id=arguments.source_asset_id,
                run_id=str(context.run_id),
            )
            for index, sticker in enumerate(ready, 1)
        ]
        summary = (
            f"Criei {len(outputs)} figurinhas e deixei cada uma pronta para envio."
        )
        if errors:
            summary = (
                f"Criei {len(outputs)} de {len(scenes)} figurinhas, prontas para "
                "envio; o provedor falhou nas outras."
            )
        return ToolOutput(
            summary=summary,
            data={"asset_ids": [asset.id for asset in outputs]},
            unmetered=True,
        )


def _suffix(name: str) -> str:
    suffix = name.rsplit(".", 1)[-1] if "." in name else "bin"
    return "." + suffix[:8]

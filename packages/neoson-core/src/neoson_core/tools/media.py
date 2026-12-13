"""Ferramentas do dono para criar e editar figurinhas."""

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.media.assets import MediaAssetStore, MediaRejected
from neoson_core.media.generation import (
    ImageProvider,
    ImageProviderError,
    StickerVision,
)
from neoson_core.media.stickers import (
    StickerError,
    render_animated_sticker,
    render_sticker,
)
from neoson_core.tools.registry import Tool, ToolOutput


class StickerCreateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9]+$")
    caption: str | None = Field(default=None, max_length=200)
    animated: bool = False
    remove_background: bool = False
    text_blocks: list["StickerTextBlock"] = Field(default_factory=list, max_length=3)
    overlays: list["StickerOverlay"] = Field(default_factory=list, max_length=3)
    edit_prompt: str | None = Field(default=None, max_length=500)
    preview_only: bool = False
    auto_compose: bool = True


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


class StickerBatchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=2, max_length=500)
    count: int = Field(default=10, ge=1, le=20)
    source_asset_id: str | None = Field(
        default=None, min_length=32, max_length=64, pattern=r"^[a-f0-9]+$"
    )
    caption: str | None = Field(default=None, max_length=200)


class StickerCreate(Tool[StickerCreateArguments]):
    name = "sticker_create"
    description = (
        "Transforma uma imagem ou GIF recebido em figurinha do WhatsApp. Use o "
        "asset_id indicado no anexo; caption adiciona texto curto; animated deve "
        "ser true para GIF/vídeo. A remoção de fundo usa o provedor de imagens "
        "configurado e pode falhar sem ele. text_blocks cria até três balões "
        "com texto e posição normalizada (x,y); overlays compõe até três fotos "
        "adicionais; edit_prompt pede uma alteração visual ao provedor."
    )
    risk = RiskLevel.READ
    arguments = StickerCreateArguments

    def __init__(
        self,
        store: MediaAssetStore,
        provider: ImageProvider | None = None,
        vision: StickerVision | None = None,
    ) -> None:
        self._store = store
        self._provider = provider
        self._vision = vision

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
            or arguments.remove_background
        ):
            return ToolOutput(
                summary=(
                    "Camadas, remoção de fundo e edição por prompt ainda não estão "
                    "disponíveis em figurinhas animadas."
                )
            )
        try:
            source = self._store.read(asset.id)
            if arguments.remove_background:
                if self._provider is None:
                    return ToolOutput(
                        summary="A remoção de fundo está desativada na configuração."
                    )
                source = await self._provider.edit(
                    source,
                    "Remova o fundo, preserve o sujeito principal e devolva PNG "
                    "com transparência.",
                )
            if arguments.edit_prompt:
                if self._provider is None:
                    return ToolOutput(summary="A edição de imagens está desativada.")
                source = await self._provider.edit(source, arguments.edit_prompt)
            if arguments.animated:
                result = render_animated_sticker(
                    source,
                    input_suffix=_suffix(asset.file_name),
                )
                mime = "image/webp"
                kind = "animated_sticker"
                name = "sticker-animada.webp"
            else:
                overlay_layers = []
                for overlay in arguments.overlays:
                    if self._store.get(overlay.asset_id) is None:
                        return ToolOutput(summary="Não encontrei uma foto adicional.")
                    overlay_layers.append(
                        (
                            self._store.read(overlay.asset_id),
                            overlay.x,
                            overlay.y,
                            overlay.size,
                        )
                    )
                blocks = [
                    (block.text, block.x, block.y) for block in arguments.text_blocks
                ]
                if arguments.caption and blocks:
                    return ToolOutput(
                        summary="Use caption ou text_blocks, não os dois."
                    )
                if (
                    arguments.caption
                    and not blocks
                    and arguments.auto_compose
                    and self._vision is not None
                ):
                    try:
                        base_preview = render_sticker(source, overlays=overlay_layers)
                        x, y = await self._vision.place(base_preview, arguments.caption)
                        preview = render_sticker(
                            source,
                            text_blocks=[(arguments.caption, x, y)],
                            overlays=overlay_layers,
                        )
                        ok, revised_x, revised_y = await self._vision.review(
                            preview, arguments.caption
                        )
                        if not ok:
                            preview = render_sticker(
                                source,
                                text_blocks=[(arguments.caption, revised_x, revised_y)],
                                overlays=overlay_layers,
                            )
                            ok, _, _ = await self._vision.review(
                                preview, arguments.caption
                            )
                        result = (
                            preview
                            if ok
                            else _fallback_caption(
                                source, arguments.caption, overlay_layers
                            )
                        )
                    except (ImageProviderError, ValueError):
                        result = _fallback_caption(
                            source, arguments.caption, overlay_layers
                        )
                else:
                    if arguments.caption and overlay_layers:
                        blocks.append((arguments.caption, 0.5, 0.88))
                    result = render_sticker(
                        source,
                        caption=arguments.caption if not blocks else None,
                        text_blocks=blocks,
                        overlays=overlay_layers,
                    )
                mime = "image/webp"
                kind = "draft" if arguments.preview_only else "sticker"
                name = "sticker.webp"
            output = self._store.save(
                result,
                mime_type=mime,
                file_name=name,
                kind=kind,
                source="edited",
                parent_id=asset.id,
                run_id=None if arguments.preview_only else str(context.run_id),
            )
        except (MediaRejected, StickerError, ImageProviderError) as error:
            return ToolOutput(summary=str(error))
        return ToolOutput(
            summary=(
                "Prévia criada para revisão; ainda não enviada."
                if arguments.preview_only
                else "Figurinha criada e pronta para envio pelo WhatsApp."
            ),
            data={"asset_id": output.id, "kind": output.kind},
        )


def _fallback_caption(
    source: bytes,
    caption: str,
    overlays: list[tuple[bytes, float, float, float]],
) -> bytes:
    return render_sticker(
        source,
        caption=caption if not overlays else None,
        text_blocks=[(caption, 0.5, 0.88)] if overlays else [],
        overlays=overlays,
    )


class StickerBatch(Tool[StickerBatchArguments]):
    name = "sticker_batch"
    description = (
        "Cria um lote de figurinhas a partir de uma descrição, como '10 macacos' "
        "ou '10 heróis em poses diferentes'. Use source_asset_id para criar "
        "variações de uma imagem recebida. O lote é enviado como mensagens individuais."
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
        prompt = (
            "Crie uma figurinha quadrada, fundo transparente, composição clara. "
            + arguments.prompt
        )
        prompt = prompt.replace("quadrada", "adequada ao WhatsApp")
        if arguments.caption:
            prompt += f" Use este texto quando fizer sentido: {arguments.caption}."
        try:
            if arguments.source_asset_id:
                asset = self._store.get(arguments.source_asset_id)
                if asset is None:
                    return ToolOutput(summary="Não encontrei a imagem de referência.")
                source = self._store.read(asset.id)
                generated = [
                    await self._provider.edit(source, prompt)
                    for _ in range(arguments.count)
                ]
                parent_id = asset.id
            else:
                generated = await self._provider.generate(prompt, arguments.count)
                parent_id = None
            if len(generated) != arguments.count:
                return ToolOutput(
                    summary="O provedor não devolveu todas as figurinhas solicitadas."
                )
            outputs = [
                self._store.save(
                    render_sticker(image, caption=arguments.caption),
                    mime_type="image/webp",
                    file_name=f"sticker-{index:02d}.webp",
                    kind="sticker",
                    source="generated",
                    parent_id=parent_id,
                    run_id=str(context.run_id),
                )
                for index, image in enumerate(generated, 1)
            ]
        except (MediaRejected, StickerError, ImageProviderError) as error:
            return ToolOutput(summary=str(error))
        return ToolOutput(
            summary=(
                f"Criei {len(outputs)} figurinhas e deixei cada uma pronta para envio."
            ),
            data={"asset_ids": [asset.id for asset in outputs]},
        )


def _suffix(name: str) -> str:
    suffix = name.rsplit(".", 1)[-1] if "." in name else "bin"
    return "." + suffix[:8]

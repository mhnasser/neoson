"""Sessão iterativa de edição de fotos pelo WhatsApp."""

import asyncio
import io
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.media.assets import MediaAsset, MediaAssetStore, MediaRejected
from neoson_core.media.cutout import has_transparency, subject_box
from neoson_core.media.generation import (
    ImageProvider,
    ImageProviderError,
    TextRegion,
    TextRegionFinder,
)
from neoson_core.media.stickers import (
    Layout,
    StickerError,
    Theme,
    render_photo,
    render_sticker,
)
from neoson_core.media.studio import StudioDraft, StudioDraftStore, composite_background
from neoson_core.tools.media import layer_photo
from neoson_core.tools.registry import Tool, ToolOutput

StudioOperation = Literal[
    "start",
    "add_layer",
    "remove_background",
    "replace_background",
    "edit",
    "text",
    "preview",
    "undo",
    "finalize",
    "cancel",
]
StudioOutput = Literal["photo", "sticker"]
Position = Literal["auto", "top", "bottom"]
_LOCAL_BACKGROUNDS = {
    "transparent",
    "gradient",
    "sunset",
    "por-do-sol",
    "neon",
    "funk",
}
_PREVIEW = "studio-preview.png"


class PhotoStudioArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: StudioOperation
    asset_id: str | None = Field(
        default=None, min_length=32, max_length=64, pattern=r"^[a-f0-9]+$"
    )
    prompt: str | None = Field(default=None, min_length=2, max_length=500)
    text: str | None = Field(default=None, min_length=1, max_length=120)
    position: Position = "auto"
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)
    layer_size: float = Field(default=0.65, ge=0.05, le=1)
    keep_background: bool = False
    background: str | None = Field(default=None, min_length=1, max_length=80)
    output: StudioOutput = "sticker"
    layout: Layout = "meme"
    theme: Theme = "white"


class PhotoStudio(Tool[PhotoStudioArguments]):
    name = "photo_studio"
    description = (
        "Mantém uma sessão de edição de foto no WhatsApp. operation start abre "
        "um rascunho com asset_id; add_layer adiciona outra foto; "
        "remove_background recorta o sujeito no próprio servidor e vale para a "
        "imagem toda (para tirar o fundo só de uma foto já adicionada, use undo e "
        "add_layer de novo); "
        "replace_background usa background local (transparent, #RRGGBB, "
        "gradient, sunset ou neon) ou prompt para "
        "trocar o ambiente; edit aplica prompt de montagem/edição; text adiciona "
        "texto em estilo meme por padrão; preview mostra a versão atual; undo "
        "desfaz; finalize entrega output photo ou sticker; cancel encerra. "
        "A primeira foto é a principal e cada alteração devolve uma prévia visual. "
        "Para add_layer, x, y e layer_size controlam a posição e o tamanho da foto, "
        "que entra recortada; keep_background=true só quando ela deve entrar inteira, "
        "com o fundo dela, como numa colagem."
    )
    risk = RiskLevel.READ
    arguments = PhotoStudioArguments

    def __init__(
        self,
        store: MediaAssetStore,
        drafts: StudioDraftStore,
        provider: ImageProvider | None = None,
        vision: TextRegionFinder | None = None,
        cutout: Callable[..., bytes] | None = None,
    ) -> None:
        self._store = store
        self._drafts = drafts
        self._provider = provider
        self._vision = vision
        self._cutout = cutout

    async def run(
        self, arguments: PhotoStudioArguments, context: ToolContext
    ) -> ToolOutput:
        try:
            if arguments.operation == "start":
                return self._start(arguments, context)
            if arguments.operation == "cancel":
                self._drafts.cancel(context.session_id)
                return ToolOutput(
                    summary="Edição cancelada; os arquivos originais foram preservados."
                )
            if arguments.operation == "undo":
                before = self._required_draft(context)
                draft = self._drafts.undo(context.session_id)
                return self._preview(
                    draft,
                    context,
                    "Desfiz a última alteração."
                    if before.history
                    else "Não há alteração para desfazer; esta é a foto original.",
                )

            draft = self._required_draft(context)
            if arguments.operation == "add_layer":
                return await self._add_layer(arguments, draft, context)
            if arguments.operation == "preview":
                return self._preview(draft, context, "Esta é a prévia atual.")
            if arguments.operation == "finalize":
                return self._finalize(arguments, draft, context)
            if arguments.operation == "text":
                return await self._text(arguments, draft, context)
            if arguments.operation == "remove_background":
                return await self._remove_background(draft, context)
            if arguments.operation == "replace_background":
                return await self._replace_background(arguments, draft, context)
            if arguments.operation == "edit":
                return await self._edit(arguments, draft, context)
        except (MediaRejected, StickerError, ImageProviderError) as error:
            return ToolOutput(summary=str(error), unmetered=True)
        return ToolOutput(summary="Operação de studio desconhecida.")

    def _start(
        self, arguments: PhotoStudioArguments, context: ToolContext
    ) -> ToolOutput:
        if not arguments.asset_id:
            return ToolOutput(summary="Envie uma foto para abrir o studio.")
        # Normaliza para PNG: a entrega final nunca sai com o tipo errado.
        output = self._save_image(
            render_photo(self._store.read(arguments.asset_id)),
            arguments.asset_id,
            context,
        )
        self._drafts.start(context.session_id, output.id)
        return _delivered(output, "Abri o studio com esta foto.")

    async def _add_layer(
        self,
        arguments: PhotoStudioArguments,
        draft: StudioDraft,
        context: ToolContext,
    ) -> ToolOutput:
        if not arguments.asset_id:
            return ToolOutput(summary="Envie a foto que deve entrar na montagem.")
        layer = await layer_photo(
            self._store, arguments.asset_id, arguments.keep_background, self._cutout
        )
        rendered = render_photo(
            self._store.read(draft.current_asset_id),
            overlays=[(layer, arguments.x, arguments.y, arguments.layer_size)],
        )
        return self._advance(
            rendered, draft, context, "Adicionei a foto à montagem; esta é a prévia."
        )

    async def _remove_background(
        self, draft: StudioDraft, context: ToolContext
    ) -> ToolOutput:
        cut = await self._cut_out(self._store.read(draft.current_asset_id))
        return self._advance(cut, draft, context, "Removi o fundo; esta é a prévia.")

    async def _replace_background(
        self,
        arguments: PhotoStudioArguments,
        draft: StudioDraft,
        context: ToolContext,
    ) -> ToolOutput:
        background = (arguments.background or "").strip().lower()
        source = self._store.read(draft.current_asset_id)
        summary = "Troquei o fundo; esta é a prévia."
        if background in _LOCAL_BACKGROUNDS or background.startswith("#"):
            if not has_transparency(source):
                source = await self._cut_out(source)
            return self._advance(
                composite_background(source, background), draft, context, summary
            )
        scene = arguments.prompt or arguments.background
        if not scene:
            return ToolOutput(
                summary="Descreva o ambiente que deve substituir o fundo."
            )
        provider = self._provider_required(
            "A troca de ambiente está desativada na configuração."
        )
        edited = await provider.edit(
            source,
            "Preserve a identidade, pose e contorno do sujeito principal. "
            f"Troque somente o ambiente por: {scene}. Não coloque texto na imagem.",
        )
        return self._advance(edited, draft, context, summary, unmetered=True)

    async def _edit(
        self,
        arguments: PhotoStudioArguments,
        draft: StudioDraft,
        context: ToolContext,
    ) -> ToolOutput:
        provider = self._provider_required("A edição por prompt está desativada.")
        if not arguments.prompt:
            return ToolOutput(summary="Descreva a montagem ou alteração que você quer.")
        edited = await provider.edit(
            self._store.read(draft.current_asset_id), arguments.prompt
        )
        return self._advance(
            edited,
            draft,
            context,
            "Apliquei a edição; esta é a prévia.",
            unmetered=True,
        )

    async def _text(
        self,
        arguments: PhotoStudioArguments,
        draft: StudioDraft,
        context: ToolContext,
    ) -> ToolOutput:
        if not arguments.text:
            return ToolOutput(summary="Diga qual texto deve entrar na imagem.")
        source = self._store.read(draft.current_asset_id)
        # A zona segura só vale para o meme; faixa e painel têm lugar próprio.
        look = arguments.position == "auto" and arguments.layout == "meme"
        region: TextRegion | None = None
        if look and self._vision is not None:
            try:
                regions = await self._vision.analyze(source, arguments.text)
                region = max(regions, key=lambda item: item.width * item.height)
            except ImageProviderError:
                pass  # sem zona segura, o texto vai embaixo
        on_top = arguments.position == "top"
        rendered = render_photo(
            source,
            caption=None if on_top else arguments.text,
            caption_top=arguments.text if on_top else None,
            region=region,
            layout=arguments.layout,
            theme=arguments.theme,
        )
        return self._advance(
            rendered,
            draft,
            context,
            "Adicionei o texto; esta é a prévia.",
            unmetered=look and self._vision is not None,
        )

    async def _cut_out(self, source: bytes) -> bytes:
        if self._cutout is None:
            raise StickerError("A remoção de fundo está desativada na configuração.")
        # Inferência local de alguns segundos: fora do laço de eventos.
        # Sem cortar rente: o novo fundo precisa do enquadramento original.
        return await asyncio.to_thread(self._cutout, source, crop=False)

    def _advance(
        self,
        data: bytes,
        draft: StudioDraft,
        context: ToolContext,
        summary: str,
        *,
        unmetered: bool = False,
    ) -> ToolOutput:
        """Guarda a nova versão como a atual do rascunho e a entrega como prévia."""
        output = self._save_image(data, draft.current_asset_id, context)
        self._drafts.set_current(context.session_id, output.id)
        return _delivered(output, summary, unmetered=unmetered)

    def _preview(
        self, draft: StudioDraft, context: ToolContext, summary: str
    ) -> ToolOutput:
        output = self._save_image(
            self._store.read(draft.current_asset_id), draft.current_asset_id, context
        )
        return _delivered(output, summary)

    def _finalize(
        self,
        arguments: PhotoStudioArguments,
        draft: StudioDraft,
        context: ToolContext,
    ) -> ToolOutput:
        source = self._store.read(draft.current_asset_id)
        self._store.withdraw(str(context.run_id), _PREVIEW)
        if arguments.output == "sticker":
            data = render_sticker(_trimmed(source))
            output = self._store.save(
                data,
                mime_type="image/webp",
                file_name="sticker-studio.webp",
                kind="sticker",
                source="edited",
                parent_id=draft.current_asset_id,
                run_id=str(context.run_id),
            )
            summary = "Finalizei a edição como figurinha pronta para o WhatsApp."
        else:
            output = self._store.save(
                source,
                mime_type="image/png",
                file_name="foto-studio.png",
                kind="image",
                source="edited",
                parent_id=draft.current_asset_id,
                run_id=str(context.run_id),
            )
            summary = "Finalizei a edição como foto."
        self._drafts.cancel(context.session_id)
        return _delivered(output, summary)

    def _save_image(
        self, data: bytes, parent_id: str, context: ToolContext
    ) -> MediaAsset:
        # Etapas encadeadas no mesmo turno entregam só a última prévia.
        self._store.withdraw(str(context.run_id), _PREVIEW)
        return self._store.save(
            data,
            mime_type="image/png",
            file_name=_PREVIEW,
            kind="image",
            source="edited",
            parent_id=parent_id,
            run_id=str(context.run_id),
        )

    def _required_draft(self, context: ToolContext) -> StudioDraft:
        draft = self._drafts.get(context.session_id)
        if draft is None:
            raise MediaRejected("Não há um studio ativo; envie uma foto para começar.")
        return draft

    def _provider_required(self, message: str) -> ImageProvider:
        if self._provider is None:
            raise ImageProviderError(message)
        return self._provider


def _delivered(
    asset: MediaAsset, summary: str, *, unmetered: bool = False
) -> ToolOutput:
    return ToolOutput(
        summary=summary,
        data={"asset_id": asset.id, "kind": asset.kind},
        unmetered=unmetered,
    )


def _trimmed(source: bytes) -> bytes:
    """Corta a margem transparente para o sujeito encher a figurinha."""
    from PIL import Image

    with Image.open(io.BytesIO(source)) as image:
        rgba = image.convert("RGBA")
    output = io.BytesIO()
    rgba.crop(subject_box(rgba)).save(output, format="PNG")
    return output.getvalue()

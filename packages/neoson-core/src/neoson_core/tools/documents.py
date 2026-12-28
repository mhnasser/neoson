"""Leva um anexo recebido no WhatsApp para a fila de documentos (ADR-021)."""

import asyncio
import re
import tempfile
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.media.assets import MediaAssetStore
from neoson_core.tools.registry import Tool, ToolOutput

# A extensão decide o caminho no DocumentStore; o tipo vem da ponte e o
# conteúdo é conferido pela assinatura lá dentro.
SUFFIXES = {
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/heic": ".heic",
    "image/heif": ".heic",
}
_UNSAFE = re.compile(r"[^\w.-]+")


class Ingested(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def created(self) -> bool: ...
    @property
    def extraction_state(self) -> str: ...


class DocumentIngest(Protocol):
    """O `DocumentStore`; recusas saem como `ValueError` com motivo fixo."""

    def ingest(self, path: Path, *, extract: bool) -> Ingested: ...
    def state(self, document_id: str) -> str | None: ...


class DocumentSaveArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9]+$")


class DocumentSave(Tool[DocumentSaveArguments]):
    name = "document_save"
    description = (
        "Guarda entre os documentos do dono um PDF, arquivo .txt/.md ou foto de "
        "documento (JPG, PNG, HEIC) recebido no WhatsApp, para consultar depois com "
        "memory_search. Use o asset_id do anexo. Para PDF e texto, use quando o dono "
        "enviar o arquivo; para foto, só quando ele pedir para guardar ou ler o "
        "documento da foto."
    )
    risk = RiskLevel.READ
    arguments = DocumentSaveArguments

    def __init__(
        self,
        media: MediaAssetStore,
        documents: DocumentIngest,
        *,
        extract: bool,
        wait: int = 20,
    ) -> None:
        self._media, self._documents, self._extract = media, documents, extract
        self._wait = wait

    async def run(
        self, arguments: DocumentSaveArguments, context: ToolContext
    ) -> ToolOutput:
        asset = self._media.get(arguments.asset_id)
        # Só o que o dono mandou; figurinhas e fotos geradas ficam de fora.
        if asset is None or asset.source != "whatsapp":
            return ToolOutput(summary="Não encontrei esse arquivo recebido.")
        suffix = SUFFIXES.get(asset.mime_type.split(";")[0].strip().lower())
        if suffix is None:
            return ToolOutput(
                summary="Guardo só PDF, .txt, .md e fotos JPG, PNG ou HEIC."
            )
        try:
            result = await asyncio.to_thread(
                self._ingest, asset.id, asset.file_name, suffix
            )
        except ValueError as error:
            return ToolOutput(summary=f"Não guardei o documento: {error}")
        state = await self._read(result, context.job_seconds(self._wait))
        # O título vem do conteúdo, que é de terceiros: não volta ao modelo.
        if state == "failed":
            summary = (
                "Guardei o arquivo, mas não consegui ler o texto dele: não vai "
                "aparecer na busca."
            )
        elif not result.created and state == "completed":
            summary = "Esse documento já estava guardado."
        elif state == "pending":
            summary = (
                "Documento recebido. A leitura roda em segundo plano e ele aparece "
                "na busca em alguns minutos."
            )
        else:
            summary = "Documento guardado e já disponível na busca."
        return ToolOutput(
            summary=summary,
            data={"document_id": result.id, "state": state},
        )

    async def _read(self, result: Ingested, seconds: int) -> str:
        """Espera a leitura curta terminar, para responder na mesma mensagem."""
        state = result.extraction_state
        for _ in range(seconds * 2):
            if state != "pending":
                break
            await asyncio.sleep(0.5)
            state = self._documents.state(result.id) or state
        return state

    def _ingest(self, asset_id: str, file_name: str, suffix: str) -> Ingested:
        data = self._media.read(asset_id)
        stem = _UNSAFE.sub("-", Path(file_name).stem)[:80].strip("-.") or "documento"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / f"{stem}{suffix}"
            path.write_bytes(data)
            return self._documents.ingest(path, extract=self._extract)

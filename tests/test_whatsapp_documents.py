import asyncio
import hashlib
import time
from pathlib import Path
from uuid import uuid4

import pytest
from test_document_extraction import pdf

from neoson_core.engine.loop import CONFIRMED_WRITES, INTERNAL_WRITE_TOOLS
from neoson_core.engine.tools import ToolContext
from neoson_core.media.assets import MediaAssetStore
from neoson_core.memory.document_jobs import DocumentExtractor
from neoson_core.memory.document_search import SqliteDocumentSearch
from neoson_core.memory.documents import DocumentStore
from neoson_core.tools.documents import DocumentSave, DocumentSaveArguments
from neoson_core.tools.registry import ToolOutput


@pytest.fixture
def env(tmp_path: Path) -> tuple[MediaAssetStore, DocumentStore, DocumentSave]:
    db = tmp_path / "data.db"
    media = MediaAssetStore(db, tmp_path / "media")
    documents = DocumentStore(db, tmp_path / "documents", tmp_path / "vault")
    return media, documents, DocumentSave(media, documents, extract=False, wait=0)


def save(tool: DocumentSave, asset_id: str):  # type: ignore[no-untyped-def]
    return asyncio.run(
        tool.run(
            DocumentSaveArguments(asset_id=asset_id), ToolContext(uuid4(), uuid4())
        )
    )


def test_pdf_from_whatsapp_is_queued_read_and_found(env) -> None:  # type: ignore[no-untyped-def]
    media, documents, tool = env
    asset = media.save(
        pdf("Contrato do apartamento", "Aluguel vence dia 10"),
        mime_type="application/pdf",
        file_name="contrato: final.pdf",
    )
    first = save(tool, asset.id)
    assert "segundo plano" in first.summary and first.data["state"] == "pending"
    assert "Contrato" not in first.summary
    assert DocumentExtractor(documents).process_once()
    hits = asyncio.run(SqliteDocumentSearch(media._db_path).search("Aluguel", 5))
    assert len(hits) == 1 and hits[0].page == 2
    assert save(tool, asset.id).summary == "Esse documento já estava guardado."


@pytest.mark.parametrize(
    ("content", "state", "answer"),
    [
        (pdf("Garantia de dois anos"), "completed", "já disponível na busca"),
        (b"%PDF-1.4 estragado", "failed", "não consegui ler o texto"),
    ],
)
def test_a_short_document_is_read_before_the_answer(  # type: ignore[no-untyped-def]
    env, content: bytes, state: str, answer: str
) -> None:
    media, documents, _ = env
    asset = media.save(content, mime_type="application/pdf", file_name="garantia.pdf")
    tool = DocumentSave(media, documents, extract=False, wait=30)

    async def ask_while_the_service_reads() -> ToolOutput:
        def service() -> None:  # Faz o papel do serviço de documentos.
            extractor = DocumentExtractor(documents)
            while documents.state(document_id) == "pending":
                extractor.process_once()
                time.sleep(0.05)

        document_id = hashlib.sha256(content).hexdigest()
        saving = asyncio.create_task(
            tool.run(
                DocumentSaveArguments(asset_id=asset.id), ToolContext(uuid4(), uuid4())
            )
        )
        while documents.state(document_id) is None:
            await asyncio.sleep(0.05)
        await asyncio.to_thread(service)
        return await saving

    result = asyncio.run(ask_while_the_service_reads())
    assert answer in result.summary and result.data["state"] == state


def test_text_file_is_searchable_at_once(env) -> None:  # type: ignore[no-untyped-def]
    media, _, tool = env
    asset = media.save(
        b"# Senha do wifi\n\nA rede da casa nova.",
        mime_type="text/markdown",
        file_name="notas.md",
    )
    assert (
        save(tool, asset.id).summary == "Documento guardado e já disponível na busca."
    )
    hits = asyncio.run(SqliteDocumentSearch(media._db_path).search("rede", 5))
    assert len(hits) == 1


def test_refuses_other_types_generated_media_and_bad_content(env) -> None:  # type: ignore[no-untyped-def]
    media, _, tool = env
    zip_file = media.save(b"PK\x03\x04", mime_type="application/zip")
    assert save(tool, zip_file.id).summary.startswith("Guardo só PDF")
    generated = media.save(b"%PDF-1.4", mime_type="application/pdf", source="generated")
    assert save(tool, generated.id).summary == "Não encontrei esse arquivo recebido."
    assert save(tool, "f" * 32).summary == "Não encontrei esse arquivo recebido."
    fake = media.save(b"not a pdf", mime_type="application/pdf")
    assert save(tool, fake.id).summary.startswith("Não guardei o documento:")


def test_saving_a_document_needs_the_owner_after_outside_content() -> None:
    assert "document_save" in INTERNAL_WRITE_TOOLS
    assert "document_save" in CONFIRMED_WRITES

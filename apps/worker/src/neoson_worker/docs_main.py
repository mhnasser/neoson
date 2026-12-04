"""Ingestão local de documentos de texto; mostra só IDs, títulos e contagens."""

import argparse
import time
from collections.abc import Sequence
from pathlib import Path

from neoson_core.infrastructure.config import ConfigError, ServerSettings, load_settings
from neoson_core.memory.document_jobs import DocumentExtractor
from neoson_core.memory.documents import DocumentLimits, DocumentRejected, DocumentStore
from neoson_worker.panels import refresh_memory_panel


def limits_for(settings: ServerSettings) -> DocumentLimits:
    return DocumentLimits(
        max_bytes=settings.document_max_bytes,
        max_chars=settings.document_max_chars,
        chunk_chars=settings.document_chunk_chars,
        pdf_max_bytes=settings.document_pdf_max_bytes,
        max_pages=settings.document_max_pages,
        extract_timeout_seconds=settings.document_extract_timeout_seconds,
        image_max_bytes=settings.document_image_max_bytes,
        max_pixels=settings.document_max_pixels,
        ocr_timeout_seconds=settings.document_ocr_timeout_seconds,
        ocr_min_confidence=settings.document_ocr_min_confidence,
        tesseract_command=tuple(settings.document_tesseract_command),
    )


def store_for(settings: ServerSettings) -> DocumentStore:
    return DocumentStore(
        settings.db_path,
        settings.documents_path,
        settings.vault_path,
        limits_for(settings),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="neoson-docs")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="ingere texto, PDF ou foto")
    ingest.add_argument("path", type=Path)
    commands.add_parser("list", help="lista os documentos ingeridos")
    forget = commands.add_parser("forget", help="esquece um documento pelo ID")
    forget.add_argument("id")
    retry = commands.add_parser("retry", help="reagenda uma extração que falhou")
    retry.add_argument("id")
    process = commands.add_parser("process", help="processa a fila de extração local")
    process.add_argument(
        "--once", action="store_true", help="processa no máximo um documento"
    )
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        store = store_for(settings)
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    if args.command == "retry":
        if not DocumentExtractor(store).retry(args.id):
            print("Documento não está ativo com extração falha.")
            return 1
        print(f"{args.id} | extração reagendada")
        return 0
    if args.command == "process":
        extractor = DocumentExtractor(store)
        try:
            while True:
                worked = extractor.process_once()
                if worked:
                    refresh_memory_panel(settings)
                if args.once:
                    return 0
                if not worked:
                    time.sleep(settings.worker_poll_seconds)
        except KeyboardInterrupt:
            return 0
    if args.command == "ingest":
        try:
            # Fatos só com o grafo ligado; o worker de extração os processa depois.
            result = store.ingest(args.path, extract=settings.memory_graph_enabled)
        except DocumentRejected as error:
            raise SystemExit(f"Documento recusado: {error}") from None
        refresh_memory_panel(settings)
        state = "ingerido" if result.created else "já existia"
        print(f"{result.id} | {state} | {result.chunks} trecho(s) | {result.title}")
        if result.extraction_state != "completed":
            print(
                f"Extração: {result.extraction_state}. Use neoson-docs process --once."
            )
        if result.created and not settings.memory_graph_enabled:
            print("Grafo desligado: nenhum fato será extraído deste documento.")
        return 0
    if args.command == "list":
        documents = store.list()
        if not documents:
            print("Nenhum documento.")
        for doc in documents:
            print(
                f"{doc.id} | {doc.status} | {doc.chars} caracteres | "
                f"{doc.chunks} trecho(s) | {doc.ingested_at[:10]} | {doc.title}"
                f" | extração {doc.extraction_state}"
                + (f" | motivo {doc.extraction_error}" if doc.extraction_error else "")
            )
        return 0
    if not store.forget(args.id):
        print("Documento não encontrado ou já esquecido.")
        return 1
    refresh_memory_panel(settings)
    print(f"{args.id} | esquecido")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

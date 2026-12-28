"""Perguntas sobre fotos mandadas pelo WhatsApp (`photo_look`)."""

import asyncio
import io
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from neoson_core.engine.tools import ToolContext, from_outside, offered
from neoson_core.infrastructure.config import load_settings
from neoson_core.media.assets import MediaAssetStore
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_gateway.camera import PhotoArguments, PhotoLook
from neoson_gateway.composition import build_tools

Image = pytest.importorskip("PIL.Image")


class Phone:
    def __init__(self, tmp_path: Path, answer: str | Exception = "Um cacto.") -> None:
        self.store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
        self.answer = answer
        self.seen: list[tuple[list[Any], str]] = []

    def send(self, data: bytes, mime_type: str = "image/jpeg") -> str:
        return self.store.save(data, mime_type=mime_type).id

    async def _describe(self, photos: Sequence[bytes], question: str) -> str:
        assert all(photo.startswith(b"\xff\xd8") for photo in photos)
        self.seen.append(([Image.open(io.BytesIO(p)) for p in photos], question))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def ask(self, *asset_ids: str, question: str = "Que planta é essa?") -> Any:
        look = PhotoLook("fake", "vision-model", self.store, self._describe)
        arguments = PhotoArguments(asset_ids=list(asset_ids), question=question)
        return asyncio.run(look.run(arguments, ToolContext(uuid4(), uuid4())))


def encoded(image: Any, kind: str = "JPEG", **options: Any) -> bytes:
    output = io.BytesIO()
    image.save(output, format=kind, **options)
    return output.getvalue()


def test_the_question_is_answered_by_looking_at_the_photo(tmp_path: Path) -> None:
    phone = Phone(tmp_path)
    result = phone.ask(phone.send(encoded(Image.new("RGB", (4000, 3000), "green"))))
    assert result.summary == "Um cacto."
    assert result.unmetered  # O custo da visão não entra na estimativa do run.
    [([photo], question)] = phone.seen
    assert question == "Que planta é essa?"
    assert photo.size == (1536, 1152)


def test_a_sideways_photo_and_a_sticker_are_seen_as_the_owner_sees_them(
    tmp_path: Path,
) -> None:
    phone = Phone(tmp_path)
    turned = Image.new("RGB", (300, 200), "green")
    exif = turned.getexif()
    exif[0x0112] = 6  # Tirada com o celular em pé.
    sticker = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    phone.ask(
        phone.send(encoded(turned, exif=exif)),
        phone.send(encoded(sticker, "WEBP"), "image/webp"),
    )
    [([first, second], _)] = phone.seen
    assert first.size == (200, 300)
    assert not first.getexif()  # Nem local nem aparelho saem daqui.
    assert min(second.getpixel((50, 50))) > 250  # Transparente vira branco.


def test_missing_or_unreadable_files_never_reach_the_provider(tmp_path: Path) -> None:
    phone = Phone(tmp_path)
    assert "Não encontrei" in phone.ask("f" * 32).summary
    video = phone.send(b"\x00\x00\x00\x18ftypmp42", "video/mp4")
    assert "Não vi" in phone.ask(video).summary
    assert phone.seen == []


def test_a_provider_failure_does_not_pretend_it_saw(tmp_path: Path) -> None:
    phone = Phone(tmp_path, RuntimeError("private detail"))
    result = phone.ask(phone.send(encoded(Image.new("RGB", (10, 10)))))
    assert "Não vi" in result.summary and "private" not in result.summary


def test_photo_text_counts_as_outside_content_and_only_whatsapp_asks() -> None:
    assert from_outside("photo_look")
    assert offered("photo_look", "whatsapp")
    assert not offered("photo_look", "voice") and not offered("photo_look", "task")


def test_the_tool_needs_the_image_provider_the_owner_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("NEOSON_LLM_MODEL", "vision-model")
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setenv("NEOSON_MEDIA_ENABLED", "true")
    monkeypatch.setenv("NEOSON_MEDIA_PATH", str(tmp_path / "media"))

    def names() -> set[str]:
        settings = load_settings(env_file=None)
        memory = SqliteCuratedMemory(settings.db_path)
        tools = build_tools(settings, memory, lambda: datetime.now(UTC))
        return {spec.name for spec in tools.specs()}

    assert "photo_look" not in names()
    monkeypatch.setenv("NEOSON_MEDIA_PROVIDER", "openai")
    assert "photo_look" in names()

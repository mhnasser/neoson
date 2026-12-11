import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from neoson_core.engine import ToolCall, ToolResultStatus
from neoson_core.engine.tools import ToolContext
from neoson_core.infrastructure.config import load_settings
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.tools.registry import ToolRegistry
from neoson_gateway.camera import MAX_JPEG_BYTES, CameraLook, capture_photo
from neoson_gateway.composition import build_tools


def test_camera_look_describes_one_photo_and_handles_failures() -> None:
    photo = b"\xff\xd8photo\xff\xd9"
    seen: list[bytes] = []

    async def capture() -> bytes:
        return photo

    async def describe(data: bytes) -> str:
        seen.append(data)
        return "Vejo uma mesa."

    registry = ToolRegistry([CameraLook("fake", "vision-model", capture, describe)])
    context = ToolContext(uuid4(), uuid4())
    call = ToolCall("c1", "camera_look", {})
    result = asyncio.run(registry.execute(call, context))
    assert result.status is ToolResultStatus.OK
    assert result.summary == "Vejo uma mesa."
    assert seen == [photo]

    async def failed_capture() -> bytes:
        raise OSError("private camera path")

    registry = ToolRegistry(
        [CameraLook("fake", "vision-model", failed_capture, describe)]
    )
    result = asyncio.run(registry.execute(call, context))
    assert "Não vi o ambiente" in result.summary
    assert "private" not in result.summary
    assert seen == [photo]

    async def failed_describe(data: bytes) -> str:
        raise RuntimeError("private provider error")

    registry = ToolRegistry(
        [CameraLook("fake", "vision-model", capture, failed_describe)]
    )
    result = asyncio.run(registry.execute(call, context))
    assert "Não vi o ambiente" in result.summary
    assert "private" not in result.summary


def test_vision_request_sends_one_image_without_provider_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[dict[str, object]] = []

    class Responses:
        async def create(self, **kwargs: object) -> object:
            requests.append(kwargs)
            return type("Response", (), {"output_text": "Uma cadeira."})()

    class Client:
        responses = Responses()

    monkeypatch.setattr("neoson_gateway.camera.fresh_client", lambda *args: Client())
    look = CameraLook("fake", "vision-model")
    assert asyncio.run(look._describe(b"\xff\xd8photo\xff\xd9")) == "Uma cadeira."
    request = requests[0]
    assert request["model"] == "vision-model"
    assert request["store"] is False
    image = request["input"][0]["content"][1]  # type: ignore[index]
    assert image["type"] == "input_image"
    assert image["image_url"].startswith("data:image/jpeg;base64,")
    assert image["detail"] == "low"


def test_capture_rejects_oversize_and_stops_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Process:
        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(b"\xff\xd8" + b"x" * MAX_JPEG_BYTES)
            self.returncode: int | None = None
            self.killed = False

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

        async def wait(self) -> int:
            return self.returncode or 0

    async def run() -> bool:
        process = Process()

        async def spawn(*args: object, **kwargs: object) -> Process:
            assert args[0] == "rpicam-still"
            assert "-o" in args and "-" in args
            return process

        monkeypatch.setattr(
            "neoson_gateway.camera.asyncio.create_subprocess_exec", spawn
        )
        with pytest.raises(ValueError, match="limite"):
            await capture_photo()
        return process.killed

    assert asyncio.run(run())


def test_camera_tool_is_opt_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("NEOSON_LLM_MODEL", "vision-model")

    def names() -> set[str]:
        settings = load_settings(env_file=None)
        tools = build_tools(
            settings, SqliteCuratedMemory(settings.db_path), lambda: datetime.now(UTC)
        )
        return {spec.name for spec in tools.specs()}

    # A tela da câmera vem junto: sem câmera ligada, nenhuma das duas.
    assert {"camera_look", "screen_view"}.isdisjoint(names())
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setenv("NEOSON_CAMERA_LOOK_ENABLED", "true")
    assert {"camera_look", "screen_view"} <= names()

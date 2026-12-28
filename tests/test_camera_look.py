import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from neoson_core.engine import (
    AgentLoop,
    Budget,
    ToolCall,
    ToolResultStatus,
    UserMessage,
)
from neoson_core.engine.tools import ToolContext
from neoson_core.infrastructure.config import load_settings
from neoson_core.media.assets import MediaAssetStore
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.tools.conversation import ScreenView
from neoson_core.tools.registry import ToolRegistry
from neoson_gateway.camera import (
    MAX_JPEG_BYTES,
    CameraLook,
    CameraPhoto,
    capture_photo,
)
from neoson_gateway.composition import build_tools

PHOTO = b"\xff\xd8photo\xff\xd9"


async def capture() -> bytes:
    return PHOTO


def test_camera_photo_saves_one_image_for_the_run(tmp_path: Path) -> None:
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    call = ToolCall("c1", "camera_photo", {})
    context = ToolContext(uuid4(), uuid4())
    result = asyncio.run(
        ToolRegistry([CameraPhoto(store, capture)]).execute(call, context)
    )
    assert result.status is ToolResultStatus.OK
    [asset] = store.outputs_for_run(str(context.run_id))
    assert (asset.kind, asset.mime_type, asset.source) == (
        "image",
        "image/jpeg",
        "camera",
    )
    assert store.read(asset.id) == PHOTO

    async def failed() -> bytes:
        raise OSError("private camera path")

    other = ToolContext(uuid4(), uuid4())
    result = asyncio.run(
        ToolRegistry([CameraPhoto(store, failed)]).execute(call, other)
    )
    assert "Não consegui" in result.summary
    assert "private" not in result.summary
    assert store.outputs_for_run(str(other.run_id)) == []


@pytest.mark.parametrize(
    ("channel", "offered"),
    [("whatsapp", True), ("voice", False), ("task", False), ("http", False)],
)
def test_camera_photo_is_offered_only_in_whatsapp(
    tmp_path: Path, channel: str, offered: bool
) -> None:
    # Só a ponte do WhatsApp envia o anexo; nos outros canais a foto ficaria guardada.
    store = MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")
    provider = ScriptedProvider([call_tool("camera_photo", {}), reply("Ok.")])
    loop = AgentLoop(
        provider,
        RulesRouter("balanced"),
        Budget(3, 5),
        tools=ToolRegistry([CameraPhoto(store, capture)]),
    )
    result = asyncio.run(loop.run(UserMessage("Me manda uma foto", channel=channel)))
    assert ("camera_photo" in {s.name for s in provider.requests[0].tools}) is offered
    assert bool(store.outputs_for_run(str(result.run_id))) is offered


def test_only_camera_tools_ask_the_robot_for_its_camera() -> None:
    async def describe(data: bytes, question: str) -> str:
        return "Vejo uma mesa."

    seen: list[str] = []
    provider = ScriptedProvider(
        [
            call_tool("screen_view", {"view": "face"}),
            call_tool("camera_look", {}),
            reply("Uma mesa."),
        ]
    )
    loop = AgentLoop(
        provider,
        RulesRouter("balanced"),
        Budget(4, 5),
        tools=ToolRegistry(
            [ScreenView(), CameraLook("fake", "vision-model", capture, describe)]
        ),
    )
    asyncio.run(
        loop.run(
            UserMessage("O que você vê?", channel="voice", on_activity=seen.append)
        )
    )
    assert [s for s in seen if s != "thinking"] == ["using_tool", "using_camera"]


def test_camera_look_describes_one_photo_and_handles_failures() -> None:
    photo = b"\xff\xd8photo\xff\xd9"
    seen: list[tuple[bytes, str]] = []
    question = "Que horas marca o relógio?"

    async def capture() -> bytes:
        return photo

    async def describe(data: bytes, question: str) -> str:
        seen.append((data, question))
        return "Vejo uma mesa."

    registry = ToolRegistry([CameraLook("fake", "vision-model", capture, describe)])
    context = ToolContext(uuid4(), uuid4())
    call = ToolCall("c1", "camera_look", {"question": question})
    result = asyncio.run(registry.execute(call, context))
    assert result.status is ToolResultStatus.OK
    assert result.summary == "Vejo uma mesa."
    assert seen == [(photo, question)]

    async def failed_capture() -> bytes:
        raise OSError("private camera path")

    registry = ToolRegistry(
        [CameraLook("fake", "vision-model", failed_capture, describe)]
    )
    result = asyncio.run(registry.execute(call, context))
    assert "Não vi o ambiente" in result.summary
    assert "private" not in result.summary
    assert seen == [(photo, question)]

    async def failed_describe(data: bytes, question: str) -> str:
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
    photo = b"\xff\xd8photo\xff\xd9"
    assert asyncio.run(look._describe(photo, "Que cor é a mesa?")) == "Uma cadeira."
    asyncio.run(look._describe(photo, ""))
    request = requests[0]
    assert request["model"] == "vision-model"
    assert request["store"] is False
    texts = [r["input"][0]["content"][0]["text"] for r in requests]  # type: ignore[index]
    assert texts[0].endswith("a: Que cor é a mesa?")
    assert texts[1] == "O que aparece nesta foto?"  # sem pergunta, a cena toda
    image = request["input"][0]["content"][1]  # type: ignore[index]
    assert image["type"] == "input_image"
    assert image["image_url"].startswith("data:image/jpeg;base64,")
    assert image["detail"] == "high"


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
            await capture_photo(attempts=1)
        return process.killed

    assert asyncio.run(run())


def test_capture_retries_while_the_robot_releases_the_camera(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Process:
        def __init__(self, data: bytes, code: int) -> None:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(data)
            self.stdout.feed_eof()
            self.returncode: int | None = code

        async def wait(self) -> int:
            return self.returncode or 0

    # Prévia ainda aberta: a 1ª tentativa falha; a 2ª pega a câmera livre.
    outcomes = [(b"", 1), (PHOTO, 0), (b"", 1), (b"", 1)]

    async def spawn(*args: object, **kwargs: object) -> Process:
        return Process(*outcomes.pop(0))

    async def run() -> None:
        assert await capture_photo(pause=0) == PHOTO
        with pytest.raises(ValueError, match="inválida"):
            await capture_photo(attempts=2, pause=0)

    monkeypatch.setattr("neoson_gateway.camera.asyncio.create_subprocess_exec", spawn)
    asyncio.run(run())
    assert not outcomes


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
    assert {"camera_look", "screen_view", "camera_photo"}.isdisjoint(names())
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setenv("NEOSON_CAMERA_LOOK_ENABLED", "true")
    assert {"camera_look", "screen_view"} <= names()
    # Sem mídia ligada não há como enviar a foto.
    assert "camera_photo" not in names()
    monkeypatch.setenv("NEOSON_MEDIA_ENABLED", "true")
    monkeypatch.setenv("NEOSON_MEDIA_PATH", str(tmp_path / "media"))
    assert "camera_photo" in names()

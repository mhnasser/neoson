"""Navegador no sandbox da Pi: contrato do wrapper, ferramentas e política de envio."""

import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from infra import sandbox_run
from neoson_core.engine import ToolResultStatus
from neoson_core.engine.tools import (
    NO_VOICE_TOOLS,
    RiskLevel,
    ToolContext,
    from_outside,
    offered,
)
from neoson_core.media.assets import MediaAssetStore
from neoson_core.tools.browser import (
    BLOCKED,
    BROWSER_TOOLS,
    CHANGED,
    BrowserFill,
    BrowserRead,
    BrowserSubmit,
)
from neoson_core.tools.sandbox import SudoSandbox

FAKE = Path(__file__).parent / "fixtures/fake_sandbox.py"
SESSION = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
FORM = "https://exemplo.com.br/contato"
FIELDS = [{"selector": "#nome", "value": "Ana"}]


def request(**fields: object) -> bytes:
    body = {"session": SESSION, "kind": "browser", "url": FORM, "content": "{}"}
    return json.dumps({**body, **fields}).encode()


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "javascript:alert(1)", "ftp://x", "https://a b", ""],
)
def test_the_wrapper_only_opens_web_urls(url: str) -> None:
    with pytest.raises(sandbox_run.Refused):
        sandbox_run.validate(request(url=url))


def test_the_browser_unit_runs_the_fixed_script_with_room_for_chromium() -> None:
    parsed = sandbox_run.validate(request())
    argv = sandbox_run.unit_argv(
        parsed, Path("/var/lib/neoson-sandbox/ws") / SESSION, "neoson-sb-x", memory="1G"
    )

    properties = {argv[i + 1] for i, item in enumerate(argv) if item == "-p"}
    assert {"TasksMax=256", "MemoryMax=1G", "ProtectHome=yes"} <= properties
    assert "TemporaryFileSystem=/var/lib/neoson-sandbox/ws:ro" in properties
    assert f"BindPaths=/var/lib/neoson-sandbox/ws/{SESSION}" in properties
    assert argv[-4:] == [*sandbox_run.BROWSER, FORM]


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SudoSandbox:
    monkeypatch.setenv("FAKE_SANDBOX_ROOT", str(tmp_path))
    return SudoSandbox([sys.executable, str(FAKE)])


@pytest.fixture
def media(tmp_path: Path) -> MediaAssetStore:
    return MediaAssetStore(tmp_path / "db.sqlite", tmp_path / "media")


def test_reading_returns_the_rendered_text_and_a_screenshot_on_request(
    runner: SudoSandbox, media: MediaAssetStore
) -> None:
    tool, ctx = BrowserRead(runner, media), ToolContext(uuid4(), uuid4())

    plain = asyncio.run(tool.run(tool.arguments(url=FORM), ctx))
    assert f"Conteúdo de {FORM}" in plain.summary
    assert media.outputs_for_run(str(ctx.run_id)) == []

    shot = asyncio.run(tool.run(tool.arguments(url=FORM, screenshot=True), ctx))
    [asset] = media.outputs_for_run(str(ctx.run_id))
    assert "Captura" in shot.summary and asset.kind == "image"


def test_filling_never_sends_and_submitting_needs_the_same_fingerprint(
    runner: SudoSandbox, media: MediaAssetStore
) -> None:
    ctx = ToolContext(uuid4(), uuid4())
    fill = BrowserFill(runner, media)
    filled = asyncio.run(
        fill.run(fill.arguments(url=FORM, fields=FIELDS, submit="#enviar"), ctx)
    )
    fingerprint = str(filled.data["fingerprint"])
    assert "nada foi digitado nem enviado" in filled.summary
    assert len(fingerprint) == 64
    assert f"Destino do envio: {FORM}/enviado" in filled.summary
    assert "Também vai junto: token=abc (oculto), news=true" in filled.summary
    assert len(media.outputs_for_run(str(ctx.run_id))) == 1

    submit = BrowserSubmit(runner)
    sent = asyncio.run(
        submit.run(
            submit.arguments(
                url=FORM, fields=FIELDS, submit="#enviar", fingerprint=fingerprint
            ),
            ctx,
        )
    )
    assert sent.status is ToolResultStatus.OK
    assert "Mensagem recebida" in sent.summary

    other = [{"selector": "#nome", "value": "Outra pessoa"}]
    refused = asyncio.run(
        submit.run(
            submit.arguments(
                url=FORM, fields=other, submit="#enviar", fingerprint=fingerprint
            ),
            ctx,
        )
    )
    assert refused.status is ToolResultStatus.ERROR and refused.summary == CHANGED


def test_a_page_that_changed_or_failed_sends_nothing(runner: SudoSandbox) -> None:
    submit, ctx = BrowserSubmit(runner), ToolContext(uuid4(), uuid4())
    changed = asyncio.run(
        submit.run(
            submit.arguments(
                url=FORM + "/mudou", fields=FIELDS, submit="#x", fingerprint="a" * 64
            ),
            ctx,
        )
    )
    assert changed.summary == CHANGED

    fill = BrowserFill(runner)
    detour = FORM + "/desvio"
    printed = asyncio.run(
        fill.run(fill.arguments(url=detour, fields=FIELDS, submit="#x"), ctx)
    ).data["fingerprint"]
    blocked = asyncio.run(
        submit.run(
            submit.arguments(
                url=detour, fields=FIELDS, submit="#x", fingerprint=str(printed)
            ),
            ctx,
        )
    )
    assert blocked.summary == BLOCKED and blocked.status is ToolResultStatus.ERROR

    read = BrowserRead(runner)
    failed = asyncio.run(read.run(read.arguments(url=FORM + "/erro"), ctx))
    assert failed.status is ToolResultStatus.ERROR
    assert "seletor ausente" in failed.summary


def test_only_submitting_asks_the_owner_and_never_from_a_background_task() -> None:
    assert BrowserRead.risk is RiskLevel.READ and BrowserFill.risk is RiskLevel.READ
    assert BrowserSubmit.risk is RiskLevel.SENSITIVE_WRITE
    assert not offered("browser_submit", "task")
    assert offered("browser_submit", "whatsapp") and offered("browser_read", "task")
    for name in BROWSER_TOOLS:
        assert from_outside(name) and name in NO_VOICE_TOOLS

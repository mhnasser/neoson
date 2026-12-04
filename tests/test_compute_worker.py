from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from test_document_extraction import Env, pdf

from neoson_contracts.api.v1.compute import ComputeJob
from neoson_core.engine import EchoEngine
from neoson_core.infrastructure.config import ConfigError
from neoson_core.memory.documents import DocumentLimits, DocumentRejected
from neoson_gateway.app import create_app
from neoson_worker import compute_main
from neoson_worker.compute_main import gateway_url, job_limits, process_once, run

LOCAL = DocumentLimits()
STATE = (
    "SELECT d.extraction_state, j.status, j.last_error FROM documents d "
    "JOIN document_extraction_jobs j ON j.document_id = d.id"
)


class Node:
    """Cliente httpx2 do worker ligado ao gateway real em memória, sem rede."""

    def __init__(
        self,
        env: Env,
        token: str = "worker-token",
        before: Callable[[str], None] | None = None,
        tamper: Callable[[bytes], bytes] | None = None,
    ) -> None:
        self.paths: list[str] = []
        gateway = TestClient(
            create_app(
                EchoEngine(),
                "owner-token",
                compute=env.extractor,
                compute_api_token="worker-token",
            )
        )

        def handle(request: httpx2.Request) -> httpx2.Response:
            name = request.url.path.rsplit("/", 1)[-1]
            self.paths.append(name)
            if before:
                before(name)
            reply = gateway.request(
                request.method,
                request.url.path,
                content=request.content,
                headers={
                    key: request.headers[key]
                    for key in ("authorization", "content-type")
                    if key in request.headers
                },
            )
            content = reply.content
            if tamper and name == "input":
                content = tamper(content)
            return httpx2.Response(reply.status_code, content=content)

        self.http = httpx2.Client(
            base_url="http://127.0.0.1:8001",
            transport=httpx2.MockTransport(handle),
            headers={"Authorization": f"Bearer {token}"},
        )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    env = Env(tmp_path, max_chars=100, max_pages=2)
    env.ingest(pdf("Atlas do notebook"))
    return env


def test_node_extracts_reserved_pdf_through_the_real_api(env: Env) -> None:
    node = Node(env)
    assert process_once(node.http, LOCAL)
    assert node.paths == ["claim", "input", "complete"]
    assert env.rows(STATE) == [("completed", "completed", None)]
    assert "Atlas do notebook" in env.rows("SELECT text FROM document_chunks")[0][0]
    assert not process_once(node.http, LOCAL)


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        ("encrypted", ("failed", "failed", "encrypted")),
        ("source_changed", ("failed", "failed", "parser_failure")),
        ("timeout", ("pending", "pending", "timeout")),
    ],
)
def test_parser_failures_are_sent_as_contract_codes(
    env: Env, monkeypatch: pytest.MonkeyPatch, raised: str, expected: tuple[str, ...]
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise DocumentRejected(raised)

    monkeypatch.setattr(compute_main, "parse", fail)
    assert process_once(Node(env).http, LOCAL)
    assert env.rows(STATE) == [expected]


@pytest.mark.parametrize("moment", ["input", "complete"])
def test_forgotten_source_during_the_job_has_no_effect(env: Env, moment: str) -> None:
    (document_id,) = env.rows("SELECT id FROM documents")[0]

    def forget(name: str) -> None:
        if name == moment:
            env.store.forget(document_id)

    node = Node(env, before=forget)
    assert process_once(node.http, LOCAL)
    assert node.paths[-1] == moment
    assert env.rows("SELECT COUNT(*) FROM document_chunks") == [(0,)]
    assert env.rows("SELECT COUNT(*) FROM document_pages") == [(0,)]


@pytest.mark.parametrize(
    "tamper", [lambda data: data[:-1] + b"x", lambda data: data + b"x"]
)
def test_tampered_bytes_are_abandoned_without_result(
    env: Env, tamper: Callable[[bytes], bytes]
) -> None:
    node = Node(env, tamper=tamper)
    assert process_once(node.http, LOCAL)
    assert node.paths == ["claim", "input"]
    assert env.rows(STATE) == [("pending", "leased", None)]


def test_server_can_only_tighten_local_limits() -> None:
    job = ComputeJob(
        job_id="a" * 64,
        lease_id="b" * 30,
        source_sha256="c" * 64,
        expires_at=datetime.now(UTC),
        kind="pdf",
        size_bytes=10,
        limits={
            "max_pages": 500,
            "max_chars": 50,
            "max_pixels": 10**12,
            "extract_timeout_seconds": 999,
            "ocr_timeout_seconds": 1,
        },
    )
    local = DocumentLimits(max_pages=3, extract_timeout_seconds=20)
    limits = job_limits(job, local)
    assert (
        limits.max_pages,
        limits.max_chars,
        limits.max_pixels,
        limits.extract_timeout_seconds,
        limits.ocr_timeout_seconds,
    ) == (3, 50, local.max_pixels, 20, 1)
    del job.limits["max_pages"]
    with pytest.raises(KeyError):
        job_limits(job, local)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "http://neoson-pi.local:8000",
        "http://127.0.0.1.example.com",
        "ftp://127.0.0.1",
        f"https://user:pw{chr(64)}neoson-pi.local",
        "https://neoson-pi.local/?token=x",
    ],
)
def test_gateway_url_requires_tls_or_loopback(url: str | None) -> None:
    with pytest.raises(ConfigError):
        gateway_url(url)


def test_gateway_url_accepts_tls_and_ssh_tunnel() -> None:
    for url in (
        "http://127.0.0.1:8001",
        "http://localhost:8001/",
        "http://[::1]:8001",
        "https://neoson-pi.local",
    ):
        assert gateway_url(url) == url.rstrip("/")


def test_rejected_token_stops_the_worker(env: Env) -> None:
    def never(seconds: float) -> None:
        pytest.fail("token recusado não deve ser repetido")

    assert run(Node(env, token="owner-token").http, LOCAL, 5, sleep=never) == 1
    assert env.rows(STATE) == [("pending", "pending", None)]


def test_idle_and_unreachable_gateway_wait_without_spinning() -> None:
    replies: list[Any] = [httpx2.ConnectError("offline"), 503, 204]

    def handle(request: httpx2.Request) -> httpx2.Response:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return httpx2.Response(reply)

    pauses: list[float] = []

    class Stop(Exception):
        pass

    def sleep(seconds: float) -> None:
        pauses.append(seconds)
        if not replies:
            raise Stop

    http = httpx2.Client(
        base_url="http://127.0.0.1:8001", transport=httpx2.MockTransport(handle)
    )
    with pytest.raises(Stop):
        run(http, LOCAL, 5, sleep=sleep)
    assert pauses == [30, 30, 5]
    replies[:] = [204]
    assert run(http, LOCAL, 5, once=True) == 0

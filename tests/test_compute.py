import io
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from neoson_contracts.api.v1.compute import ComputeJob
from neoson_core.engine import EchoEngine
from neoson_core.engine.voice import VoicePipeline, pcm_wav
from neoson_core.infrastructure.config import ConfigError, ServerSettings
from neoson_core.infrastructure.db import connect
from neoson_core.memory.document_jobs import DocumentExtractor
from neoson_core.memory.documents import DocumentLimits, DocumentStore
from neoson_core.providers.fake_speech import FakeSpeech
from neoson_gateway.app import create_app
from neoson_gateway.composition import build_compute


class Setup:
    def __init__(self, root: Path):
        self.now = datetime(2026, 12, 3, 12, tzinfo=UTC)
        self.db = root / "data.db"
        self.store = DocumentStore(
            self.db,
            root / "originals",
            root / "vault",
            DocumentLimits(max_chars=100, max_pages=2),
            clock=lambda: self.now,
        )
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        output = io.BytesIO()
        writer.write(output)
        self.data = output.getvalue()
        source = root / "sample.pdf"
        source.write_bytes(self.data)
        self.doc = self.store.ingest(source, extract=True)
        self.queue = DocumentExtractor(self.store)
        speech = FakeSpeech()
        engine = EchoEngine()
        self.http = TestClient(
            create_app(
                engine,
                "owner-token",
                voice=VoicePipeline(engine, speech, speech),
                compute=self.queue,
                compute_api_token="worker-token",
            )
        )
        self.http.headers["Authorization"] = "Bearer worker-token"

    def claim(self) -> ComputeJob:
        reply = self.http.post("/api/v1/compute/claim", json={"capabilities": ["pdf"]})
        assert reply.status_code == 200
        assert reply.headers["cache-control"] == "no-store"
        return ComputeJob.model_validate_json(reply.content)

    def body(self, lease: ComputeJob) -> dict[str, Any]:
        return {"lease_id": lease.lease_id, "source_sha256": lease.source_sha256}

    def finish(self, lease: ComputeJob, **changes: Any) -> Any:
        body = {
            **self.body(lease),
            "pages": [{"page": 1, "route": "text", "text": "Atlas"}],
        }
        body.update(changes)
        return self.http.post(
            f"/api/v1/compute/jobs/{lease.job_id}/complete", json=body
        )


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_remote_roundtrip_is_durable_idempotent_and_exclusive(setup: Setup) -> None:
    lease = setup.claim()
    assert lease.kind == "pdf" and lease.size_bytes == len(setup.data)
    assert not DocumentExtractor(setup.store).process_once()
    assert (
        setup.http.post(
            "/api/v1/compute/claim", json={"capabilities": ["pdf"]}
        ).status_code
        == 204
    )
    url = f"/api/v1/compute/jobs/{lease.job_id}/input"
    assert setup.http.post(url, json=setup.body(lease)).content == setup.data
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: setup.finish(lease), range(2)))
    assert [reply.status_code for reply in replies] == [204, 204]
    # Novo adaptador/cliente, mesmo banco: recibo sobrevive ao processo.
    setup.queue = DocumentExtractor(setup.store)
    setup.queue.complete(
        lease.job_id,
        lease.lease_id,
        lease.source_sha256,
        [
            {
                "page": 1,
                "route": "text",
                "text": "Atlas",
            }
        ],
    )
    assert (
        setup.finish(
            lease, pages=[{"page": 1, "route": "text", "text": "Outro"}]
        ).status_code
        == 409
    )
    with closing(connect(setup.db)) as c:
        assert c.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0] == 1
        row = c.execute(
            "SELECT completed_lease_hash FROM document_extraction_jobs"
        ).fetchone()
        assert row[0] != lease.lease_id and len(row[0]) == 64
    assert setup.store.forget(lease.job_id)
    assert setup.finish(lease).status_code == 409


def test_atomic_claim_expiration_and_no_polling_attempts(setup: Setup) -> None:
    # Nenhum nó disponível não gera novas tentativas.
    with closing(connect(setup.db)) as c:
        assert (
            c.execute("SELECT attempts FROM document_extraction_jobs").fetchone()[0]
            == 0
        )
    with ThreadPoolExecutor(2) as pool:
        claims = list(pool.map(lambda _: setup.queue.claim(("pdf",)), range(2)))
    (first,) = [item for item in claims if item is not None]
    setup.now += timedelta(seconds=91)
    second = setup.claim()
    assert first.lease_id != second.lease_id
    old = ComputeJob(
        job_id=first.job_id,
        lease_id=first.lease_id,
        source_sha256=first.source_sha256,
        expires_at=first.expires_at,
        kind=first.kind,
        size_bytes=first.size_bytes,
        limits=dict(first.limits),
    )
    assert setup.finish(old).status_code == 409
    assert setup.finish(second).status_code == 204


@pytest.mark.parametrize(
    "change", ["secret", "hash", "forgotten", "modified", "missing"]
)
def test_invalid_reservation_or_source_never_creates_effects(
    setup: Setup, change: str
) -> None:
    lease = setup.claim()
    if change == "secret":
        lease.lease_id = "x" * 43
    elif change == "hash":
        lease.source_sha256 = "0" * 64
    elif change == "forgotten":
        setup.store.forget(lease.job_id)
    elif change == "modified":
        (setup.store._store / f"{lease.job_id}.pdf").write_bytes(b"changed")
    else:
        (setup.store._store / f"{lease.job_id}.pdf").unlink()
    assert (
        setup.http.post(
            f"/api/v1/compute/jobs/{lease.job_id}/input", json=setup.body(lease)
        ).status_code
        == 409
    )
    assert setup.finish(lease).status_code == 409
    assert not setup.doc.note.exists()


def test_auth_schema_limits_and_failed_jobs(setup: Setup) -> None:
    for token in ("", "owner-token", "wrong-token"):
        assert (
            setup.http.post(
                "/api/v1/compute/claim",
                json={"capabilities": ["pdf"]},
                headers={"Authorization": "Bearer " + token},
            ).status_code
            == 401
        )
    assert setup.http.post("/api/v1/messages", json={"text": "Oi"}).status_code == 401
    assert (
        setup.http.post(
            "/api/v1/compute/claim", json={"capabilities": ["stt"]}
        ).status_code
        == 422
    )
    assert (
        setup.http.post(
            "/api/v1/compute/claim", json={"capabilities": ["pdf"], "command": "shell"}
        ).status_code
        == 422
    )
    lease = setup.claim()
    url = f"/api/v1/compute/jobs/{lease.job_id}/complete"
    assert (
        setup.http.post(
            url, content=b"x" * (setup.queue.max_result_bytes + 1)
        ).status_code
        == 413
    )
    assert (
        setup.finish(
            lease, pages=[{"page": 2, "route": "text", "text": "Atlas"}]
        ).status_code
        == 422
    )
    assert (
        setup.finish(
            lease, pages=[{"page": 1, "route": "text", "text": "x" * 101}]
        ).status_code
        == 422
    )
    assert setup.finish(lease, pages=[], error="timeout").status_code == 204
    assert setup.finish(lease, pages=[], error="timeout").status_code == 204
    assert (
        setup.http.post(
            "/api/v1/compute/claim", json={"capabilities": ["pdf"]}
        ).status_code
        == 204
    )
    setup.now += timedelta(seconds=61)
    assert setup.claim().lease_id != lease.lease_id


def test_disabled_configuration_and_separate_credentials(tmp_path: Path) -> None:
    settings = ServerSettings(_env_file=None, db_path=tmp_path / "unused.db")
    assert build_compute(settings) is None and not settings.db_path.exists()
    http = TestClient(create_app(EchoEngine(), "owner-token"))
    assert http.post("/api/v1/compute/claim").status_code == 404
    for token in (None, "", "owner-token"):
        enabled = settings.model_copy(update={"compute_enabled": True})
        if token is not None:
            enabled = ServerSettings(
                _env_file=None,
                compute_enabled=True,
                api_token="owner-token",
                compute_api_token=token,
            )
        with pytest.raises(ConfigError):
            build_compute(enabled)


def test_slow_queue_does_not_block_the_voice_event_loop(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = threading.Event(), threading.Event()

    def slow_claim(kinds: Any) -> None:
        started.set()
        assert release.wait(3)

    monkeypatch.setattr(setup.queue, "claim", slow_claim)
    with setup.http, ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            setup.http.post, "/api/v1/compute/claim", json={"capabilities": ["pdf"]}
        )
        try:
            assert started.wait(1)
            response = setup.http.post(
                "/api/v1/voice",
                content=pcm_wav(b"\0" * 3200),
                headers={
                    "Authorization": "Bearer owner-token",
                    "Content-Type": "audio/wav",
                    "X-Neoson-Activation": "explicit",
                },
            )
            assert response.status_code == 200 and not future.done()
        finally:
            release.set()
        assert future.result().status_code == 204

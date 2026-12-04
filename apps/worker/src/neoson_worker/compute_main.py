"""Worker do notebook: extrai documentos reservados na Pi, sem abrir porta aqui."""

import argparse
import hashlib
import importlib.util
import ipaddress
import logging
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import get_args
from urllib.parse import urlsplit

import httpx2
from pydantic import ValidationError

from neoson_contracts.api.v1.compute import CompleteRequest, ComputeJob, ExtractionError
from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_core.infrastructure.logs import configure_logging
from neoson_core.memory.document_jobs import parse
from neoson_core.memory.documents import DocumentLimits, DocumentRejected
from neoson_worker.docs_main import limits_for

logger = logging.getLogger("neoson_worker.compute")
ERRORS = set(get_args(ExtractionError))


def gateway_url(value: str | None) -> str:
    url = urlsplit(value or "")
    try:
        loopback = url.hostname == "localhost" or (
            url.hostname is not None and ipaddress.ip_address(url.hostname).is_loopback
        )
    except ValueError:
        loopback = False
    if (
        not url.hostname
        or not (url.scheme == "https" or (url.scheme == "http" and loopback))
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ConfigError(
            "NEOSON_COMPUTE_GATEWAY_URL precisa ser HTTPS, ou HTTP em loopback "
            "(túnel SSH), sem credenciais."
        )
    return (value or "").rstrip("/")


def job_limits(job: ComputeJob, local: DocumentLimits) -> DocumentLimits:
    # O servidor pode apertar os limites do notebook, nunca afrouxá-los.
    server = job.limits
    return replace(
        local,
        max_pages=min(int(server["max_pages"]), local.max_pages),
        max_chars=min(int(server["max_chars"]), local.max_chars),
        max_pixels=min(int(server["max_pixels"]), local.max_pixels),
        extract_timeout_seconds=min(
            float(server["extract_timeout_seconds"]), local.extract_timeout_seconds
        ),
        ocr_timeout_seconds=min(
            float(server["ocr_timeout_seconds"]), local.ocr_timeout_seconds
        ),
    )


def process_once(http: httpx2.Client, local: DocumentLimits) -> bool:
    """Um trabalho do início ao fim; False quando a fila não tem trabalho."""
    reply = http.post("/api/v1/compute/claim", json={"capabilities": ["pdf", "image"]})
    if reply.status_code == 204:
        return False
    reply.raise_for_status()
    job = ComputeJob.model_validate_json(reply.content)
    limits = job_limits(job, local)
    identity = {"lease_id": job.lease_id, "source_sha256": job.source_sha256}
    path = f"/api/v1/compute/jobs/{job.job_id}"
    data = bytearray()
    with http.stream("POST", path + "/input", json=identity) as response:
        if response.status_code == 409:
            return True  # Reserva perdida ou fonte esquecida: nada a enviar.
        response.raise_for_status()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > job.size_bytes:
                break
    if (
        len(data) != job.size_bytes
        or hashlib.sha256(data).hexdigest() != job.source_sha256
    ):
        logger.warning("Bytes recebidos não conferem; reserva abandonada.")
        return True
    try:
        pages = parse(bytes(data), limits, kind=job.kind)
        result = CompleteRequest.model_validate({**identity, "pages": pages})
    except DocumentRejected as rejected:
        code = str(rejected) if str(rejected) in ERRORS else "parser_failure"
        result = CompleteRequest.model_validate({**identity, "error": code})
    except ValidationError:
        result = CompleteRequest.model_validate({**identity, "error": "invalid_output"})
    reply = http.post(
        path + "/complete",
        content=result.model_dump_json(),
        headers={"Content-Type": "application/json"},
    )
    if reply.status_code != 409:  # 409: outra reserva ou o esquecimento venceu.
        reply.raise_for_status()
    return True


def run(
    http: httpx2.Client,
    local: DocumentLimits,
    pause: float,
    *,
    once: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    while True:
        worked: bool | None
        try:
            worked = process_once(http, local)
        except httpx2.HTTPStatusError as error:
            if error.response.status_code == 401:
                logger.error("Gateway recusou o token do nó; worker encerrado.")
                return 1
            logger.warning("Gateway respondeu %d.", error.response.status_code)
            worked = None
        except (httpx2.HTTPError, ValueError, KeyError) as error:
            logger.warning("Falha no trabalho remoto (%s).", type(error).__name__)
            worked = None
        if once:
            return 0 if worked is not None else 1
        if not worked:
            sleep(pause if worked is False else pause * 6)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="neoson-compute", description=__doc__)
    parser.add_argument(
        "--once", action="store_true", help="processa no máximo um documento"
    )
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        url = gateway_url(settings.compute_gateway_url)
        token = settings.compute_api_token
        if token is None or not token.get_secret_value():
            raise ConfigError("NEOSON_COMPUTE_API_TOKEN é obrigatório no worker.")
        local = limits_for(settings)
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    configure_logging(
        settings.log_level,
        "compute",
        fmt=settings.log_format,
        file=settings.log_file,
        max_bytes=settings.log_max_bytes,
        backups=settings.log_backups,
    )
    # Sem o parser completo, cada trabalho falharia de forma terminal na Pi.
    if (
        any(importlib.util.find_spec(name) is None for name in ("pypdf", "PIL"))
        or shutil.which(local.tesseract_command[0]) is None
    ):
        raise SystemExit("Instale o extra documents e o Tesseract antes de buscar.")
    pause = max(settings.worker_poll_seconds, 5.0)  # Cada reserva escreve no SQLite.
    with httpx2.Client(
        base_url=url,
        headers={"Authorization": f"Bearer {token.get_secret_value()}"},
        timeout=30,
    ) as http:
        try:
            return run(http, local, pause, once=args.once)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())

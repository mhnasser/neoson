"""Navegador headless no sandbox da Pi (ADR-026): ler, preencher e enviar formulários.

Cada chamada é um job novo do sandbox com o Chromium. Conferir o formulário
(`browser_fill`) não digita nada na página: devolve a captura, o destino, o que mais vai
junto e a impressão. Enviar é uma escrita sensível: o dono aprova a URL, os valores e a
impressão; se a página mudar antes do envio ou tentar mandar a outro destino, nada sai.
"""

import base64
import binascii
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine import ToolResultStatus
from neoson_core.engine.sandbox import SandboxBusy, SandboxRunner
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.media.assets import MediaAssetStore, MediaRejected
from neoson_core.tools.registry import Tool, ToolOutput
from neoson_core.tools.sandbox import BUSY, summary

URL = r"^https?://\S{1,2000}$"
TIMEOUT = 90
TEXT_SHOWN = 12_000
BROWSER_TOOLS = frozenset({"browser_read", "browser_fill", "browser_submit"})
BLOCKED = (
    "A página tentou mandar o formulário para outro destino, diferente do aprovado; "
    "o desvio foi bloqueado e nada saiu para lá."
)
CHANGED = (
    "A página mudou desde a captura aprovada; nada foi enviado. Preencha de novo "
    "com browser_fill e peça o sim do dono outra vez."
)
HELP = (
    " Usa o Chromium do sandbox isolado da Pi: roda o JavaScript da página, sem "
    "senhas, cookies nem a rede da casa do dono. Para páginas simples, web_fetch é "
    "mais leve."
)


class FormField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selector: str = Field(
        min_length=1,
        max_length=300,
        description="Seletor CSS do campo, como #email ou input[name=q].",
    )
    value: str = Field(
        max_length=2000, description="Valor; em caixa de marcar, sim ou não."
    )


class ReadArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(pattern=URL, description="Página pública (http ou https).")
    screenshot: bool = Field(
        default=False, description="Mandar a captura da página ao dono."
    )


class FillArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(pattern=URL, description="Página do formulário.")
    fields: list[FormField] = Field(min_length=1, max_length=30)
    submit: str = Field(
        min_length=1, max_length=300, description="Seletor CSS do botão de envio."
    )


class SubmitArguments(FillArguments):
    fingerprint: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="Impressão devolvida pelo browser_fill."
    )


def _page(page: dict[str, Any]) -> str:
    text = str(page.get("text", ""))
    cut = text if len(text) <= TEXT_SHOWN else text[:TEXT_SHOWN] + "\n[...]"
    return f"URL: {page.get('url')}\nTítulo: {page.get('title')}\n--- página ---\n{cut}"


def _extras(page: dict[str, Any]) -> str:
    """O que vai junto sem ter sido pedido (marcado, pré-preenchido, oculto)."""
    extras = page.get("extras") or []
    if not isinstance(extras, list) or not extras:
        return ""
    return "Também vai junto: " + ", ".join(str(e) for e in extras) + ". "


class _Browser[ArgsT: BaseModel](Tool[ArgsT]):
    risk = RiskLevel.READ

    def __init__(
        self, runner: SandboxRunner, media: MediaAssetStore | None = None
    ) -> None:
        self.runner, self.media = runner, media

    async def _browse(
        self, context: ToolContext, url: str, spec: dict[str, Any]
    ) -> dict[str, Any] | ToolOutput:
        try:
            result = await self.runner.run(
                context.session_id,
                "browser",
                url,
                content=json.dumps(spec),
                timeout=context.job_seconds(TIMEOUT),
                network=not context.offline,
            )
        except SandboxBusy:
            return ToolOutput(summary=BUSY)
        try:
            page = json.loads(result.stdout)
        except ValueError:
            page = None
        if not isinstance(page, dict):
            return ToolOutput(
                summary="O navegador falhou.\n" + summary(result),
                status=ToolResultStatus.ERROR,
            )
        if page.get("error") not in (None, "changed", "blocked"):
            return ToolOutput(
                summary=f"O navegador não conseguiu: {page['error']}",
                status=ToolResultStatus.ERROR,
            )
        return page

    def _attach(self, page: dict[str, Any], context: ToolContext) -> bool:
        """Guarda a captura como anexo da resposta (o WhatsApp a envia ao dono)."""
        shot = page.get("screenshot")
        if self.media is None or not isinstance(shot, str):
            return False
        try:
            self.media.save(
                base64.b64decode(shot, validate=True),
                mime_type="image/jpeg",
                file_name="captura.jpg",
                kind="image",
                source="browser",
                run_id=str(context.run_id),
            )
        except (binascii.Error, MediaRejected):
            return False
        return True


class BrowserRead(_Browser[ReadArguments]):
    name = "browser_read"
    description = "Abre uma página e devolve o texto dela." + HELP
    arguments = ReadArguments

    async def run(self, arguments: ReadArguments, context: ToolContext) -> ToolOutput:
        page = await self._browse(
            context,
            arguments.url,
            {"action": "read", "screenshot": arguments.screenshot},
        )
        if isinstance(page, ToolOutput):
            return page
        sent = (
            "Captura vai junto com a resposta.\n" if self._attach(page, context) else ""
        )
        return ToolOutput(summary=sent + _page(page), data={"url": page.get("url")})


class BrowserFill(_Browser[FillArguments]):
    name = "browser_fill"
    description = (
        "Confere um formulário SEM digitar nem enviar: devolve a captura da página, o "
        "destino, o que mais vai junto e a impressão, para o dono decidir antes do "
        "browser_submit." + HELP
    )
    arguments = FillArguments

    async def run(self, arguments: FillArguments, context: ToolContext) -> ToolOutput:
        page = await self._browse(
            context,
            arguments.url,
            {
                "action": "fill",
                "fields": [f.model_dump() for f in arguments.fields],
                "submit": arguments.submit,
            },
        )
        if isinstance(page, ToolOutput):
            return page
        sent = (
            "A captura vai junto com a resposta. "
            if self._attach(page, context)
            else ""
        )
        return ToolOutput(
            summary=(
                f"Formulário conferido: nada foi digitado nem enviado. {sent}"
                f"Destino do envio: {page.get('destination')}. "
                + _extras(page)
                + "Para enviar, chame "
                "browser_submit com a mesma URL, os mesmos campos e "
                f"fingerprint={page.get('fingerprint')}; o dono confirma antes.\n"
                + _page(page)
            ),
            data={
                "fingerprint": page.get("fingerprint"),
                "destination": page.get("destination"),
            },
        )


class BrowserSubmit(_Browser[SubmitArguments]):
    name = "browser_submit"
    description = (
        "Envia um formulário já conferido com browser_fill. Pede o sim do dono, preso "
        "à URL, aos campos e à impressão; nunca use para comprar ou entrar em conta."
    )
    risk = RiskLevel.SENSITIVE_WRITE
    arguments = SubmitArguments

    async def run(self, arguments: SubmitArguments, context: ToolContext) -> ToolOutput:
        page = await self._browse(
            context,
            arguments.url,
            {
                "action": "submit",
                "fields": [f.model_dump() for f in arguments.fields],
                "submit": arguments.submit,
                "expect": arguments.fingerprint,
            },
        )
        if isinstance(page, ToolOutput):
            return page
        if page.get("error") == "changed":
            return ToolOutput(summary=CHANGED, status=ToolResultStatus.ERROR)
        if page.get("error") == "blocked":
            return ToolOutput(summary=BLOCKED, status=ToolResultStatus.ERROR)
        return ToolOutput(summary="Formulário enviado.\n" + _page(page))

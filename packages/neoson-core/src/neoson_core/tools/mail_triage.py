"""Triagem de e-mail sem envio: rascunho de resposta, sinalizar e mover (ADR-012).

Toda ferramenta é `sensitive_write`: o dono aprova a ação concreta. O cartão mostra o
assunto e o remetente que o modelo copiou da `email_list`, e o fornecedor confere os
dois contra o id antes de agir, para a aprovação valer para a mensagem certa.
"""

import re
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, field_validator

from neoson_core.engine.integrations import IntegrationError, MailRef, MailTriageWriter
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.personal_read import failed
from neoson_core.tools.personal_write import completed
from neoson_core.tools.registry import Tool, ToolOutput

MAIL_HELP = "Copie da email_list: o id, o assunto e o remetente da mesma mensagem."
# Mover para a lixeira ou o spam é excluir: fica de fora (nomes do Graph e traduzidos).
# Comparados sem acento, sem caixa e sem espaço, em cada parte do caminho.
REFUSED_FOLDERS = frozenset(
    {
        "deleteditems",
        "itensexcluidos",
        "lixeira",
        "junkemail",
        "junk",
        "lixoeletronico",
        "spam",
        "recoverableitems",
        "recoverableitemsdeletions",
        "recoverableitemspurges",
        "itensrecuperaveis",
    }
)
# Id cru do Graph: o dono não saberia que pasta aprovou.
RAW_ID = re.compile(r"^[A-Za-z0-9+/=_-]{32,}$")


def _plain(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    return "".join(
        c for c in decomposed if not unicodedata.combining(c) and not c.isspace()
    )


class MailArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1, max_length=1024, description=MAIL_HELP)
    subject: str = Field(max_length=1024, description="Assunto, igual ao da lista.")
    sender: str = Field(min_length=3, max_length=320, description="Remetente da lista.")

    def mail(self) -> MailRef:
        return MailRef(self.message_id, self.subject, self.sender)


class ReplyArguments(MailArguments):
    body: str = Field(min_length=1, max_length=8000, description="Texto da resposta.")


class FlagArguments(MailArguments):
    flagged: bool = Field(description="true sinaliza; false tira a sinalização.")


class MoveArguments(MailArguments):
    folder: str = Field(
        min_length=1,
        max_length=100,
        description="Pasta de destino pelo nome (ex.: 'archive' ou 'Projetos'); "
        "nunca a lixeira ou o spam.",
    )

    @field_validator("folder")
    @classmethod
    def _not_deletion(cls, value: str) -> str:
        parts = re.split(r"[/\\]", value)
        # O valor inteiro também: um id do Graph pode ter "/" e partes curtas.
        if RAW_ID.fullmatch(value.strip()) or any(
            _plain(part) in REFUSED_FOLDERS or RAW_ID.fullmatch(part.strip())
            for part in parts
        ):
            raise ValueError("Destino recusado: use o nome de uma pasta comum.")
        return value.strip()


class _Triage[ArgsT: MailArguments](Tool[ArgsT]):
    risk = RiskLevel.SENSITIVE_WRITE

    def __init__(self, writer: MailTriageWriter) -> None:
        self.writer = writer


class EmailReplyDraft(_Triage[ReplyArguments]):
    name = "email_reply_draft"
    description = (
        "Cria um rascunho de resposta ao remetente de uma mensagem da caixa de "
        "entrada, sem enviar; exige aprovação."
    )
    arguments = ReplyArguments

    async def run(self, arguments: ReplyArguments, context: ToolContext) -> ToolOutput:
        if context.action_id is None:
            return failed(IntegrationError("approval"))
        try:
            effect = await self.writer.reply_draft(
                arguments.mail(), arguments.body, context.action_id
            )
        except IntegrationError as error:
            return failed(error)
        return completed(effect, "Rascunho de resposta criado. Nada foi enviado.")


class EmailFlag(_Triage[FlagArguments]):
    name = "email_flag"
    description = "Sinaliza uma mensagem para acompanhamento, ou tira; exige aprovação."
    arguments = FlagArguments

    async def run(self, arguments: FlagArguments, context: ToolContext) -> ToolOutput:
        if context.action_id is None:
            return failed(IntegrationError("approval"))
        try:
            effect = await self.writer.flag(
                arguments.mail(), arguments.flagged, context.action_id
            )
        except IntegrationError as error:
            return failed(error)
        done = "sinalizada" if arguments.flagged else "sem sinalização"
        return completed(effect, f"Mensagem {done}.")


class EmailMove(_Triage[MoveArguments]):
    name = "email_move"
    description = (
        "Move uma mensagem para outra pasta (não exclui nem envia); exige aprovação."
    )
    arguments = MoveArguments

    async def run(self, arguments: MoveArguments, context: ToolContext) -> ToolOutput:
        if context.action_id is None:
            return failed(IntegrationError("approval"))
        try:
            effect = await self.writer.move(
                arguments.mail(), arguments.folder, context.action_id
            )
        except IntegrationError as error:
            return failed(error)
        return completed(effect, f"Mensagem movida para {arguments.folder}.")

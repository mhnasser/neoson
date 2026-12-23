"""Registro de decisões e feedback das iniciativas (o painel mostra as duas coisas).

O registro só guarda texto para o dono ler; não entra em prompt nem libera ação.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from neoson_core.engine.autonomy import Alternative, Decision, Feedback, InitiativeLog
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.registry import Tool, ToolOutput

DECISION_RECORD = "decision_record"
INITIATIVE_FEEDBACK = "initiative_feedback"
# Só o aviso recente da conversa: um "não gostei" de hoje não vai para um antigo.
NOTICE_WINDOW = timedelta(hours=24)
RATING = "'low', 'medium' ou 'high'."


class AlternativeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option: str = Field(min_length=2, max_length=200, description="O caminho.")
    risk: Literal["low", "medium", "high"] = Field(description="Risco: " + RATING)
    cost: Literal["low", "medium", "high"] = Field(description="Custo: " + RATING)
    benefit: Literal["low", "medium", "high"] = Field(
        description="Benefício: " + RATING
    )
    reversible: bool = Field(description="Dá para desfazer depois.")


class DecisionArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=2, max_length=200, description="O que foi decidido.")
    alternatives: list[AlternativeArguments] = Field(min_length=2, max_length=5)
    chosen: int = Field(
        ge=1, le=5, strict=True, description="Número (a partir de 1) da escolhida."
    )
    urgency: Literal["low", "normal", "high"]
    confidence: float = Field(ge=0, le=1, description="Sua confiança, de 0 a 1.")
    reason: str | None = Field(default=None, max_length=300, description="Por quê.")

    @model_validator(mode="after")
    def _chosen_exists(self) -> "DecisionArguments":
        if self.chosen > len(self.alternatives):
            raise ValueError("chosen aponta para uma alternativa inexistente.")
        return self


class FeedbackArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    useful: bool = Field(description="O dono achou útil.")
    note: str | None = Field(
        default=None, max_length=300, description="O que o dono disse, resumido."
    )
    decision_id: int | None = Field(
        default=None,
        ge=1,
        strict=True,
        description="Decisão avaliada; sem ela, vale o último aviso desta conversa.",
    )


def _clean(text: str | None) -> str | None:
    if text is None:
        return None
    return " ".join(text.split()) or None


class DecisionRecord(Tool[DecisionArguments]):
    name = DECISION_RECORD
    description = (
        "Registra uma decisão que você tomou por iniciativa própria ou ao escolher "
        "entre caminhos com risco: as alternativas, com risco, custo, benefício e se "
        "dá para desfazer; a urgência e a sua confiança. O dono revê no painel. Use "
        "antes de agir sem pedido explícito, inclusive em tarefas de fundo; não use "
        "em pedidos simples e diretos."
    )
    risk = RiskLevel.READ
    arguments = DecisionArguments

    def __init__(self, log: InitiativeLog) -> None:
        self._log = log

    async def run(
        self, arguments: DecisionArguments, context: ToolContext
    ) -> ToolOutput:
        decision = Decision(
            title=_clean(arguments.title) or arguments.title,
            alternatives=tuple(
                Alternative(
                    _clean(a.option) or a.option,
                    a.risk,
                    a.cost,
                    a.benefit,
                    a.reversible,
                )
                for a in arguments.alternatives
            ),
            chosen=arguments.chosen - 1,
            urgency=arguments.urgency,
            confidence=arguments.confidence,
            reason=_clean(arguments.reason),
        )
        decision_id = await self._log.record(
            decision, context.run_id, context.session_id
        )
        return ToolOutput(
            summary=f"Decisão #{decision_id} registrada.",
            data={"decision_id": decision_id},
        )


class InitiativeFeedback(Tool[FeedbackArguments]):
    name = INITIATIVE_FEEDBACK
    description = (
        "Guarda o que o dono achou de uma iniciativa sua: o último aviso que você "
        "mandou nesta conversa (lembrete, resultado de tarefa, resumo da manhã) ou uma "
        "decisão registrada. Use quando o dono disser se foi útil ou não."
    )
    risk = RiskLevel.READ
    arguments = FeedbackArguments

    def __init__(self, log: InitiativeLog, clock: Callable[[], datetime]) -> None:
        self._log, self._clock = log, clock

    async def run(
        self, arguments: FeedbackArguments, context: ToolContext
    ) -> ToolOutput:
        feedback: Feedback = "useful" if arguments.useful else "not_useful"
        note = _clean(arguments.note)
        if arguments.decision_id is not None:
            if not await self._log.rate_decision(arguments.decision_id, feedback, note):
                return ToolOutput(
                    summary=f"Decisão #{arguments.decision_id} não existe."
                )
            return ToolOutput(
                summary=f"Feedback da decisão #{arguments.decision_id} guardado."
            )
        since = self._clock() - NOTICE_WINDOW
        if not await self._log.rate_last_notice(
            context.session_id, since, feedback, note
        ):
            return ToolOutput(summary="Não achei aviso recente nesta conversa.")
        return ToolOutput(summary="Feedback do último aviso guardado.")

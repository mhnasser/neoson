"""Controle da conversa de voz e da tela do robô, sem desligar a wake word."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from neoson_core.engine.tools import (
    END_CONVERSATION,
    SCREEN_VIEW,
    RiskLevel,
    ToolContext,
)
from neoson_core.tools.registry import Tool, ToolOutput


class EndConversationArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EndConversation(Tool[EndConversationArguments]):
    name = END_CONVERSATION
    description = (
        "Encerra a escuta da conversa de voz após a resposta de despedida. Use quando "
        "o usuário se despedir ou pedir para encerrar/parar de ouvir, por exemplo "
        "'tchau', 'até mais', 'por hoje é só' ou 'pode parar de escutar'. Não use para "
        "saudações iniciais, agradecimento isolado, frases citadas ou menções a "
        "despedidas. O usuário poderá chamar novamente com Ei NeoSon."
    )
    # Controle local reversível, sem efeitos em contas ou dados externos.
    risk = RiskLevel.READ
    arguments = EndConversationArguments

    async def run(
        self, arguments: EndConversationArguments, context: ToolContext
    ) -> ToolOutput:
        return ToolOutput(
            summary="Conversa encerrada. Despeça-se brevemente, sem fazer perguntas."
        )


class ScreenViewArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view: Literal["camera", "face"]


class ScreenView(Tool[ScreenViewArguments]):
    name = SCREEN_VIEW
    description = (
        "Troca o que a tela do robô mostra depois desta resposta: 'camera' mostra "
        "a imagem ao vivo da câmera, 'face' volta aos olhos animados. Use 'camera' "
        "quando o usuário pedir para mostrar o que você está vendo ou para ver a "
        "câmera, e 'face' quando pedir para voltar ao normal, ao rosto ou para fechar "
        "a câmera. "
        "Para saber o que aparece na imagem, use camera_look."
    )
    # Só a tela local muda; nada é gravado nem enviado.
    risk = RiskLevel.READ
    arguments = ScreenViewArguments

    async def run(
        self, arguments: ScreenViewArguments, context: ToolContext
    ) -> ToolOutput:
        shown = "a câmera" if arguments.view == "camera" else "o rosto"
        return ToolOutput(summary=f"A tela vai mostrar {shown} depois da sua resposta.")

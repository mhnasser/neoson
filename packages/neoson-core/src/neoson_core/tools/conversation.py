"""Controle da janela de voz, sem desligar o detector local da wake word."""

from pydantic import BaseModel, ConfigDict

from neoson_core.engine.tools import END_CONVERSATION, RiskLevel, ToolContext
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

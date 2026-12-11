"""WAV binário na entrada; resposta JSON preserva resultado quando TTS falha."""

from typing import Literal

from pydantic import BaseModel

from neoson_contracts.api.v1.messages import MessageResponse


class VoiceResponse(MessageResponse):
    end_conversation: bool = False
    # O que a tela do robô mostra depois da resposta; cliente antigo ignora.
    screen: Literal["camera", "face"] | None = None
    audio_base64: str | None = None
    audio_format: Literal["wav"] = "wav"
    sample_rate_hz: Literal[16000] = 16000
    audio_seconds: float | None = None
    # `streamed`: o áudio já foi em eventos `speech`, frase a frase.
    audio_status: Literal[
        "ready", "streamed", "synthesis_timeout", "synthesis_failed", "text_too_long"
    ] = "ready"
    simulated: bool = False


class TranscriptionResponse(BaseModel):
    text: str

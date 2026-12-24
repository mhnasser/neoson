"""O portão entre a voz e o sandbox, um só por processo do gateway (ADR-026).

A rota de voz abre um turno e o executor do sandbox espera ou congela os jobs; os dois
precisam do mesmo objeto.
"""

from neoson_core.engine.sandbox import VoiceGate

GATE = VoiceGate()

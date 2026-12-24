"""Identidade versionada do NeoSon, carregada pela composição do gateway."""

from importlib.resources import files

from neoson_core.engine.loop import SYSTEM_PROMPT


def persona_text() -> str:
    return files("neoson_gateway").joinpath("persona.md").read_text(encoding="utf-8")


def system_prompt(persona: str | None = None) -> str:
    """`persona` troca o arquivo versionado por uma candidata (preservação)."""
    text = persona_text() if persona is None else persona
    return f"{SYSTEM_PROMPT}\n\n{text.strip()}"

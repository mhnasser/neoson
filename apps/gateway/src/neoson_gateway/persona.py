"""Identidade versionada do NeoSon, carregada pela composição do gateway."""

from importlib.resources import files

from neoson_core.engine.loop import SYSTEM_PROMPT


def system_prompt() -> str:
    persona = files("neoson_gateway").joinpath("persona.md").read_text(encoding="utf-8")
    return f"{SYSTEM_PROMPT}\n\n{persona.strip()}"

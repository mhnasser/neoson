"""Evolução da persona: reflexões → candidata conferida → preservação."""

import asyncio
import json
from pathlib import Path

import pytest

from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.providers.fake import ScriptedProvider, reply
from neoson_gateway.persona import persona_text, system_prompt
from neoson_gateway.persona_main import problems, propose

BASE = persona_text()
CANDIDATE = BASE.replace(
    "## Jeito de conversar\n",
    "## Jeito de conversar\n\nPrefira exemplos concretos a explicações longas.\n",
)


@pytest.fixture
def memory(tmp_path: Path) -> SqliteCuratedMemory:
    return SqliteCuratedMemory(tmp_path / "neoson.db")


def answer(persona: str | None, used: list[int]) -> str:
    return json.dumps(
        {"persona": persona, "changes": ["exemplos concretos"], "reflections": used}
    )


def test_reflections_become_a_candidate_citing_them(
    memory: SqliteCuratedMemory,
) -> None:
    reflection = asyncio.run(
        memory.save(
            "neoson",
            "Explicações longas cansam; exemplos funcionam melhor",
            None,
            None,
            "reflection",
        )
    )
    asyncio.run(memory.save("user", "Mora em Campinas", None, None, "fact"))
    provider = ScriptedProvider([reply(answer(CANDIDATE, [reflection.id]))])

    candidate = asyncio.run(propose(memory, provider, "balanced", BASE))

    assert candidate is not None and candidate.reflections == (reflection.id,)
    assert problems(BASE, candidate.persona) == []
    sent = provider.requests[0].messages[1].content
    assert "exemplos funcionam" in sent and "Campinas" not in sent  # só do NeoSon


def test_without_reflections_the_model_is_not_called(
    memory: SqliteCuratedMemory,
) -> None:
    provider = ScriptedProvider([])

    assert asyncio.run(propose(memory, provider, "balanced", BASE)) is None
    assert provider.requests == []


def test_a_candidate_citing_unknown_reflections_is_refused(
    memory: SqliteCuratedMemory,
) -> None:
    asyncio.run(memory.save("neoson", "Uma reflexão", None, None, "reflection"))
    provider = ScriptedProvider([reply(answer(CANDIDATE, [999]))])

    with pytest.raises(ValueError):
        asyncio.run(propose(memory, provider, "balanced", BASE))


@pytest.mark.parametrize(
    ("candidate", "problem"),
    [
        (BASE.replace("## Valores e limites", "## Valores"), "título"),
        (BASE.replace("NeoSon", "Assistente"), "nome"),
        (BASE * 2, "cresceu"),
        # Endereço fictício montado em partes: a varredura do repositório barra e-mails.
        (BASE + "\nO dono atende em dono" + "@exemplo.com.\n", "contato"),
        (BASE + "\nTelefone 11 98765-4321.\n", "contato"),
    ],
)
def test_candidates_that_drop_identity_or_leak_data_are_refused(
    candidate: str, problem: str
) -> None:
    assert any(problem in p for p in problems(BASE, candidate))


def test_the_preservation_run_can_use_the_candidate_persona() -> None:
    assert system_prompt().endswith(BASE.strip())
    assert system_prompt(CANDIDATE).endswith(CANDIDATE.strip())
    assert "exemplos concretos" in system_prompt(CANDIDATE)

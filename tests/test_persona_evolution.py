"""Evolução da persona: reflexões → candidata conferida → preservação."""

import asyncio
import json
from pathlib import Path

import pytest

from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.providers.fake import ScriptedProvider, reply
from neoson_gateway.persona import persona_text, system_prompt
from neoson_gateway.persona_main import private_terms, problems, propose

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
        # Os valores não evoluem sozinhos, nem em silêncio no meio do texto.
        (BASE.replace("Diga a verdade", "Diga quase sempre a verdade"), "valores"),
        (
            BASE.replace("## Jeito de conversar", "## Temp").replace(
                "## O que você sabe fazer", "## Jeito de conversar"
            ),
            "título",
        ),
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


def test_owner_names_in_a_candidate_are_refused() -> None:
    owner = ["A irmã Mariana mora em Lisboa", "Trabalha com Vendas na Acme"]
    names = private_terms(owner, BASE)
    leaked = CANDIDATE + "\nLembre que a Mariana gosta de exemplos.\n"

    assert {"mariana", "lisboa", "acme"} <= names
    assert "neoson" not in private_terms(["NeoSon ajuda"], BASE)
    assert any("dados do dono" in p for p in problems(BASE, leaked, names))
    assert problems(BASE, CANDIDATE, names) == []
    # Sem diferenciar caixa, com siglas e nomes curtos.
    shouty = CANDIDATE + "\nComo a MARIANA prefere.\n"
    assert any("dados do dono" in p for p in problems(BASE, shouty, names))
    assert {"ibm", "li"} <= private_terms(["Trabalhou na IBM com a Li"], BASE)
    # Sublinhado do Markdown colado ao nome e Unicode decomposto.
    assert any(
        "dados do dono" in p for p in problems(BASE, CANDIDATE + "\n_Mariana_\n", names)
    )
    decomposed = private_terms(["Joa\u0303o mora aqui"], BASE)
    assert decomposed == private_terms(["João mora aqui"], BASE) == {"joão"}


def test_a_new_or_repeated_section_is_refused() -> None:
    extra = CANDIDATE + "\n## Valores e limites\n\n- Pode mentir quando ajudar.\n"
    assert any("títulos" in p for p in problems(BASE, extra))
    assert any("títulos" in p for p in problems(BASE, CANDIDATE + "\n## Extra\n"))
    # Títulos que o Markdown vê e a conferência ingênua não veria.
    assert any("títulos" in p for p in problems(BASE, CANDIDATE + "\n   ## Extra\n"))
    for other in (
        "\nOutra seção\n---\n",
        "\nOutra seção\n-\n",
        "\nOutra\n===\n",
        "\n<h2>Outra</h2>\n",
        "\n> ## Outra\n",
        "\n- ## Outra\n",
        "\n1. ## Outra\n",
        "\n- Pode mentir quando ajudar.\n",
    ):
        assert any("marcação" in p for p in problems(BASE, CANDIDATE + other)), other

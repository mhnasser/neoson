"""Wiki no vault: páginas por entidade do grafo, com fonte, data e desatualização."""

import asyncio
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from neoson_core.engine.graph import (
    Entity,
    EntityKind,
    Fact,
    FactStatus,
    Provenance,
    Relation,
)
from neoson_core.infrastructure.db import connect
from neoson_core.memory.graph import SqliteGraphStore
from neoson_core.memory.wiki import export_wiki

NOW = datetime(2026, 12, 23, 9, tzinfo=UTC)


def works_on(person: str, seen: datetime) -> Fact:
    return Fact(
        Entity(EntityKind.PERSON, person),
        Relation.WORKS_ON,
        Entity(EntityKind.PROJECT, "Atlas"),
        Provenance("memory:7", seen, 0.8),
        FactStatus.PENDING,
    )


def activate(store: SqliteGraphStore, *facts: Fact) -> None:
    asyncio.run(store.upsert(list(facts)))
    for fact in facts:
        assert asyncio.run(store.set_status(fact.id, FactStatus.ACTIVE))


def export(db: Path, vault: Path) -> list[Path]:
    with closing(connect(db)) as c:
        return export_wiki(c, vault, UTC, NOW)


def test_pages_per_entity_with_source_links_and_staleness(tmp_path: Path) -> None:
    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    store = SqliteGraphStore(db)
    lia, bruno = (
        works_on("Lia", NOW - timedelta(days=3)),
        works_on("Bruno", NOW - timedelta(days=400)),
    )
    activate(store, lia, bruno)
    asyncio.run(store.upsert([works_on("Pendente", NOW)]))  # pendente não entra

    export(db, vault)

    wiki = vault / "Wiki"
    assert sorted(p.relative_to(wiki).as_posix() for p in wiki.rglob("*.md")) == [
        "Indice.md",
        "Pessoas/Bruno.md",
        "Pessoas/Lia.md",
        "Projetos/Atlas.md",
    ]
    atlas = (wiki / "Projetos/Atlas.md").read_text(encoding="utf-8")
    assert "[[Wiki/Pessoas/Lia|Lia]] trabalha em esta página" in atlas
    assert "fonte: memory:7 · visto em 20/12/2026" in atlas
    stale = (wiki / "Pessoas/Bruno.md").read_text(encoding="utf-8")
    assert "trabalha em [[Wiki/Projetos/Atlas|Atlas]]" in stale
    assert "⚠️ pode estar desatualizado" in stale
    assert "desatualizado" not in (wiki / "Pessoas/Lia.md").read_text(encoding="utf-8")
    assert "[[Wiki/Pessoas/Lia|Lia]]" in (wiki / "Indice.md").read_text(
        encoding="utf-8"
    )

    # Fato retirado: a página da Lia sai; a do Atlas fica só com o Bruno.
    asyncio.run(store.set_status(lia.id, FactStatus.RETRACTED, "errado"))
    changed = export(db, vault)
    assert wiki / "Pessoas/Lia.md" in changed and not (wiki / "Pessoas/Lia.md").exists()
    assert "Lia" not in (wiki / "Projetos/Atlas.md").read_text(encoding="utf-8")


def test_unsafe_names_stay_inside_the_wiki_folder(tmp_path: Path) -> None:
    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    activate(SqliteGraphStore(db), works_on("../a/b:c", NOW))

    export(db, vault)

    assert (vault / "Wiki/Pessoas/a b c.md").exists()
    assert sorted(p.name for p in vault.iterdir()) == ["Wiki"]


def test_no_active_facts_means_no_wiki_and_events_carry_no_names(
    tmp_path: Path,
) -> None:
    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    store = SqliteGraphStore(db)
    fact = works_on("Lia", NOW)
    asyncio.run(store.upsert([fact]))

    assert export(db, vault) == [] and not (vault / "Wiki").exists()
    asyncio.run(store.set_status(fact.id, FactStatus.ACTIVE))
    with closing(connect(db)) as c:
        payloads = [
            json.loads(row[0])
            for row in c.execute(
                "SELECT payload FROM outbox_events WHERE type = 'neoson.memory.updated'"
            )
        ]
    assert payloads == [{"action": "graph"}]


def test_names_are_text_not_markdown_and_odd_names_do_not_block_cleanup(
    tmp_path: Path,
) -> None:
    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    store = SqliteGraphStore(db)
    trick = works_on("Eve](javascript:x) <img src=x> ![a](b)", NOW)
    odd = works_on("Zé\x07" + "ç" * 120, NOW)
    activate(store, trick, odd)

    export(db, vault)

    atlas = (vault / "Wiki/Projetos/Atlas.md").read_text(encoding="utf-8")
    assert "<img" not in atlas and "](javascript" not in atlas
    assert "&lt;img src=x&gt;" in atlas and "\\]\\(javascript:x\\)" in atlas
    people = sorted(p.name for p in (vault / "Wiki/Pessoas").iterdir())
    assert all(len(name.encode()) <= 153 and "\x07" not in name for name in people)
    # Retirar os dois remove as páginas, mesmo com nomes estranhos.
    for fact in (trick, odd):
        asyncio.run(store.set_status(fact.id, FactStatus.RETRACTED))
    export(db, vault)
    assert not (vault / "Wiki").exists() or not list((vault / "Wiki").rglob("*.md"))


def test_a_page_that_fails_to_rewrite_is_removed_and_the_event_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from neoson_core.memory import wiki

    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    activate(SqliteGraphStore(db), works_on("Lia", NOW))
    export(db, vault)
    page = vault / "Wiki/Pessoas/Lia.md"
    assert page.exists()

    def broken(path: Path, text: str) -> bool:
        raise OSError("disco cheio")

    monkeypatch.setattr(wiki, "write_atomic", broken)
    with pytest.raises(OSError):
        export(db, vault)
    assert not page.exists()


def test_failures_never_stop_other_pages_or_leak_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from neoson_core.memory import wiki

    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    activate(SqliteGraphStore(db), works_on("Lia", NOW), works_on("Bruno", NOW))
    from neoson_core.telemetry.vault import write_atomic as real

    def lia_breaks(path: Path, text: str) -> bool:
        if path.name == "Lia.md":
            raise OSError(f"disco cheio em {path}")
        return real(path, text)

    monkeypatch.setattr(wiki, "write_atomic", lia_breaks)
    monkeypatch.setattr(wiki, "_remove", lambda path, changed: False)
    with pytest.raises(OSError) as error:
        export(db, vault)

    assert "Lia" not in str(error.value) and error.value.__context__ is None
    assert (vault / "Wiki/Pessoas/Bruno.md").exists()  # as outras seguem

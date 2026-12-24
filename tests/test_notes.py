"""Anotações: categorias, assuntos, busca, edição e as notas ligadas no vault."""

import asyncio
import json
from contextlib import closing
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from neoson_core.engine.delegation import CHILD_TOOLS
from neoson_core.engine.loop import CONFIRMED_WRITES, INTERNAL_WRITE_TOOLS
from neoson_core.engine.messages import ToolCall
from neoson_core.engine.notes import Note
from neoson_core.engine.tools import ToolContext
from neoson_core.infrastructure.actions import SqliteActionStore
from neoson_core.infrastructure.db import connect
from neoson_core.memory.notes import SqliteNoteStore, export_notes
from neoson_core.memory.vault_export import MemoryVaultExporter
from neoson_core.tools.notes import (
    NoteCategoryArguments,
    NoteCategoryCreate,
    NoteDelete,
    NoteIdArguments,
    NoteSave,
    NoteSaveArguments,
    NoteSearch,
    NoteSearchArguments,
)

CTX = ToolContext(run_id=uuid4(), session_id=uuid4())
BRT = timezone(timedelta(hours=-3))


def save(store: SqliteNoteStore, category: str, title: str, *topics: str) -> Note:
    return asyncio.run(
        store.save(category, title, f"Texto de {title}.", list(topics), None)
    )


def export(db: Path, vault: Path) -> list[Path]:
    with closing(connect(db)) as c:
        return export_notes(c, vault, UTC)


def page(vault: Path, note: Note, title: str | None = None) -> Path:
    name = f"{note.created_at:%Y-%m-%d} {title or note.title}.md"
    return vault / "Notas" / note.category / name


def test_ideas_and_reflections_exist_and_new_categories_are_checked(
    tmp_path: Path,
) -> None:
    store = SqliteNoteStore(tmp_path / "neoson.db", UTC)
    assert asyncio.run(store.categories()) == [
        ("Ideias", 0),
        ("Reflexões", 0),
        ("Acontecimentos", 0),
    ]

    tool = NoteCategoryCreate(store)
    out = asyncio.run(tool.run(NoteCategoryArguments(name="  Livros "), CTX))
    assert out.summary == "Categoria Livros criada."
    for bad in ("livros", "a/b", "Ideias #1", "CON"):
        out = asyncio.run(tool.run(NoteCategoryArguments(name=bad), CTX))
        assert "criada" not in out.summary
    assert [name for name, _ in asyncio.run(store.categories())] == [
        "Ideias",
        "Reflexões",
        "Acontecimentos",
        "Livros",
    ]


def test_unknown_category_lists_the_existing_ones(tmp_path: Path) -> None:
    store = SqliteNoteStore(tmp_path / "neoson.db", UTC)
    tool = NoteSave(store)
    arguments = NoteSaveArguments(
        category="Sonhos", title="Voar", text="Sonhei que voava.", topics=["sonho"]
    )
    out = asyncio.run(tool.run(arguments, CTX))
    assert "não existe" in out.summary and "Ideias, Reflexões" in out.summary

    # Sem caixa e sem acento, como o dono falar.
    out = asyncio.run(
        tool.run(arguments.model_copy(update={"category": "reflexoes"}), CTX)
    )
    assert out.summary.startswith("Nota guardada: #1 [Reflexões]")


def test_entries_belong_to_today_or_a_past_day(tmp_path: Path) -> None:
    store = SqliteNoteStore(tmp_path / "neoson.db", BRT)
    today = datetime.now(BRT).date()
    assert save(store, "Acontecimentos", "Ceia", "família").day == today
    yesterday = today - timedelta(days=1)
    past = asyncio.run(
        store.save("Reflexões", "Ontem", "Pensei.", ["vida"], None, day=yesterday)
    )
    assert past.day == yesterday
    with pytest.raises(ValueError, match="ainda não chegou"):
        asyncio.run(
            store.save("Ideias", "Amanhã", "x", ["x"], None, day=today + timedelta(1))
        )

    old = today - timedelta(days=4)
    arguments = NoteSaveArguments.model_validate(
        {
            "category": "Ideias",
            "title": "App",
            "text": "x",
            "topics": ["app"],
            "day": old.isoformat(),
        }
    )
    out = asyncio.run(NoteSave(store).run(arguments, CTX))
    assert f"{old:%d/%m/%Y} App" in out.summary


def test_old_notes_get_the_day_they_were_written(tmp_path: Path) -> None:
    db = tmp_path / "neoson.db"
    note = save(SqliteNoteStore(db, BRT), "Reflexões", "Antiga", "vida")
    with closing(connect(db)) as c, c:  # como estava antes da migração
        c.execute(
            "UPDATE notes SET day = NULL, created_at = ? WHERE id = ?",
            ("2026-12-24T01:30:00+00:00", note.id),
        )
    # 01:30 em UTC ainda é 23/12 no fuso do dono.
    reopened = asyncio.run(SqliteNoteStore(db, BRT).get(note.id))
    assert reopened is not None and reopened.day == date(2026, 12, 23)


def test_search_by_day_brings_the_whole_day(tmp_path: Path) -> None:
    store = SqliteNoteStore(tmp_path / "neoson.db", UTC)
    today = datetime.now(UTC).date()
    long = " ".join(["palavra"] * 60)
    asyncio.run(store.save("Acontecimentos", "Ceia", long, ["família"], None))
    for n in range(6):  # mais que o limite padrão da busca
        save(store, "Reflexões", f"Paciência {n}", "família")
    asyncio.run(
        store.save("Ideias", "Antiga", "Texto.", ["x"], None, day=today - timedelta(1))
    )

    out = asyncio.run(
        NoteSearch(store).run(NoteSearchArguments(day=today), CTX)
    ).summary
    assert out.index("Ceia") < out.index("Paciência 0") < out.index("Paciência 5")
    assert "Antiga" not in out
    assert long in out  # o dia inteiro, sem cortar o texto
    assert not out.startswith("Categorias")


def test_topics_are_required_and_bounded(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        NoteSaveArguments(category="Ideias", title="Ideia", text="x", topics=[])
    with pytest.raises(ValidationError):
        NoteSaveArguments(
            category="Ideias", title="Ideia", text="x", topics=list("abcdef")
        )
    store = SqliteNoteStore(tmp_path / "neoson.db", UTC)
    with pytest.raises(ValueError, match="assuntos"):
        save(store, "Ideias", "Ideia", "  ", "")
    with pytest.raises(ValueError, match="vazia"):
        asyncio.run(store.save("Ideias", "Ideia", " \n ", ["x"], None))


def test_notes_with_a_shared_topic_link_across_categories(tmp_path: Path) -> None:
    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    store = SqliteNoteStore(db, UTC)
    asyncio.run(store.create_category("Livros"))
    japan = save(store, "Ideias", "Viagem ao Japão", "viagem", "Japão")
    travel = save(store, "Reflexões", "Quero viajar mais", "Viagem")
    habits = save(store, "Ideias", "App de hábitos", "rotina")
    tea = save(store, "Reflexões", "Cerimônia do chá", "japao")

    export(db, vault)

    text = page(vault, japan).read_text(encoding="utf-8")
    assert 'tipo: "neoson-nota"' in text and 'assuntos: ["viagem", "Japão"]' in text
    related = text.split("## Relacionadas\n\n")[1].splitlines()
    assert related == [  # mais nova primeiro no empate
        f"- [[Notas/Reflexões/{tea.created_at:%Y-%m-%d} Cerimônia do chá|"
        "Cerimônia do chá]] (Reflexões) · Japão",
        f"- [[Notas/Reflexões/{travel.created_at:%Y-%m-%d} Quero viajar mais|"
        "Quero viajar mais]] (Reflexões) · viagem",
    ]
    assert "Viagem ao Japão" in page(vault, travel).read_text(encoding="utf-8")
    assert "## Relacionadas" not in page(vault, habits).read_text(encoding="utf-8")
    assert (vault / "Notas" / "Livros").is_dir()  # pasta antes da primeira nota
    assert not list(vault.rglob("Indice.md"))  # nada liga todas as notas
    assert export(db, vault) == []  # sem mudança, nada regravado


def test_deleted_and_renamed_notes_leave_the_vault(tmp_path: Path) -> None:
    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    store = SqliteNoteStore(db, UTC)
    japan = save(store, "Ideias", "Viagem ao Japão", "viagem")
    travel = save(store, "Reflexões", "Quero viajar mais", "viagem")
    export(db, vault)

    assert asyncio.run(store.delete(travel.id))
    assert not asyncio.run(store.delete(travel.id))
    renamed = asyncio.run(store.update(japan.id, title="Japão em abril"))
    assert renamed is not None
    export(db, vault)

    assert not page(vault, travel).exists() and not page(vault, japan).exists()
    text = page(vault, renamed).read_text(encoding="utf-8")
    assert "## Relacionadas" not in text  # a apagada saiu das ligações


def test_text_never_becomes_a_link_image_or_html(tmp_path: Path) -> None:
    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    store = SqliteNoteStore(db, UTC)
    note = asyncio.run(
        store.save(
            "Ideias",
            "Plano A/B: teste?",
            "Ver [[Segredo]] <iframe src=x> ![](http://x/y.png)\n\nSegundo parágrafo.",
            ["teste"],
            None,
        )
    )
    export(db, vault)

    files = list((vault / "Notas" / "Ideias").glob("*.md"))
    assert [f.name for f in files] == [f"{note.created_at:%Y-%m-%d} Plano A B teste.md"]
    text = files[0].read_text(encoding="utf-8")
    assert "[[Segredo]]" not in text and "<iframe" not in text and "![](" not in text
    assert "\n\nSegundo parágrafo.\n" in text


def test_search_read_update_and_delete(tmp_path: Path) -> None:
    store = SqliteNoteStore(tmp_path / "neoson.db", UTC)
    japan = save(store, "Ideias", "Viagem ao Japão", "viagem")
    save(store, "Reflexões", "Quero viajar mais", "viagem")
    save(store, "Ideias", "App de hábitos", "rotina")
    search = NoteSearch(store)

    def find(**arguments: object) -> str:
        parsed = NoteSearchArguments.model_validate(arguments)
        return asyncio.run(search.run(parsed, CTX)).summary

    assert "Viagem ao Japão" in find(query="japao")  # sem acento
    assert "App de hábitos" not in find(query="japão")
    assert find(category="reflexoes").count("\n") == 0
    assert "#1" in find(topic="Viagem") and "#3" not in find(topic="Viagem")
    assert find().startswith(
        "Categorias: Ideias (2), Reflexões (1), Acontecimentos (0)."
    )
    assert find(query="ab") == "Nenhuma nota encontrada."
    full = find(note_id=japan.id)
    assert "Texto de Viagem ao Japão." in full and "Ligada a: #2" in full

    added = asyncio.run(store.update(japan.id, append="Em abril, com a Lia."))
    assert added is not None
    assert added.text == "Texto de Viagem ao Japão.\n\nEm abril, com a Lia."
    moved = asyncio.run(
        store.update(japan.id, text="Só Kyoto.", topics=["kyoto"], category="Reflexões")
    )
    assert moved is not None and moved.category == "Reflexões"
    assert moved.text == "Só Kyoto." and moved.topics == ("kyoto",)
    assert "#1" not in find(query="abril")  # o índice acompanha a mudança
    with pytest.raises(ValueError, match="não existe"):
        asyncio.run(store.update(japan.id, category="Sonhos"))
    assert asyncio.run(store.update(99, title="Nada")) is None

    delete = NoteDelete(store)
    out = asyncio.run(delete.run(NoteIdArguments(note_id=japan.id), CTX))
    assert out.summary == f"Nota #{japan.id} apagada."
    assert "#1" not in find(query="kyoto")
    out = asyncio.run(delete.run(NoteIdArguments(note_id=japan.id), CTX))
    assert out.summary.startswith("Não há nota")


def test_writes_signal_the_vault_without_text(tmp_path: Path) -> None:
    db, vault = tmp_path / "neoson.db", tmp_path / "vault"
    store = SqliteNoteStore(db, UTC)
    note = save(store, "Ideias", "Viagem ao Japão", "viagem")
    asyncio.run(store.delete(note.id))
    with closing(connect(db)) as c:
        events = c.execute(
            "SELECT type, payload FROM outbox_events ORDER BY rowid"
        ).fetchall()
        changed = MemoryVaultExporter(vault, UTC).export(c)
    assert [(t, json.loads(p)) for t, p in events] == [
        ("neoson.memory.updated", {"action": "note"})
    ] * 2
    assert (vault / "Notas" / "Ideias").is_dir() and changed


def test_note_writes_are_guarded_like_memory() -> None:
    writes = {"note_save", "note_update", "note_delete", "note_category_create"}
    assert writes <= CONFIRMED_WRITES & INTERNAL_WRITE_TOOLS
    assert "note_search" in CHILD_TOOLS and not writes & CHILD_TOOLS


def test_approval_preview_names_the_note_to_change_or_delete(tmp_path: Path) -> None:
    db = tmp_path / "neoson.db"
    note = save(SqliteNoteStore(db, UTC), "Ideias", "Viagem ao Japão", "viagem")
    actions = SqliteActionStore(db)
    for tool in ("note_update", "note_delete"):
        call = ToolCall("c1", tool, {"note_id": note.id})
        assert actions.target(call) == "Viagem ao Japão"
    asyncio.run(SqliteNoteStore(db, UTC).delete(note.id))
    assert actions.target(ToolCall("c1", "note_delete", {"note_id": note.id})) is None

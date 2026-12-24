"""Anotações em SQLite (implementa `NoteStore`) e as notas no vault (`Notas/`).

Cada nota vira `Notas/<Categoria>/<AAAA-MM-DD> <Título>.md`, com a lista das notas que
têm assunto em comum, de qualquer categoria: no grafo do Obsidian, só notas ligadas
entre si. A pasta é gerada a partir do banco; mudar uma nota é pedir ao NeoSon.
"""

import asyncio
import json
import re
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import date, datetime, tzinfo
from pathlib import Path
from uuid import UUID

from neoson_core.engine import OutboxEvent
from neoson_core.engine.game import name_key
from neoson_core.engine.notes import MAX_TOPICS, Note, related, topic_keys
from neoson_core.infrastructure import outbox
from neoson_core.infrastructure.db import connect, migrate, now_iso, transaction
from neoson_core.memory.curated import EVENT_TYPE
from neoson_core.memory.search import fts_query
from neoson_core.memory.wiki import md_text, safe_name, write_pages
from neoson_core.telemetry.vault import frontmatter

ROOT = Path("Notas")
# shortcut: uma nota liga no máximo a 20 outras; com assuntos muito repetidos, o grafo
# perde ligações mais antigas. Subir o limite se faltar conexão.
MAX_RELATED = 20
MAX_TEXT = 8000
# Pastas que o Windows não abre (o espelho do vault fica no PC).
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)", re.IGNORECASE)
_NOTE = (
    "SELECT n.*, c.name AS category,"
    # Na ordem em que foram ditos (rowid da inclusão).
    " (SELECT json_group_array(name) FROM (SELECT t.name FROM note_topics t"
    " WHERE t.note_id = n.id ORDER BY t.rowid)) AS topic_names"
    " FROM notes n JOIN note_categories c ON c.id = n.category_id"
)


class SqliteNoteStore:
    def __init__(self, path: Path, zone: tzinfo) -> None:
        self._path, self._zone = path, zone
        with closing(connect(path)) as connection:
            migrate(connection)
            _fill_days(connection, zone)

    async def categories(self) -> Sequence[tuple[str, int]]:
        return await asyncio.to_thread(self._categories)

    async def create_category(self, name: str) -> str:
        return await asyncio.to_thread(self._create_category, name)

    async def save(
        self,
        category: str,
        title: str,
        text: str,
        topics: Sequence[str],
        session_id: UUID | None,
        day: date | None = None,
    ) -> Note:
        return await asyncio.to_thread(
            self._save, category, title, text, topics, session_id, day
        )

    async def update(
        self,
        note_id: int,
        *,
        title: str | None = None,
        text: str | None = None,
        append: str | None = None,
        topics: Sequence[str] | None = None,
        category: str | None = None,
    ) -> Note | None:
        return await asyncio.to_thread(
            self._update, note_id, title, text, append, topics, category
        )

    async def delete(self, note_id: int) -> bool:
        return await asyncio.to_thread(self._delete, note_id)

    async def get(self, note_id: int) -> Note | None:
        return await asyncio.to_thread(self._get, note_id)

    async def search(
        self,
        query: str | None = None,
        category: str | None = None,
        topic: str | None = None,
        limit: int = 5,
        day: date | None = None,
    ) -> Sequence[Note]:
        return await asyncio.to_thread(self._search, query, category, topic, limit, day)

    async def related(self, note: Note) -> Sequence[tuple[Note, tuple[str, ...]]]:
        return await asyncio.to_thread(self._related, note)

    def _categories(self) -> list[tuple[str, int]]:
        with closing(connect(self._path)) as c:
            return [
                (row[0], row[1])
                for row in c.execute(
                    "SELECT c.name, COUNT(n.id) FROM note_categories c"
                    " LEFT JOIN notes n ON n.category_id = c.id AND n.status = 'active'"
                    " GROUP BY c.id ORDER BY c.id"
                )
            ]

    def _create_category(self, name: str) -> str:
        clean = " ".join(name.split())
        if not 2 <= len(clean) <= 40 or safe_name(clean) != clean:
            raise ValueError(
                'Nome de categoria inválido: use de 2 a 40 letras, sem / \\ : * ? " '
                "< > | # ^ [ ]."
            )
        if _RESERVED.fullmatch(clean):
            raise ValueError("Esse nome não pode virar pasta no Windows.")
        with closing(connect(self._path)) as c, transaction(c):
            if c.execute(
                "SELECT 1 FROM note_categories WHERE key = ?", (name_key(clean),)
            ).fetchone():
                raise ValueError(f"A categoria {clean} já existe.")
            c.execute(
                "INSERT INTO note_categories (name, key, created_at) VALUES (?, ?, ?)",
                (clean, name_key(clean), now_iso()),
            )
            _changed(c)
        return clean

    def _save(
        self,
        category: str,
        title: str,
        text: str,
        topics: Sequence[str],
        session_id: UUID | None,
        day: date | None,
    ) -> Note:
        title, body, keys = _title(title), _text(text), _topics(topics)
        today = datetime.now(self._zone).date()
        if day is not None and day > today:
            raise ValueError(
                "Esse dia ainda não chegou: anote em hoje ou num dia que já passou."
            )
        now = now_iso()
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                "INSERT INTO notes (category_id, title, body, source_session_id,"
                " created_at, updated_at, day) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    _category_id(c, category),
                    title,
                    body,
                    None if session_id is None else str(session_id),
                    now,
                    now,
                    (day or today).isoformat(),
                ),
            )
            note_id = int(cursor.lastrowid or 0)
            _set_topics(c, note_id, keys)
            _index(c, note_id)
            _changed(c)
            note = _get(c, note_id)
        assert note is not None
        return note

    def _update(
        self,
        note_id: int,
        title: str | None,
        text: str | None,
        append: str | None,
        topics: Sequence[str] | None,
        category: str | None,
    ) -> Note | None:
        with closing(connect(self._path)) as c, transaction(c):
            note = _get(c, note_id)
            if note is None:
                return None
            body = note.text if text is None else _text(text)
            if append is not None:
                body = _text(f"{body}\n\n{append}")
            c.execute(
                "UPDATE notes SET title = ?, body = ?, category_id = ?, updated_at = ?"
                " WHERE id = ?",
                (
                    note.title if title is None else _title(title),
                    body,
                    _category_id(c, note.category if category is None else category),
                    now_iso(),
                    note_id,
                ),
            )
            if topics is not None:
                _set_topics(c, note_id, _topics(topics))
            _index(c, note_id)
            _changed(c)
            return _get(c, note_id)

    def _delete(self, note_id: int) -> bool:
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                "UPDATE notes SET status = 'deleted', updated_at = ?"
                " WHERE id = ? AND status = 'active'",
                (now_iso(), note_id),
            )
            if not cursor.rowcount:
                return False
            _index(c, note_id)
            _changed(c)
            return True

    def _get(self, note_id: int) -> Note | None:
        with closing(connect(self._path)) as c:
            return _get(c, note_id)

    def _search(
        self,
        query: str | None,
        category: str | None,
        topic: str | None,
        limit: int,
        day: date | None,
    ) -> list[Note]:
        sql = _NOTE + " WHERE n.status = 'active'"
        params: list[object] = []
        if day:
            sql += " AND n.day = ?"
            params.append(day.isoformat())
        if category:
            sql += " AND c.key = ?"
            params.append(name_key(category))
        if topic:
            sql += " AND n.id IN (SELECT note_id FROM note_topics WHERE key = ?)"
            params.append(name_key(topic))
        match = fts_query(query) if query else None
        if query and match is None:
            return []
        if match is not None:
            sql = (
                f"SELECT q.* FROM ({sql}) q JOIN notes_fts ON notes_fts.rowid = q.id"
                " WHERE notes_fts MATCH ? ORDER BY bm25(notes_fts) LIMIT ?"
            )
            params += [match, limit]
        elif day:
            sql += " ORDER BY n.created_at, n.id LIMIT ?"  # o dia na ordem em que foi
            params.append(limit)
        else:
            sql += " ORDER BY n.created_at DESC, n.id DESC LIMIT ?"
            params.append(limit)
        with closing(connect(self._path)) as c:
            return [_note(row) for row in c.execute(sql, params)]

    def _related(self, note: Note) -> list[tuple[Note, tuple[str, ...]]]:
        keys = list(topic_keys(note.topics))
        if not keys:
            return []
        with closing(connect(self._path)) as c:
            others = [
                _note(row)
                for row in c.execute(
                    _NOTE + " WHERE n.status = 'active' AND n.id IN (SELECT note_id"
                    f" FROM note_topics WHERE key IN ({', '.join('?' * len(keys))}))",
                    keys,
                )
            ]
        return related(note, others, MAX_RELATED)


def export_notes(
    connection: sqlite3.Connection, vault: Path, zone: tzinfo
) -> list[Path]:
    categories = [
        row[0] for row in connection.execute("SELECT name FROM note_categories")
    ]
    notes = [
        _note(row)
        for row in connection.execute(
            _NOTE + " WHERE n.status = 'active' ORDER BY n.created_at, n.id"
        )
    ]
    paths: dict[int, Path] = {}
    used: set[Path] = set()
    for note in notes:
        # Nomes vindos do banco passam pelo mesmo filtro: nunca um caminho cru.
        day = f"{note.created_at.astimezone(zone):%Y-%m-%d}"
        path = ROOT / safe_name(note.category) / f"{day} {safe_name(note.title)}.md"
        if path in used:  # mesmo dia e mesmo título
            path = path.with_name(f"{path.stem} (#{note.id}).md")
        used.add(path)
        paths[note.id] = path
    # Por assunto: cada nota só se compara com as que dividem um (a export roda a
    # cada mudança da memória).
    keys = {note.id: list(topic_keys(note.topics)) for note in notes}
    by_topic: dict[str, list[Note]] = {}
    for note in notes:
        for key in keys[note.id]:
            by_topic.setdefault(key, []).append(note)
    pages = {}
    for note in notes:
        near = {o.id: o for k in keys[note.id] for o in by_topic[k]}
        links = related(note, list(near.values()), MAX_RELATED)
        pages[paths[note.id]] = _page(note, links, paths, zone)
    changed = write_pages(vault, ROOT, pages)
    # A pasta de cada categoria aparece no Obsidian mesmo antes da primeira nota.
    for name in categories:
        (vault / ROOT / safe_name(name)).mkdir(parents=True, exist_ok=True)
    return changed


def _page(
    note: Note,
    links: Sequence[tuple[Note, tuple[str, ...]]],
    paths: dict[int, Path],
    zone: tzinfo,
) -> str:
    when = note.created_at.astimezone(zone)
    head = frontmatter(
        {
            "tipo": "neoson-nota",
            "nota_id": note.id,
            "categoria": note.category,
            "criada_em": when.isoformat(),
            "atualizada_em": note.updated_at.astimezone(zone).isoformat(),
            "assuntos": list(note.topics),
        }
    )
    # Texto vira texto: nada do que foi dito vira link, imagem ou HTML.
    body = "\n".join(md_text(line) for line in note.text.splitlines())
    lines = [
        f"- [[{paths[other.id].with_suffix('').as_posix()}|{md_text(other.title)}]]"
        f" ({md_text(other.category)}) · {md_text(', '.join(shared))}"
        for other, shared in links
    ]
    related_part = ("\n\n## Relacionadas\n\n" + "\n".join(lines)) if lines else ""
    return (
        head
        + f"\n# {md_text(note.title)}\n\n"
        + f"_{md_text(note.category)} · {when:%d/%m/%Y %H:%M} · nota #{note.id} · "
        "para mudar, peça ao NeoSon_\n\n" + body + related_part + "\n"
    )


def _fill_days(c: sqlite3.Connection, zone: tzinfo) -> None:
    # Notas de antes do Diário: o dia em que foram escritas, no fuso do dono.
    rows = c.execute("SELECT id, created_at FROM notes WHERE day IS NULL").fetchall()
    if not rows:
        return
    with transaction(c):
        c.executemany(
            "UPDATE notes SET day = ? WHERE id = ?",
            [
                (f"{datetime.fromisoformat(at).astimezone(zone):%Y-%m-%d}", note_id)
                for note_id, at in rows
            ],
        )
        _changed(c)  # refaz a página que o worker tenha exportado antes disso


def _changed(c: sqlite3.Connection) -> None:
    # Sem texto no evento: o worker regera o vault a partir do banco.
    outbox.insert(c, OutboxEvent(type=EVENT_TYPE, payload={"action": "note"}))


def _category_id(c: sqlite3.Connection, name: str) -> int:
    row = c.execute(
        "SELECT id FROM note_categories WHERE key = ?", (name_key(name),)
    ).fetchone()
    if row is None:
        names = ", ".join(r[0] for r in c.execute("SELECT name FROM note_categories"))
        raise ValueError(f"A categoria {name} não existe. Categorias: {names}.")
    return int(row[0])


def _set_topics(c: sqlite3.Connection, note_id: int, keys: dict[str, str]) -> None:
    c.execute("DELETE FROM note_topics WHERE note_id = ?", (note_id,))
    c.executemany(
        "INSERT INTO note_topics (note_id, key, name) VALUES (?, ?, ?)",
        [(note_id, key, name) for key, name in keys.items()],
    )


def _index(c: sqlite3.Connection, note_id: int) -> None:
    c.execute("DELETE FROM notes_fts WHERE rowid = ?", (note_id,))
    note = _get(c, note_id)  # só a ativa: a apagada sai da busca
    if note is not None:
        c.execute(
            "INSERT INTO notes_fts (rowid, title, body, topics) VALUES (?, ?, ?, ?)",
            (note_id, note.title, note.text, " ".join(note.topics)),
        )


def _get(c: sqlite3.Connection, note_id: int) -> Note | None:
    row = c.execute(
        _NOTE + " WHERE n.id = ? AND n.status = 'active'", (note_id,)
    ).fetchone()
    return None if row is None else _note(row)


def _note(row: sqlite3.Row) -> Note:
    created_at = datetime.fromisoformat(row["created_at"])
    return Note(
        id=row["id"],
        category=row["category"],
        title=row["title"],
        text=row["body"],
        topics=tuple(json.loads(row["topic_names"])),
        created_at=created_at,
        updated_at=datetime.fromisoformat(row["updated_at"]),
        # Sem dia só entre a migração e o armazenamento abrir (ver `_fill_days`).
        day=date.fromisoformat(row["day"]) if row["day"] else created_at.date(),
    )


def _title(title: str) -> str:
    clean = " ".join(title.split())
    if not 2 <= len(clean) <= 120:
        raise ValueError("O título precisa ter de 2 a 120 letras.")
    return clean


def _text(text: str) -> str:
    clean = "\n".join(line.rstrip() for line in text.strip().splitlines())
    if not clean:
        raise ValueError("A nota está vazia.")
    if len(clean) > MAX_TEXT:
        raise ValueError(f"A nota passa de {MAX_TEXT} letras; divida em duas.")
    return clean


def _topics(topics: Sequence[str]) -> dict[str, str]:
    keys = topic_keys(topics)
    if not 1 <= len(keys) <= MAX_TOPICS or any(len(n) > 40 for n in keys.values()):
        raise ValueError(f"Dê de 1 a {MAX_TOPICS} assuntos curtos à nota.")
    return keys

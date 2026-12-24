"""Anotações em SQLite (implementa `NoteStore`) e o Diário no vault (`Notas/Diário/`).

Cada dia com alguma anotação vira `Notas/Diário/<AAAA-MM-DD>.md`, com as entradas do dia
por categoria (Acontecimentos, Ideias, Reflexões…), ligado ao dia anterior, ao seguinte
e aos dias com assunto em comum. A pasta é gerada a partir do banco; mudar uma entrada
é pedir ao NeoSon.
"""

import asyncio
import json
import re
import sqlite3
from collections.abc import Sequence
from contextlib import closing, suppress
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
DIARY = ROOT / "Diário"
ACCOUNTS = "acontecimentos"  # chave da categoria que abre o dia
# shortcut: uma nota ou um dia liga no máximo a 20 outros; com assuntos muito
# repetidos, o grafo perde ligações mais antigas. Subir o limite se faltar conexão.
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
    # Acontecimentos abrem o dia; as outras seções na ordem em que foram criadas.
    order = {
        name: (key != ACCOUNTS, category_id)
        for name, key, category_id in connection.execute(
            "SELECT name, key, id FROM note_categories"
        )
    }
    days: dict[date, list[Note]] = {}
    for row in connection.execute(
        _NOTE + " WHERE n.status = 'active' ORDER BY n.created_at, n.id"
    ):
        note = _note(row)
        days.setdefault(note.day, []).append(note)
    ordered = sorted(days)
    topics = {
        day: topic_keys([t for note in notes for t in note.topics])
        for day, notes in days.items()
    }
    # Por assunto: cada dia só se compara com os que dividem um.
    by_topic: dict[str, list[date]] = {}
    for day in ordered:
        for key in topics[day]:
            by_topic.setdefault(key, []).append(day)
    pages = {}
    for i, day in enumerate(ordered):
        mine = topics[day]
        near = {other for key in mine for other in by_topic[key] if other != day}
        shared = [
            (other, tuple(mine[k] for k in topics[other] if k in mine))
            for other in near
        ]
        # Mais assuntos em comum primeiro; no empate, o dia mais recente.
        shared.sort(key=lambda item: (len(item[1]), item[0]), reverse=True)
        around = (
            ordered[i - 1] if i else None,
            ordered[i + 1] if i + 1 < len(ordered) else None,
        )
        pages[_day_path(day)] = _page(
            day, days[day], order, around, shared[:MAX_RELATED], zone
        )
    changed = write_pages(vault, ROOT, pages)
    # As pastas por categoria, de antes do Diário, ficam vazias: saem do vault.
    for folder in (vault / ROOT).iterdir() if (vault / ROOT).is_dir() else ():
        if folder.is_dir() and not any(folder.iterdir()):
            with suppress(OSError):
                folder.rmdir()
    return changed


def _day_path(day: date) -> Path:
    return DIARY / f"{day:%Y-%m-%d}.md"


def _day_link(day: date, label: str) -> str:
    return f"[[{_day_path(day).with_suffix('').as_posix()}|{label}]]"


def _page(
    day: date,
    notes: Sequence[Note],
    order: dict[str, tuple[bool, int]],
    around: tuple[date | None, date | None],
    shared: Sequence[tuple[date, tuple[str, ...]]],
    zone: tzinfo,
) -> str:
    head = frontmatter(
        {
            "tipo": "neoson-diario",
            "dia": day.isoformat(),
            "notas": [note.id for note in notes],
            "assuntos": list(
                topic_keys([t for note in notes for t in note.topics]).values()
            ),
        }
    )
    before, after = around
    nav = []
    if before is not None:
        nav.append(_day_link(before, f"← {before:%d/%m/%Y}"))
    if after is not None:
        nav.append(_day_link(after, f"{after:%d/%m/%Y} →"))
    parts = [f"# Diário — {day:%d/%m/%Y}"]
    if nav:
        parts.append(f"_{' · '.join(nav)}_")
    parts.append("_para mudar, peça ao NeoSon_")
    for category in sorted({note.category for note in notes}, key=order.__getitem__):
        parts.append(f"## {md_text(category)}")
        parts += [_entry(note, zone) for note in notes if note.category == category]
    if shared:
        lines = [
            f"- {_day_link(other, f'{other:%d/%m/%Y}')} · {md_text(', '.join(names))}"
            for other, names in shared
        ]
        parts.append("## Relacionadas\n\n" + "\n".join(lines))
    return head + "\n" + "\n\n".join(parts) + "\n"


def _entry(note: Note, zone: tzinfo) -> str:
    when = note.created_at.astimezone(zone)
    # Um relato de outro dia não finge ter sido escrito nele.
    stamp = (
        f"{when:%H:%M}" if when.date() == note.day else f"escrita em {when:%d/%m/%Y}"
    )
    # Texto vira texto: nada do que foi dito vira link, imagem ou HTML.
    body = "\n".join(md_text(line) for line in note.text.splitlines())
    return (
        f"### {md_text(note.title)} · {stamp}\n\n"
        f"_nota #{note.id} · {md_text(', '.join(note.topics))}_\n\n{body}"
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

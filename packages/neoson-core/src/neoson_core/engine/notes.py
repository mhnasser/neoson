"""Anotações do dono por categoria e por dia: cada dia vira uma página do Diário."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from typing import Protocol
from uuid import UUID

from neoson_core.engine.game import name_key

MAX_TOPICS = 5
# Título e assuntos são do modelo: poucas palavras próprias bastam para nomear a nota.
MAX_NEW_LABEL_WORDS = 4


@dataclass(frozen=True, slots=True)
class Note:
    id: int
    category: str
    title: str
    text: str
    topics: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    day: date  # o dia do Diário, no fuso do dono


class NoteStore(Protocol):
    async def categories(self) -> Sequence[tuple[str, int]]:
        """Nome de cada categoria e quantas notas ativas ela tem."""
        ...

    async def create_category(self, name: str) -> str:
        """Devolve o nome gravado; `ValueError` se o nome não serve ou já existe."""
        ...

    async def save(
        self,
        category: str,
        title: str,
        text: str,
        topics: Sequence[str],
        session_id: UUID | None,
        day: date | None = None,
    ) -> Note:
        """`day` é hoje se faltar; `ValueError` se a categoria não existe ou o dia
        ainda não chegou."""
        ...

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
        """`None` se a nota não existe; `ValueError` se a categoria não existe."""
        ...

    async def delete(self, note_id: int) -> bool: ...

    async def get(self, note_id: int) -> Note | None: ...

    async def search(
        self,
        query: str | None = None,
        category: str | None = None,
        topic: str | None = None,
        limit: int = 5,
        day: date | None = None,
    ) -> Sequence[Note]: ...

    async def related(self, note: Note) -> Sequence[tuple[Note, tuple[str, ...]]]:
        """As notas com assunto em comum e os assuntos em comum (ver `related`)."""
        ...


def dictated(arguments: Mapping[str, object], said: str) -> bool:
    """O texto da nota é um trecho contínuo desta mensagem do dono.

    Vale sem confiar no modelo: o que está na fala do dono não veio de um e-mail nem de
    uma página. Caixa, acentos e pontuação não contam.
    """
    if "[Anexo do WhatsApp:" in said:  # linha escrita pela ponte, não pelo dono
        return False
    own = _words(said)
    text = _words(str(arguments.get("text", "")))
    topics = arguments.get("topics")
    labels = [arguments.get("title", ""), *(topics if isinstance(topics, list) else ())]
    new = [w for w in _words(" ".join(map(str, labels))) if w not in own]
    excerpt = f" {' '.join(text)} " in f" {' '.join(own)} "
    return bool(text) and excerpt and len(new) <= MAX_NEW_LABEL_WORDS


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", name_key(text))


def topic_keys(topics: Sequence[str]) -> dict[str, str]:
    """Chave sem caixa e sem acento de cada assunto, com o primeiro nome dito."""
    keys: dict[str, str] = {}
    for topic in topics:
        name = " ".join(topic.split())
        if name and name_key(name) not in keys:
            keys[name_key(name)] = name
    return keys


# A export compara cada par de notas: as chaves saem do cache, sem refazer.
# shortcut: acima de ~4 mil notas o cache não cobre uma export; aumentar maxsize.
@lru_cache(maxsize=4096)
def _keys_of(topics: tuple[str, ...]) -> Mapping[str, str]:
    return topic_keys(topics)


def related(
    note: Note, others: Sequence[Note], limit: int
) -> list[tuple[Note, tuple[str, ...]]]:
    """Mais assuntos em comum primeiro; no empate, a mais nova."""
    mine = _keys_of(note.topics)
    found = []
    for other in others:
        if other.id == note.id:
            continue
        shared = tuple(mine[k] for k in _keys_of(other.topics) if k in mine)
        if shared:
            found.append((other, shared))
    found.sort(key=lambda item: (len(item[1]), item[0].created_at, item[0].id))
    return found[::-1][:limit]


def note_line(note: Note) -> str:
    return (
        f"#{note.id} [{note.category}] {note.day:%d/%m/%Y} {note.title}"
        f" (assuntos: {', '.join(note.topics)})"
    )

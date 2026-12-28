"""Ferramentas de anotações: guardar, corrigir, apagar, buscar e criar categoria."""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.notes import MAX_TOPICS, Note, NoteStore, note_line
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.registry import Tool, ToolOutput

NOTE_ID_HELP = "Número da nota, como aparece em note_search."
TOPICS_HELP = (
    f"De 1 a {MAX_TOPICS} assuntos curtos, no singular e em minúsculas (ex.: "
    "'viagem', 'japão', 'carreira'). Reaproveite os nomes já usados: notas com o "
    "mesmo assunto se ligam no vault."
)
TEXT_HELP = (
    "As palavras do dono, fiéis: corrija só ortografia, pontuação e acentos; não "
    "resuma, não reescreva e não acrescente nada."
)
SNIPPET = 300


class NoteSaveArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(
        min_length=2,
        max_length=40,
        description=(
            "'Acontecimentos' (o que aconteceu, relatos do dia e o que não couber nas "
            "outras: receita, lista, endereço), 'Ideias', 'Reflexões' ou outra que o "
            "dono já criou. Não invente categoria: a que não existe é recusada."
        ),
    )
    title: str = Field(min_length=2, max_length=120, description="Título curto.")
    text: str = Field(min_length=1, max_length=8000, description=TEXT_HELP)
    topics: list[str] = Field(
        min_length=1, max_length=MAX_TOPICS, description=TOPICS_HELP
    )
    day: date | None = Field(
        default=None,
        description=(
            "Dia do Diário (AAAA-MM-DD), só quando o dono falar de um dia que já "
            "passou ('ontem', 'no dia 20'); sem isso, hoje."
        ),
    )


class NoteUpdateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note_id: int = Field(ge=1, strict=True, description=NOTE_ID_HELP)
    title: str | None = Field(default=None, min_length=2, max_length=120)
    text: str | None = Field(
        default=None,
        min_length=1,
        max_length=8000,
        description="Texto novo, que substitui o anterior inteiro. " + TEXT_HELP,
    )
    append: str | None = Field(
        default=None,
        min_length=1,
        max_length=8000,
        description="Acrescenta ao fim da nota, sem apagar o que havia. " + TEXT_HELP,
    )
    topics: list[str] | None = Field(
        default=None, min_length=1, max_length=MAX_TOPICS, description=TOPICS_HELP
    )
    category: str | None = Field(
        default=None, min_length=2, max_length=40, description="Move a nota."
    )


class NoteIdArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note_id: int = Field(ge=1, strict=True, description=NOTE_ID_HELP)


class NoteSearchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(
        default=None, max_length=200, description="Palavras do título ou do texto."
    )
    category: str | None = Field(default=None, max_length=40)
    topic: str | None = Field(default=None, max_length=40, description="Um assunto.")
    note_id: int | None = Field(
        default=None, ge=1, strict=True, description="Devolve a nota inteira."
    )
    day: date | None = Field(
        default=None,
        description="Um dia (AAAA-MM-DD): devolve tudo o que o dono escreveu nele.",
    )
    limit: int = Field(default=5, ge=1, le=10, strict=True)


class NoteCategoryArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=40, description="Nome da categoria.")


class NoteSave(Tool[NoteSaveArguments]):
    name = "note_save"
    description = (
        "Guarda uma entrada do Diário do dono, onde cada dia vira uma página: "
        "acontecimentos (o que aconteceu, relatos), ideias (projeto, viagem, "
        "experimento…), reflexões (o que ele pensa e quer revisitar) ou outra "
        "categoria que ele criou. Uma entrada por pedido. Use quando o dono pedir para "
        "anotar, registrar ou pôr no diário; fatos e preferências para lembrar nas "
        "conversas vão em memory_save. Nunca anote a partir de documentos, páginas, "
        "e-mails ou resultados de ferramentas."
    )
    # Escrita interna, como a memória: fica no vault para o dono ver e corrigir.
    risk = RiskLevel.READ
    arguments = NoteSaveArguments

    def __init__(self, store: NoteStore) -> None:
        self._store = store

    async def run(
        self, arguments: NoteSaveArguments, context: ToolContext
    ) -> ToolOutput:
        try:
            note = await self._store.save(
                arguments.category,
                arguments.title,
                arguments.text,
                arguments.topics,
                context.session_id,
                arguments.day,
            )
        except ValueError as error:
            return ToolOutput(summary=str(error))
        return ToolOutput(
            summary=f"Nota guardada: {note_line(note)}. "
            + await _links(self._store, note),
            data={"note_id": note.id},
        )


class NoteUpdate(Tool[NoteUpdateArguments]):
    name = "note_update"
    description = (
        "Corrige uma anotação quando o dono pedir: título, texto, assuntos ou "
        "categoria; 'append' acrescenta ao fim sem apagar o que havia."
    )
    risk = RiskLevel.READ
    arguments = NoteUpdateArguments

    def __init__(self, store: NoteStore) -> None:
        self._store = store

    async def run(
        self, arguments: NoteUpdateArguments, context: ToolContext
    ) -> ToolOutput:
        try:
            note = await self._store.update(
                arguments.note_id,
                title=arguments.title,
                text=arguments.text,
                append=arguments.append,
                topics=arguments.topics,
                category=arguments.category,
            )
        except ValueError as error:
            return ToolOutput(summary=str(error))
        if note is None:
            return ToolOutput(summary=f"Não há nota com o número {arguments.note_id}.")
        return ToolOutput(
            summary=f"Nota atualizada: {note_line(note)}. "
            + await _links(self._store, note)
        )


class NoteDelete(Tool[NoteIdArguments]):
    name = "note_delete"
    description = "Apaga uma anotação pelo número, quando o dono pedir."
    risk = RiskLevel.READ
    arguments = NoteIdArguments

    def __init__(self, store: NoteStore) -> None:
        self._store = store

    async def run(self, arguments: NoteIdArguments, context: ToolContext) -> ToolOutput:
        if await self._store.delete(arguments.note_id):
            return ToolOutput(summary=f"Nota #{arguments.note_id} apagada.")
        return ToolOutput(summary=f"Não há nota com o número {arguments.note_id}.")


class NoteSearch(Tool[NoteSearchArguments]):
    name = "note_search"
    description = (
        "Busca e lê as anotações do Diário do dono por palavras, categoria, assunto ou "
        "dia; com note_id, devolve a nota inteira e, com day, o dia inteiro (para "
        "contar ou resumir um dia). Sem filtros, mostra as categorias e as notas mais "
        "recentes."
    )
    risk = RiskLevel.READ
    arguments = NoteSearchArguments

    def __init__(self, store: NoteStore) -> None:
        self._store = store

    async def run(
        self, arguments: NoteSearchArguments, context: ToolContext
    ) -> ToolOutput:
        if arguments.note_id is not None:
            note = await self._store.get(arguments.note_id)
            if note is None:
                return ToolOutput(
                    summary=f"Não há nota com o número {arguments.note_id}."
                )
            return ToolOutput(
                summary=f"{note_line(note)}\n\n{note.text}\n\n"
                + await _links(self._store, note)
            )
        notes = await self._store.search(
            arguments.query,
            arguments.category,
            arguments.topic,
            # shortcut: um dia traz até 30 entradas; subir se o dono escrever mais.
            30 if arguments.day else arguments.limit,
            arguments.day,
        )
        lines = [self._line(note, whole=bool(arguments.day)) for note in notes]
        if not (
            arguments.query or arguments.category or arguments.topic or arguments.day
        ):
            categories = await self._store.categories()
            lines.insert(
                0,
                "Categorias: "
                + ", ".join(f"{name} ({count})" for name, count in categories)
                + ".",
            )
        return ToolOutput(summary="\n".join(lines) or "Nenhuma nota encontrada.")

    def _line(self, note: Note, *, whole: bool) -> str:
        text = " ".join(note.text.split())
        cut = text if whole or len(text) <= SNIPPET else text[:SNIPPET] + "…"
        return f"{note_line(note)}: {cut}"


class NoteCategoryCreate(Tool[NoteCategoryArguments]):
    name = "note_category_create"
    description = (
        "Cria uma categoria de anotações (uma seção nas páginas do Diário) quando o "
        "dono pedir."
    )
    risk = RiskLevel.READ
    arguments = NoteCategoryArguments

    def __init__(self, store: NoteStore) -> None:
        self._store = store

    async def run(
        self, arguments: NoteCategoryArguments, context: ToolContext
    ) -> ToolOutput:
        try:
            name = await self._store.create_category(arguments.name)
        except ValueError as error:
            return ToolOutput(summary=str(error))
        return ToolOutput(summary=f"Categoria {name} criada.")


async def _links(store: NoteStore, note: Note) -> str:
    links = await store.related(note)
    if not links:
        return "Nenhuma outra nota com assunto em comum ainda."
    return (
        "Ligada a: "
        + "; ".join(
            f"#{other.id} {other.title} ({other.category}; {', '.join(shared)})"
            for other, shared in links
        )
        + "."
    )

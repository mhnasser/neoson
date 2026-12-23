"""Wiki do NeoSon no vault (`Wiki/`): o que ele sabe, organizado, fora do histórico.

Com o grafo ligado, uma página por pessoa, projeto, assunto, decisão ou evento com
fatos ativos. Cada linha leva a fonte e a data; o que é antigo ganha aviso de possível
desatualização. A pasta é gerada: edições no Obsidian são sobrescritas (a volta para o
NeoSon fica fora do escopo). O perfil do dono fica só no banco e não entra aqui.
"""

import re
import sqlite3
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

from neoson_core.telemetry.vault import frontmatter, write_atomic

ROOT = Path("Wiki")
STALE = timedelta(days=180)
KIND_DIRS = {
    "Person": "Pessoas",
    "Project": "Projetos",
    "Concept": "Assuntos",
    "Decision": "Decisões",
    "Event": "Eventos",
}
RELATIONS = {
    "WORKS_ON": "trabalha em",
    "MENTIONS": "menciona",
    "DECIDED": "decidiu",
    "DEPENDS_ON": "depende de",
    "DERIVED_FROM": "vem de",
    "RELATES_TO": "tem relação com",
    "USES_SKILL": "usa a skill",
}
_UNSAFE = re.compile(r'[\\/:*?"<>|#^\[\]]+')
STALE_NOTE = "⚠️ pode estar desatualizado"
GENERATED = "Gerado pelo NeoSon a partir da memória; edições aqui são sobrescritas."


def export_wiki(
    connection: sqlite3.Connection, vault: Path, zone: tzinfo, now: datetime
) -> list[Path]:
    pages: dict[Path, str] = {}
    _entity_pages(connection, zone, now, pages)
    if pages:  # sem grafo ou sem fato ativo, nada de pasta vazia
        pages[ROOT / "Indice.md"] = _index(pages)
    changed = [vault / p for p, text in pages.items() if write_atomic(vault / p, text)]
    # O que deixou de existir (item esquecido, fato retirado) sai da wiki.
    for old in (vault / ROOT).rglob("*.md"):
        if old.relative_to(vault) not in pages:
            old.unlink()
            changed.append(old)
    return changed


def _entity_pages(
    c: sqlite3.Connection, zone: tzinfo, now: datetime, pages: dict[Path, str]
) -> None:
    rows = c.execute(
        "SELECT f.relation, f.source_id, f.observed_at, f.valid_to,"
        " s.id AS sid, s.kind AS skind, s.name AS sname,"
        " o.id AS oid, o.kind AS okind, o.name AS oname"
        " FROM graph_facts f JOIN graph_entities s ON s.id = f.subject_id"
        " JOIN graph_entities o ON o.id = f.object_id"
        " WHERE f.status = 'active' ORDER BY f.observed_at"
    ).fetchall()
    paths: dict[str, Path] = {}
    used: set[Path] = set()

    def path_for(entity: str, kind: str, name: str) -> Path | None:
        if kind not in KIND_DIRS:
            return None
        if entity not in paths:
            path = ROOT / KIND_DIRS[kind] / f"{_safe(name)}.md"
            if path in used:  # dois nomes iguais depois de limpos
                path = path.with_name(f"{path.stem} ({entity[-6:]}).md")
            used.add(path)
            paths[entity] = path
        return paths[entity]

    lines: dict[Path, list[str]] = {}
    titles: dict[Path, str] = {}
    for row in rows:
        subject = path_for(row["sid"], row["skind"], row["sname"])
        obj = path_for(row["oid"], row["okind"], row["oname"])
        relation = RELATIONS.get(row["relation"], row["relation"].lower())
        seen = datetime.fromisoformat(row["observed_at"])
        old = now - seen > STALE or (
            row["valid_to"] is not None
            and datetime.fromisoformat(row["valid_to"]) < now
        )
        note = f"fonte: {row['source_id']} · visto em {seen.astimezone(zone):%d/%m/%Y}"
        note += f" · {STALE_NOTE}" if old else ""
        for here, there, there_name, forward in (
            (subject, obj, row["oname"], True),
            (obj, subject, row["sname"], False),
        ):
            if here is None:
                continue
            link = _link(there, there_name)
            text = f"{relation} {link}" if forward else f"{link} {relation} esta página"
            lines.setdefault(here, []).append(f"- {text}  \n  _{note}_")
        if subject is not None:
            titles[subject] = row["sname"]
        if obj is not None:
            titles[obj] = row["oname"]
    for path, entries in lines.items():
        pages[path] = _page(
            {"tipo": "neoson-wiki", "fonte": "grafo", "fatos": len(entries)},
            titles[path],
            entries,
        )


def _index(pages: dict[Path, str]) -> str:
    groups: dict[str, list[str]] = {}
    for path in sorted(pages):
        groups.setdefault(path.parent.name, []).append(
            f"- [[{path.with_suffix('').as_posix()}|{path.stem}]]"
        )
    body = [
        line for group, links in groups.items() for line in (f"\n## {group}", *links)
    ]
    return _page(
        {"tipo": "neoson-wiki", "paginas": len(pages)},
        "Wiki do NeoSon",
        body or ["Ainda não há o que mostrar."],
    )


def _page(meta: dict[str, object], title: str, lines: list[str]) -> str:
    return (
        frontmatter(meta)
        + f"\n# {title}\n\n_{GENERATED}_\n\n"
        + "\n".join(lines)
        + "\n"
    )


def _link(path: Path | None, name: str) -> str:
    return name if path is None else f"[[{path.with_suffix('').as_posix()}|{name}]]"


def _safe(name: str) -> str:
    return " ".join(_UNSAFE.sub(" ", name).split())[:80].strip(" .") or "sem nome"

"""Painel Memory Intelligence (§13.1): só contagens, sem nomes, textos ou fontes."""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from neoson_core.telemetry.vault import frontmatter

PANEL = Path("Dashboard") / "Memory-Intelligence.md"
STATUSES = ("pending", "active", "retracted")
SOURCE_LABELS = {"memory_fact": "Memória", "document": "Documento"}


@dataclass(frozen=True, slots=True)
class MemoryMetrics:
    curated: Mapping[str, int] = field(default_factory=dict)
    facts: Mapping[str, int] = field(default_factory=dict)
    facts_by_source: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    contradictions: int = 0
    corroborated: int = 0
    active_relations: int = 0
    connected_entities: int = 0
    jobs: Mapping[str, int] = field(default_factory=dict)
    job_errors: Mapping[str, int] = field(default_factory=dict)
    documents: Mapping[str, int] = field(default_factory=dict)


def memory_metrics(connection: sqlite3.Connection) -> MemoryMetrics:
    def counts(sql: str) -> dict[str, int]:
        return {str(row[0]): int(row[1]) for row in connection.execute(sql)}

    by_source: dict[str, dict[str, int]] = {}
    for kind, status, total in connection.execute(
        "SELECT substr(source_id, 1, instr(source_id, ':') - 1), status, COUNT(*)"
        " FROM graph_facts GROUP BY 1, 2"
    ):
        by_source.setdefault(str(kind), {})[str(status)] = int(total)
    # Mesmo trio (sujeito, relação, objeto) vindo de fontes diferentes.
    contradictions, corroborated = connection.execute(
        "SELECT COALESCE(SUM(active > 0 AND retracted > 0), 0),"
        " COALESCE(SUM(active > 1), 0) FROM (SELECT"
        " SUM(status = 'active') AS active, SUM(status = 'retracted') AS retracted"
        " FROM graph_facts GROUP BY subject_id, relation, object_id)"
    ).fetchone()
    active_relations = connection.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM graph_facts WHERE status = 'active'"
        " GROUP BY subject_id, relation, object_id)"
    ).fetchone()[0]
    connected_entities = connection.execute(
        "SELECT COUNT(*) FROM (SELECT subject_id AS entity_id FROM graph_facts"
        " WHERE status = 'active' UNION SELECT object_id FROM graph_facts"
        " WHERE status = 'active')"
    ).fetchone()[0]
    return MemoryMetrics(
        curated=counts("SELECT status, COUNT(*) FROM memory_facts GROUP BY status"),
        facts=counts("SELECT status, COUNT(*) FROM graph_facts GROUP BY status"),
        facts_by_source=by_source,
        contradictions=int(contradictions),
        corroborated=int(corroborated),
        active_relations=int(active_relations),
        connected_entities=int(connected_entities),
        jobs=counts(
            "SELECT kind || ':' || status, COUNT(*) FROM graph_jobs GROUP BY 1"
        ),
        job_errors=counts(
            "SELECT last_error, COUNT(*) FROM graph_jobs"
            " WHERE last_error IS NOT NULL AND status IN ('pending', 'failed')"
            " GROUP BY last_error"
        ),
        documents=counts("SELECT status, COUNT(*) FROM documents GROUP BY status"),
    )


def render_memory(metrics: MemoryMetrics) -> str:
    facts = metrics.facts
    head = frontmatter(
        {
            "tipo": "neoson-dashboard",
            "painel": "Memory Intelligence",
            "memorias_ativas": metrics.curated.get("active", 0),
            "fatos_pendentes": facts.get("pending", 0),
            "fatos_ativos": facts.get("active", 0),
            "fatos_retirados": facts.get("retracted", 0),
            "contradicoes": metrics.contradictions,
            "documentos_ativos": metrics.documents.get("active", 0),
            "relacoes_ativas": metrics.active_relations,
            "entidades_conectadas": metrics.connected_entities,
        }
    )
    sources = "\n".join(
        f"| {SOURCE_LABELS.get(kind, kind)} | "
        + " | ".join(str(values.get(status, 0)) for status in STATUSES)
        + " |"
        for kind, values in sorted(metrics.facts_by_source.items())
    )
    jobs = "\n".join(
        f"| {key.replace(':', ' / ')} | {total} |"
        for key, total in sorted(metrics.jobs.items())
    )
    errors = "\n".join(
        f"| {error} | {total} |" for error, total in sorted(metrics.job_errors.items())
    )
    return (
        f"{head}\n# Memória e conexões\n\n"
        "Este é um resumo do último export do vault. Nomes e relações pessoais "
        "não aparecem neste painel.\n\n"
        "## O que existe agora\n\n"
        "| Informação | Quantidade | O que significa |\n|---|---:|---|\n"
        f"| Memórias salvas | {metrics.curated.get('active', 0)} | "
        "Textos que você pediu para lembrar. |\n"
        f"| Relações aprovadas | {metrics.active_relations} | "
        "Conexões únicas entre pessoas, projetos, assuntos ou documentos. |\n"
        f"| Entidades conectadas | {metrics.connected_entities} | "
        "Itens que participam dessas relações aprovadas. |\n"
        f"| Relações para revisar | {facts.get('pending', 0)} | "
        "Propostas que ainda não entram nas respostas. |\n\n"
        + (
            "**Ainda não há conexões aprovadas no grafo.** As memórias "
            "salvas continuam "
            "disponíveis como texto; a extração de relações é opcional e exige "
            "revisão.\n\n"
            if metrics.active_relations == 0
            else "As relações aprovadas podem ajudar na busca quando o grafo "
            "está ligado.\n\n"
        )
        + "**Como se conectam:** uma memória salva ou um documento pode sugerir uma "
        "relação, como ‘pessoa trabalha em projeto’. Ela entra primeiro como pendente; "
        "só depois da revisão passa a ser usada. Duas fontes podem sustentar a mesma "
        "relação, por isso o total de fatos ativos pode ser maior que o de "
        "conexões únicas.\n\n"
        "Abra as notas: [[Memoria/Usuario/Fatos|O que o NeoSon lembra de você]] · "
        "[[Memoria/NeoSon/Fatos|O que lembra de si]].\n\n"
        "## Revisão e histórico\n\n"
        "| Situação | Quantidade |\n|---|---:|\n"
        f"| Relações pendentes | {facts.get('pending', 0)} |\n"
        f"| Fatos ativos por fonte | {facts.get('active', 0)} |\n"
        f"| Fatos retirados | {facts.get('retracted', 0)} |\n"
        f"| Possíveis contradições | {metrics.contradictions} |\n"
        f"| Relações apoiadas por mais de uma fonte | {metrics.corroborated} |\n"
        f"| Memórias esquecidas | {metrics.curated.get('forgotten', 0)} |\n"
        f"| Documentos ativos / esquecidos | {metrics.documents.get('active', 0)}"
        f" / {metrics.documents.get('forgotten', 0)} |\n\n"
        "Uma possível contradição é a mesma relação aprovada numa fonte e retirada "
        "em outra; ela precisa de revisão humana.\n\n"
        "## Origem das relações\n\n"
        "| Fonte | Para revisar | Ativas | Retiradas |\n|---|---:|---:|---:|\n"
        f"{sources or '| Nenhuma relação extraída | 0 | 0 | 0 |'}\n\n"
        "## Processamento\n\n"
        "| Tipo / estado | Jobs |\n|---|---:|\n"
        f"{jobs or '| Nenhum job registrado | 0 |'}\n\n"
        "| Erro | Jobs |\n|---|---:|\n"
        f"{errors or '| Nenhum erro registrado | 0 |'}\n\n"
        "A revisão de relações ainda é feita no terminal com `neoson-graph pending`. "
        "Este painel não aprova nem altera fatos.\n\n"
        "[[Dashboard/Home|Voltar à visão geral]]\n"
    )

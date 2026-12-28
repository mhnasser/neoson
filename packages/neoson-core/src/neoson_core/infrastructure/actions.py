"""Persistência de concessões; nenhum efeito externo dentro da transação SQLite."""

import json
import math
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from neoson_core.engine.actions import (
    ActionConflict,
    ActionNotFound,
    ActionView,
    PendingAction,
    canonical,
    checksum,
)
from neoson_core.engine.messages import ToolCall
from neoson_core.engine.persistence import OutboxEvent
from neoson_core.engine.tools import RiskLevel, from_outside
from neoson_core.infrastructure import outbox
from neoson_core.infrastructure.db import connect, migrate, now_iso, transaction


def insert(connection: sqlite3.Connection, action: PendingAction) -> None:
    text = action.serialize()
    connection.execute(
        "INSERT INTO pending_actions "
        "(id,run_id,session_id,owner,payload,checksum,expires_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (
            str(action.id),
            str(action.run_id),
            str(action.session_id),
            action.owner,
            text,
            checksum(text),
            action.expires_at.isoformat(),
            now_iso(),
        ),
    )


def _decode(row: sqlite3.Row) -> ActionView:
    try:
        if (
            (
                row["state"]
                in ("approved", "executing", "completed", "unknown", "invalid")
                and row["decision"] != "approve"
            )
            or (row["state"] == "denied" and row["decision"] != "deny")
            or (row["state"] == "pending" and row["decision"] is not None)
        ):
            raise ValueError
        if checksum(row["payload"]) != row["checksum"]:
            raise ValueError
        data = json.loads(row["payload"])
        call = data["call"]
        skill = data["skill"]
        if skill is not None and (
            not isinstance(skill, list)
            or len(skill) != 3
            or not all(isinstance(s, str) and s for s in skill)
        ):
            raise ValueError
        timeout = data["timeout_seconds"]
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError
        if not isinstance(data["owner"], str) or not data["owner"]:
            raise ValueError
        if not isinstance(data["context"], str) or len(data["context"]) != 64:
            raise ValueError
        if not isinstance(call["id"], str) or not isinstance(call["name"], str):
            raise ValueError
        if not isinstance(call["arguments"], dict):
            raise ValueError
        action = PendingAction(
            UUID(data["id"]),
            UUID(data["run_id"]),
            UUID(data["session_id"]),
            data["owner"],
            ToolCall(call["id"], call["name"], call["arguments"]),
            data["context"],
            datetime.fromisoformat(data["expires_at"]),
            timeout,
            RiskLevel(data["risk"]),
            None if skill is None else tuple(skill),
        )
        if (
            action.expires_at.utcoffset() is None
            or (
                str(action.id),
                str(action.run_id),
                str(action.session_id),
                action.owner,
                action.expires_at.isoformat(),
            )
            != (
                row["id"],
                row["run_id"],
                row["session_id"],
                row["owner"],
                row["expires_at"],
            )
            or action.serialize() != row["payload"]
        ):
            raise ValueError
        return ActionView(action, row["state"], row["decision"])
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        raise ActionConflict("Registro de autorização inválido.") from None


def _get(c: sqlite3.Connection, action_id: UUID, owner: str) -> ActionView:
    row = c.execute(
        "SELECT * FROM pending_actions WHERE id=? AND owner=?", (str(action_id), owner)
    ).fetchone()
    if row is None:
        raise ActionNotFound
    view = _decode(row)
    if view.state in ("pending", "approved") and view.action.expires_at <= datetime.now(
        UTC
    ):
        c.execute(
            "UPDATE pending_actions SET state='expired',updated_at=? WHERE id=?",
            (now_iso(), str(action_id)),
        )
        return ActionView(view.action, "expired", view.decision)
    return view


def _event(c: sqlite3.Connection, action: PendingAction, state: str) -> None:
    outbox.insert(
        c,
        OutboxEvent(
            type="neoson.action." + state,
            run_id=action.run_id,
            session_id=action.session_id,
            payload={"action_id": str(action.id)},
        ),
    )


# Ações sobre um item pelo número: tabela, argumento com o número e o texto mostrado.
_TARGETS = {
    "memory_save": ("memory_facts", "replaces", "content"),
    "memory_forget": ("memory_facts", "fact_id", "content"),
    "profile_save": ("owner_profile", "replaces", "content"),
    "profile_forget": ("owner_profile", "item_id", "content"),
    "note_update": ("notes", "note_id", "title"),
    "note_delete": ("notes", "note_id", "title"),
    "task_update": ("tasks", "task_id", "title"),
    "task_cancel": ("tasks", "task_id", "title"),
    "goal_update": ("goals", "goal_id", "title"),
    "document_save": ("media_assets", "asset_id", "file_name"),
}
OUTCOMES = {
    "completed": "concluída",
    "denied": "recusada pelo usuário",
    "unknown": "aprovada, mas sem confirmação de que foi concluída",
    "invalid": "não executada: incompatível com as permissões atuais",
}


def _note(
    c: sqlite3.Connection,
    action: PendingAction,
    state: str,
    summary: str | None = None,
) -> None:
    # Sem o desfecho no histórico, o modelo propõe a mesma ação a cada mensagem; com o
    # resumo do resultado, a próxima mensagem continua de onde a ação parou.
    call = action.call
    result = f" Resultado: {' '.join(summary.split())[:300]}" if summary else ""
    # Os argumentos vêm do modelo: a nota herda a marca da execução que propôs a ação.
    # Com o resultado de uma ferramenta de fora (página aprovada, servidor MCP), a nota
    # é conteúdo de fora.
    c.execute(
        "INSERT INTO messages (session_id, role, content, created_at, external,"
        " derived) VALUES (?, 'assistant', ?, ?, ?, (SELECT COALESCE(MAX(derived), 0)"
        " FROM messages WHERE run_id = ?))",
        (
            str(action.session_id),
            f"Ação {call.name} {canonical(dict(call.arguments))}: {OUTCOMES[state]}."
            + result,
            now_iso(),
            int(bool(result) and from_outside(call.name)),
            str(action.run_id),
        ),
    )


class SqliteActionStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        with closing(connect(path)) as c:
            migrate(c)

    def get(self, action_id: UUID, owner: str) -> ActionView:
        with closing(connect(self.path)) as c, transaction(c):
            return _get(c, action_id, owner)

    def for_run(self, run_id: UUID, owner: str) -> tuple[ActionView, ...]:
        with closing(connect(self.path)) as c, transaction(c):
            ids = c.execute(
                "SELECT id FROM pending_actions WHERE run_id=? AND owner=? "
                "ORDER BY id LIMIT 64",
                (str(run_id), owner),
            ).fetchall()
            return tuple(_get(c, UUID(r[0]), owner) for r in ids)

    def last_request(
        self, run_id: UUID, owner: str
    ) -> tuple[str, str, tuple[ActionView, ...]] | None:
        with closing(connect(self.path)) as c, transaction(c):
            asked = c.execute(
                "SELECT s.id, s.channel, m.content, asked.rowid AS first"
                " FROM runs r JOIN sessions s ON s.id = r.session_id"
                " JOIN messages m ON m.id = (SELECT MAX(id) FROM messages"
                " WHERE session_id = s.id AND role = 'user')"
                " JOIN runs asked ON asked.id = m.run_id"
                " WHERE r.id = ? AND r.rowid ="
                " (SELECT MAX(rowid) FROM runs WHERE session_id = s.id)",
                (str(run_id),),
            ).fetchone()
            if asked is None:
                return None
            # O pedido pode ter parado mais de uma vez: conta desde a primeira.
            ids = c.execute(
                "SELECT a.id FROM pending_actions a JOIN runs r ON r.id = a.run_id"
                " WHERE a.session_id = ? AND a.owner = ? AND r.rowid >= ?"
                " ORDER BY r.rowid, a.rowid",
                (asked["id"], owner, asked["first"]),
            ).fetchall()
            views = tuple(_get(c, UUID(r[0]), owner) for r in ids)
        return asked["channel"], asked["content"], views

    def target(self, call: ToolCall) -> str | None:
        found = _TARGETS.get(call.name)
        key = call.arguments.get(found[1]) if found else None
        # Só o arquivo tem id de texto, e ele não tem situação.
        file = found is not None and found[0] == "media_assets"
        if found is None or type(key) is not (str if file else int):
            return None
        still = "" if file else " AND status IN ('active', 'paused')"
        with closing(connect(self.path)) as c:
            row = c.execute(
                f"SELECT {found[2]} FROM {found[0]} WHERE id = ?{still}",
                (key,),
            ).fetchone()
        return None if row is None else str(row[0])

    def open_for(self, owner: str, limit: int = 20) -> tuple[ActionView, ...]:
        """Ações ainda decidíveis ou retomáveis, mais recentes primeiro."""
        with closing(connect(self.path)) as c, transaction(c):
            ids = c.execute(
                "SELECT id FROM pending_actions WHERE owner=? "
                "AND state IN ('pending','approved') "
                "ORDER BY expires_at DESC, id LIMIT ?",
                (owner, limit),
            ).fetchall()
            views = [_get(c, UUID(r[0]), owner) for r in ids]
            # `_get` marca as vencidas como expiradas; elas saem da lista.
            return tuple(v for v in views if v.state in ("pending", "approved"))

    def decide(self, action_id: UUID, owner: str, approve: bool) -> ActionView:
        decision = "approve" if approve else "deny"
        with closing(connect(self.path)) as c, transaction(c):
            view = _get(c, action_id, owner)
            if view.decision == decision:
                return view
            if view.state != "pending":
                raise ActionConflict("Ação não aceita esta decisão.")
            state = "approved" if approve else "denied"
            c.execute(
                "UPDATE pending_actions SET state=?,decision=?,updated_at=? WHERE id=?",
                (state, decision, now_iso(), str(action_id)),
            )
            _event(c, view.action, state)
            if not approve:
                _note(c, view.action, state)
            return ActionView(view.action, state, decision)

    def claim(self, action: PendingAction) -> bool:
        with closing(connect(self.path)) as c, transaction(c):
            view = _get(c, action.id, action.owner)
            if (
                view.state != "approved"
                or view.action != action
                or view.action.serialize() != action.serialize()
            ):
                return False
            changed = c.execute(
                "UPDATE pending_actions SET state='executing',updated_at=? "
                "WHERE id=? AND state='approved'",
                (now_iso(), str(action.id)),
            ).rowcount
            if changed:
                _event(c, action, "executing")
            return changed == 1

    def finish(
        self, action: PendingAction, state: str, summary: str | None = None
    ) -> None:
        if state not in ("invalid", "unknown", "completed"):
            raise ValueError("Estado de ação inválido.")
        expected = "approved" if state == "invalid" else "executing"
        with closing(connect(self.path)) as c, transaction(c):
            view = _get(c, action.id, action.owner)
            if view.state != expected or view.action.serialize() != action.serialize():
                raise ActionConflict("Ação indisponível para confirmação.")
            c.execute(
                "UPDATE pending_actions SET state=?,updated_at=? WHERE id=?",
                (state, now_iso(), str(action.id)),
            )
            _event(c, action, state)
            _note(c, action, state, summary if state == "completed" else None)

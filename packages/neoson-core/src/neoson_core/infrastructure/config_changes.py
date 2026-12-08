"""Histórico de mudanças da configuração: só nomes e digests, nunca valores."""

import json
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from neoson_core.infrastructure.db import connect, migrate, transaction


def record_config_change(
    db: Path, runtime_hash: str, digests: Mapping[str, str]
) -> list[str] | None:
    """Grava se o hash mudou desde o último registro; devolve as chaves alteradas."""
    with closing(connect(db)) as connection:
        migrate(connection)
        with transaction(connection):
            last = connection.execute(
                "SELECT runtime_hash, digests_json FROM config_changes"
                " ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if last is not None and last[0] == runtime_hash:
                return None
            before: dict[str, str] = {} if last is None else json.loads(last[1])
            keys = sorted(
                key
                for key in before.keys() | digests.keys()
                if before.get(key) != digests.get(key)
            )
            connection.execute(
                "INSERT INTO config_changes"
                " (changed_at, runtime_hash, keys_json, digests_json)"
                " VALUES (?, ?, ?, ?)",
                (
                    datetime.now(UTC).isoformat(),
                    runtime_hash,
                    json.dumps(keys),
                    json.dumps(dict(digests), sort_keys=True),
                ),
            )
            return keys

"""Funções criadas pelo construtor de funções (ADR-007), uma por módulo.

Cada uma chegou por um pedido do dono, foi implementada pelo agente de código num PR
com testes e CI e publicada com o sim dele. Por isso, toda função daqui tem risco
`sensitive_write`: cada uso pede o sim do dono (um teste confere).
"""

from typing import Any

from neoson_core.tools.registry import Tool

# Acrescente a classe da função aqui, no mesmo PR que a cria.
BUILT_TOOLS: tuple[type[Tool[Any]], ...] = ()

"""Texto do painel de aprovação: o pedido em português, como a ponte mostra no WhatsApp.

Só um conjunto de argumentos conhecido ganha o texto amigável, que omite apenas o id
opaco do compromisso ou do e-mail; qualquer outro mostra cada valor.
"""

import json
import unicodedata
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any

from neoson_contracts.api.v1.actions import ActionResponse

# Linhas que cabem acima dos botões na tela de 7" (fonte 16); maior que isso não
# ganha botões: a tela só aprova o que mostra inteiro.
PANEL_ROWS, PANEL_COLUMNS = 11, 60
TOO_LONG = (
    "O pedido não cabe nesta tela. "
    "Aprove ou negue no painel web, em Autorizações, ou peça pelo WhatsApp."
)
DAYS = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)
SHORT_DAYS = dict(
    zip(
        "monday tuesday wednesday thursday friday saturday sunday".split(),
        "seg ter qua qui sex sáb dom".split(),
        strict=True,
    )
)
EVERY = {
    "daily": ("todo dia", "dias"),
    "weekly": ("toda semana", "semanas"),
    "monthly": ("todo mês", "meses"),
    "yearly": ("todo ano", "anos"),
}
KINDS = {
    "preference": "preferência",
    "habit": "hábito",
    "need": "necessidade",
    "fact": "fato",
    "reflection": "reflexão",
    "autobiographical": "autobiográfico",
}
Args = Mapping[str, Any]


def visible(text: str) -> str:
    """Escapa controles, formatação e separadores Unicode; só `\\n` quebra a linha."""
    return "".join(
        ch
        if ch == "\n" or unicodedata.category(ch)[0] not in "CZ" or ch == " "
        else f"\\u{ord(ch):04x}"
        for ch in text
    )


def columns(line: str) -> int:
    # Largos (CJK, emoji) ocupam duas colunas; na dúvida, estimar a mais é seguro.
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in line)


def fits(text: str) -> bool:
    rows = sum(max(1, -(-columns(line) // PANEL_COLUMNS)) for line in text.split("\n"))
    return rows <= PANEL_ROWS


def _line(value: object) -> str:
    """Campo de uma linha não forja outra linha do painel."""
    return str(value).replace("\n", " ")


def _date(day: date) -> str:
    year = "" if day.year == datetime.now().year else f"/{day.year}"
    return f"{day:%d/%m}{year}"


def _slot(start: str, end: str) -> str:
    first, last = (datetime.fromisoformat(t).astimezone() for t in (start, end))
    until = "" if first.date() == last.date() else f"{_day(last)}, "
    return f"{_day(first)}, das {first:%H:%M} às {until}{last:%H:%M}"


def _day(moment: datetime) -> str:
    return f"{DAYS[moment.weekday()]}, {_date(moment)}"


def _event(a: Args) -> str:
    return f"{_line(a['title'])}\n{_slot(a['start'], a['end'])}"


def _repeats(rule: Args | None) -> str:
    if rule is None:
        return ""
    if not rule.keys() <= {"frequency", "interval", "days", "until", "count"}:
        raise ValueError("Repetição desconhecida.")
    one, many = EVERY[rule["frequency"]]
    interval, days = rule.get("interval", 1), rule.get("days") or ()
    text = "\nRepete " + (one if interval == 1 else f"a cada {interval} {many}")
    if days:
        text += f" ({', '.join(SHORT_DAYS[day] for day in days)})"
    if rule.get("until") is not None:
        return text + f", até {_date(date.fromisoformat(rule['until']))}"
    if rule.get("count") is not None:
        return text + f", {rule['count']} vezes"
    return text + ", sem data para acabar"


def _update(a: Args, _: str | None) -> str:
    which = "a série inteira deste" if a.get("series") else "este"
    text = f"Posso alterar {which} compromisso?\n{_event(a)}"
    if a.get("new_title"):
        text += f"\nNovo título: {_line(a['new_title'])}"
    if a.get("new_start") or a.get("new_end"):
        text += f"\nNovo horário: {_slot(a['new_start'], a['new_end'])}"
    text += _repeats(a.get("recurrence"))
    if a.get("until"):
        text += f"\nÚltima data: {_date(date.fromisoformat(a['until']))}"
    return text


def _delete(a: Args, _: str | None) -> str:
    question = (
        "Posso excluir a série inteira deste compromisso? Todas as datas somem."
        if a.get("series")
        else "Posso excluir este compromisso?"
    )
    return f"{question}\n{_event(a)}"


def _instead(a: Args, target: str | None) -> str:
    if not a.get("replaces"):
        return ""
    old = f": {_line(target)}" if target else ", que já saiu"
    return f"\nNo lugar do #{a['replaces']}{old}"


def _remember(a: Args, target: str | None) -> str:
    about = "regra do NeoSon" if a.get("namespace") == "neoson" else "sobre você"
    sure = a.get("confidence", 1)
    return (
        f"Posso guardar isto na memória ({about}, {KINDS[a.get('kind') or 'fact']}"
        f"{'' if sure == 1 else f', confiança {sure}'})?\n"
        f"{_line(a['content'])}{_instead(a, target)}"
    )


def _mail(a: Args) -> str:
    return f"De: {_line(a['sender'])}\nAssunto: {_line(a['subject'])}"


# Argumentos obrigatórios, opcionais e o texto: a primeira linha é a pergunta.
LAYOUTS: dict[str, tuple[str, str, Callable[[Args, str | None], str]]] = {
    "calendar_create": (
        "title start end",
        "recurrence",
        lambda a, _: (
            f"Posso criar este compromisso?\n{_event(a)}{_repeats(a.get('recurrence'))}"
        ),
    ),
    "calendar_delete": ("event_id title start end", "series", _delete),
    "calendar_update": (
        "event_id title start end",
        "series new_title new_start new_end recurrence until",
        _update,
    ),
    "email_draft": (
        "recipient subject body",
        "",
        lambda a, _: (
            "Posso criar este rascunho? Ele não será enviado.\n"
            f"Para: {_line(a['recipient'])}\nAssunto: {_line(a['subject'])}\n"
            f"Texto: {a['body']}"
        ),
    ),
    "email_reply_draft": (
        "message_id subject sender body",
        "",
        lambda a, _: (
            "Posso criar este rascunho de resposta? Ele não será enviado.\n"
            f"{_mail(a)}\nResposta: {a['body']}"
        ),
    ),
    "email_flag": (
        "message_id subject sender flagged",
        "",
        lambda a, _: (
            ("Posso sinalizar" if a["flagged"] else "Posso deixar de sinalizar")
            + f" este e-mail?\n{_mail(a)}"
        ),
    ),
    "email_move": (
        "message_id subject sender folder",
        "",
        lambda a, _: (
            f"Posso mover este e-mail para a pasta {_line(a['folder'])}?\n{_mail(a)}"
        ),
    ),
    "memory_save": ("content", "namespace kind confidence replaces", _remember),
    "memory_forget": (
        "fact_id",
        "",
        lambda a, target: (
            f"Posso esquecer o fato #{a['fact_id']} da memória?\n"
            + (_line(target) if target else "Ele não está mais na memória.")
        ),
    ),
    "profile_save": (
        "section content",
        "replaces",
        lambda a, target: (
            f"Posso guardar isto no seu perfil ({_line(a['section'])})?\n"
            f"{_line(a['content'])}{_instead(a, target)}"
        ),
    ),
    "profile_forget": (
        "item_id",
        "",
        lambda a, target: (
            f"Posso apagar o item #{a['item_id']} do seu perfil?\n"
            + (_line(target) if target else "Ele não está mais no perfil.")
        ),
    ),
    "note_save": (
        "category title text topics",
        "day",
        lambda a, _: (
            f"Posso guardar esta nota em {_line(a['category'])}"
            + (f", dia {_date(date.fromisoformat(a['day']))}" if a.get("day") else "")
            + f"?\n{_line(a['title'])}\n"
            f"Assuntos: {', '.join(map(_line, a['topics']))}\n{a['text']}"
        ),
    ),
}


FLAGS = {"series", "flagged"}


def _expected(key: str, value: object) -> bool:
    """O servidor converte tipos ("false" vira False, 0 vira uma data): valor de outro
    tipo ou vazio faria a tela dizer uma coisa e a ação fazer outra."""
    if key in FLAGS:
        return type(value) is bool
    return value is None or (type(value) is not bool and bool(value))


def _friendly(action: ActionResponse, valid: str) -> str | None:
    required, optional, layout = LAYOUTS.get(action.tool, ("", "", None))
    keys, needed = action.arguments.keys(), set(required.split())
    if (
        layout is None
        or not needed <= keys <= needed | set(optional.split())
        or not all(_expected(k, v) for k, v in action.arguments.items())
    ):
        return None
    try:
        question, _, detail = layout(action.arguments, action.target).partition("\n")
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None  # valor fora do esperado: mostra cada argumento como veio
    # O texto livre fica por último, para não se passar pelo destino nem pelo prazo.
    target = (action.tool_description or "").partition("Destino: ")[2]
    where = f"Destino: {target}\n" if target else ""
    return f"{question}\n{where}{valid}\n\n{detail}"


def describe(action: ActionResponse) -> tuple[str, bool]:
    """Texto do painel e se ele cabe inteiro na tela (só então há botões)."""
    valid = f"Vale até {action.expires_at.astimezone():%H:%M}."
    values = [
        f"{key}: "
        + (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        for key, value in action.arguments.items()
    ]
    if action.target is not None:
        values.append(f"Texto atual: {action.target}")
    # A descrição é escrita para o modelo e pode ser longa: sai antes de perder os
    # botões; os argumentos, nunca.
    known = f": {action.tool_description or 'sem descrição disponível'}"
    texts = [
        "\n".join(
            [
                "O NeoSon pede sua aprovação para:",
                f"{action.tool}{description}",
                valid,
                "",
                *values,
            ]
        )
        for description in (known, "")
    ]
    if friendly := _friendly(action, valid):
        texts = [friendly]
    return next(((text, True) for text in map(visible, texts) if fits(text)), None) or (
        TOO_LONG,
        False,
    )

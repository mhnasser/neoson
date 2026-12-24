"""Navegador do sandbox (ADR-026).

Instalado em `/usr/local/lib/neoson-sandbox/browser.py`. Roda como `neoson-sandbox`,
dentro da unidade do wrapper, com o Chromium do sistema. A URL vem no argumento; o
pedido (`action`, `fields`, `submit`, `expect`, `screenshot`), como JSON na entrada. A
saída é um JSON com a URL final, o título, o texto da página, a impressão do formulário,
o destino, o que mais vai junto e, quando pedida, a captura em JPEG (base64).

Ações:
- `read` lê a página.
- `fill` confere o formulário **sem digitar nada**: impressão, destino, extras e
  captura. Nada do que o dono vai mandar chega à página antes do sim.
- `submit` confere a impressão antes de digitar, digita, confere que destino e método
  não mudaram e clica. Até a navegação aprovada, nenhum quadro ou pop-up navega para
  outro destino (o POST compara a URL inteira; o GET, sem a consulta, que é o próprio
  formulário).

O Chromium roda sem o sandbox próprio (precisa de namespaces, que a unidade proíbe);
quem isola é a unidade do systemd. Limite: JavaScript malicioso da própria página pode
mexer no DOM que este script lê; o dono vê a captura, o destino e os extras.
"""

import base64
import hashlib
import json
import os
import re
import sys
from typing import Any

from playwright.sync_api import (
    BrowserContext,
    Locator,
    Page,
    Route,
    sync_playwright,
)
from playwright.sync_api import TimeoutError as PlaywrightTimeout

CHROMIUM = os.environ.get("NEOSON_BROWSER", "/usr/bin/chromium")
TEXT_LIMIT = 40_000
LOAD_MS = 30_000
SETTLE_MS = 8_000
ELEMENT_MS = 10_000
TRUE = {"1", "true", "sim", "yes", "on", "x"}
# Lê o formulário pelos getters do protótipo, que um campo chamado "action" não
# sobrescreve. Vai para a impressão: destino, método, alvo e cada controle (valores dos
# visíveis; dos ocultos só nome e tipo, porque mudam a cada carga). `extras` lista o
# que vai junto sem ter sido pedido, para o dono ver.
FORM = """(b, selectors) => {
  const get = (cls, el, prop) => {
    const d = Object.getOwnPropertyDescriptor(cls.prototype, prop);
    return d && d.get ? d.get.call(el) : undefined;
  };
  const B = Object.getPrototypeOf(b).constructor, F = HTMLFormElement;
  const f = get(B, b, "form");
  const pick = (attr, prop) => b.hasAttribute(attr)
    ? get(B, b, prop)
    : (f ? get(F, f, prop.slice(4).toLowerCase()) : "");
  const ours = new Set(selectors.map(s => {
    try { return document.querySelector(s); } catch (e) { return null; }
  }));
  const controls = [], extras = [];
  for (const e of f ? Array.from(get(F, f, "elements")) : []) {
    const name = e.name || "", type = e.type || e.tagName.toLowerCase();
    if (ours.has(e) || e === b) { controls.push([name, type]); continue; }
    const value = type === "checkbox" || type === "radio"
      ? String(e.checked)
      : String(e.value ?? "");
    controls.push(type === "hidden" ? [name, type] : [name, type, value]);
    if (name && !["submit", "button", "reset", "image"].includes(type)) {
      extras.push([name, type, value]);
    }
  }
  return JSON.stringify({
    action: pick("formaction", "formAction"),
    method: pick("formmethod", "formMethod"),
    target: pick("formtarget", "formTarget"),
    controls,
    extras,
  });
}"""


def settle(page: Page) -> None:
    """Espera a rede acalmar, sem travar em páginas que nunca param."""
    try:
        page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
    except PlaywrightTimeout:
        pass


def element(page: Page, selector: str) -> Locator:
    return page.locator(selector).first


def inspect(
    page: Page, fields: list[dict[str, str]], submit: str
) -> tuple[str, dict[str, Any]]:
    """Impressão (antes de digitar) e a forma do formulário: destino, método, extras."""
    digest = hashlib.sha256(page.url.encode())
    for item in fields:
        html = element(page, item["selector"]).evaluate("e => e.outerHTML")
        digest.update(f"\0{item['selector']}\0{html}\0{item['value']}".encode())
    button = element(page, submit)
    form = button.evaluate(FORM, [f["selector"] for f in fields])
    digest.update(f"\0{submit}\0{button.evaluate('e => e.outerHTML')}\0{form}".encode())
    shape = json.loads(form)
    if not isinstance(shape.get("action"), str):
        raise ValueError("destino do formulário ilegível")
    return digest.hexdigest(), shape


def shown(shape: dict[str, Any]) -> list[str]:
    """Os extras como o dono vai ler; nada é cortado sem aviso."""
    items = shape["extras"]
    lines = [
        f"{name}={value[:80]}"
        + ("…" if len(value) > 80 else "")
        + (" (oculto)" if kind == "hidden" else "")
        for name, kind, value in items[:20]
    ]
    if len(items) > 20:
        lines.append(f"e mais {len(items) - 20} campos")
    return lines


def put(target: Locator, value: str) -> None:
    kind = target.evaluate("e => e.tagName.toLowerCase() + ':' + (e.type || '')")
    if kind.startswith("select"):
        target.select_option(value)
    elif kind in ("input:checkbox", "input:radio"):
        target.set_checked(value.strip().lower() in TRUE)
    else:
        target.fill(value)


class Guard:
    """Até o envio aprovado sair, nenhuma navegação vai para outro destino."""

    def __init__(
        self, context: BrowserContext, page: Page, shape: dict[str, Any]
    ) -> None:
        action, self.post = shape["action"], shape["method"].lower() == "post"
        # Sem alvo (ou `_self`), o envio navega o próprio quadro principal.
        self.frame = page.main_frame if shape["target"] in ("", "_self") else None
        self.target: str | None = None
        self.blocked = False
        self.clicked = False  # antes do clique, nenhuma navegação passa
        if action.startswith(("http://", "https://")):
            self.target = self._key(action)
            context.route(re.compile(".*"), self._check)

    def _key(self, url: str) -> str:
        url = url.split("#")[0]
        return url if self.post else url.split("?")[0]

    def _check(self, route: Route) -> None:
        request = route.request
        if self.target is not None and request.is_navigation_request():
            approved = (
                self.clicked
                and self._key(request.url) == self.target
                and (request.method == "POST") == self.post
                and (self.frame is None or request.frame == self.frame)
            )
            if not approved:
                self.blocked = True
                route.abort()
                return
            self.target = None  # só o envio aprovado desarma o guarda
        route.continue_()


def browse(url: str, request: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    action = request.get("action", "read")
    fields: list[dict[str, str]] = request.get("fields") or []
    submit: str = request.get("submit") or ""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=CHROMIUM,
            args=["--disable-dev-shm-usage", "--disable-gpu", "--no-first-run"],
        )
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            accept_downloads=False,
            locale="pt-BR",
            service_workers="block",
        )
        page = context.new_page()
        page.set_default_timeout(ELEMENT_MS)
        page.goto(url, wait_until="domcontentloaded", timeout=LOAD_MS)
        settle(page)
        result: dict[str, Any] = {}
        if action in ("fill", "submit"):
            print_, shape = inspect(page, fields, submit)
            result.update(
                fingerprint=print_,
                destination=shape["action"] or "definido pelo JavaScript da página",
                extras=shown(shape),
            )
            if action == "submit":
                if print_ != request.get("expect"):
                    return 3, {"error": "changed", **result}
                guard = Guard(context, page, shape)
                for item in fields:
                    put(element(page, item["selector"]), item["value"])
                _, after = inspect(page, fields, submit)
                # Digitar não pode mudar o destino nem o resto do formulário, nem os
                # ocultos: na mesma carga, eles não têm por que mudar.
                same = ("action", "method", "target", "controls", "extras")
                if [after[k] for k in same] != [shape[k] for k in same]:
                    return 3, {"error": "changed", **result}
                if guard.blocked:
                    return 4, {"error": "blocked", **result}
                guard.clicked = True
                element(page, submit).click()
                page.wait_for_timeout(1000)
                settle(page)
                if guard.blocked:
                    return 4, {"error": "blocked", **result}
        result.update(
            url=page.url,
            title=page.title(),
            text=page.inner_text("body")[:TEXT_LIMIT],
        )
        if action == "fill" or request.get("screenshot"):
            shot = page.screenshot(type="jpeg", quality=70)
            result["screenshot"] = base64.b64encode(shot).decode()
        browser.close()
        return 0, result


def main() -> int:
    try:
        code, result = browse(sys.argv[1], json.loads(sys.stdin.buffer.read() or b"{}"))
    except Exception as error:  # tudo volta ao gateway como erro legível
        code, result = 2, {"error": f"{type(error).__name__}: {error}"[:500]}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode())
    return code


if __name__ == "__main__":
    raise SystemExit(main())

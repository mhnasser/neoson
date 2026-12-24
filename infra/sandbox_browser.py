"""Navegador do sandbox (ADR-026).

Instalado em `/usr/local/lib/neoson-sandbox/browser.py`. Roda como `neoson-sandbox`,
dentro da unidade do wrapper, com o Chromium do sistema. A URL vem
no argumento; o pedido (`action`, `fields`, `submit`, `expect`, `screenshot`),
como JSON na entrada. A saída é um JSON com a URL final, o título, o texto da página, a
impressão do formulário e, quando pedida, a captura em JPEG (base64).

Ações: `read` lê; `fill` preenche sem enviar; `submit` preenche de novo, confere a
impressão aprovada pelo dono e só então clica no envio. Preencher acontece com a página
offline: nada do que é digitado sai antes do sim. O Chromium roda sem o sandbox próprio
(precisa de namespaces, que a unidade proíbe); quem isola é a unidade do systemd.
"""

import base64
import hashlib
import json
import os
import sys
from typing import Any

from playwright.sync_api import Locator, Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

CHROMIUM = os.environ.get("NEOSON_BROWSER", "/usr/bin/chromium")
TEXT_LIMIT = 40_000
LOAD_MS = 30_000
SETTLE_MS = 8_000
ELEMENT_MS = 10_000
TRUE = {"1", "true", "sim", "yes", "on", "x"}


def settle(page: Page) -> None:
    """Espera a rede acalmar, sem travar em páginas que nunca param."""
    try:
        page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
    except PlaywrightTimeout:
        pass


def element(page: Page, selector: str) -> Locator:
    return page.locator(selector).first


# Para onde o botão manda o formulário e quais controles vão junto (nomes e tipos,
# inclusive ocultos; os valores ocultos mudam a cada carga e ficam de fora).
FORM = """b => {
  const f = b.form;
  const pick = (attr, own, of) => b.getAttribute(attr) ? own : (f ? of : "");
  return JSON.stringify({
    action: pick("formaction", b.formAction, f && f.action),
    method: pick("formmethod", b.formMethod, f && f.method),
    target: pick("formtarget", b.formTarget, f && f.target),
    controls: f
      ? Array.from(f.elements).map(e => [e.name || "", e.type || e.tagName])
      : [],
  });
}"""


def fingerprint(
    page: Page, fields: list[dict[str, str]], submit: str
) -> tuple[str, str]:
    """URL, HTML e valores dos campos, e o destino e os controles do formulário."""
    digest = hashlib.sha256(page.url.encode())
    for item in fields:
        html = element(page, item["selector"]).evaluate("e => e.outerHTML")
        digest.update(f"\0{item['selector']}\0{html}\0{item['value']}".encode())
    button = element(page, submit)
    form = button.evaluate(FORM)
    digest.update(f"\0{submit}\0{button.evaluate('e => e.outerHTML')}\0{form}".encode())
    destination = json.loads(form)["action"] or "definido pelo JavaScript da página"
    return digest.hexdigest(), destination


def put(target: Locator, value: str) -> None:
    kind = target.evaluate("e => e.tagName.toLowerCase() + ':' + (e.type || '')")
    if kind.startswith("select"):
        target.select_option(value)
    elif kind in ("input:checkbox", "input:radio"):
        target.set_checked(value.strip().lower() in TRUE)
    else:
        target.fill(value)


def browse(url: str, request: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    action = request.get("action", "read")
    fields: list[dict[str, str]] = request.get("fields") or []
    submit: str = request.get("submit") or ""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=CHROMIUM,
            args=["--disable-dev-shm-usage", "--disable-gpu", "--no-first-run"],
        )
        page = browser.new_page(
            viewport={"width": 1280, "height": 900},
            accept_downloads=False,
            locale="pt-BR",
        )
        page.set_default_timeout(ELEMENT_MS)
        page.goto(url, wait_until="domcontentloaded", timeout=LOAD_MS)
        settle(page)
        result: dict[str, Any] = {}
        if action in ("fill", "submit"):
            page.context.set_offline(True)
            for item in fields:
                put(element(page, item["selector"]), item["value"])
            result["fingerprint"], result["destination"] = fingerprint(
                page, fields, submit
            )
            if action == "submit":
                if result["fingerprint"] != request.get("expect"):
                    return 3, {"error": "changed", **result}
                page.context.set_offline(False)
                element(page, submit).click()
                page.wait_for_timeout(1000)
                settle(page)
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

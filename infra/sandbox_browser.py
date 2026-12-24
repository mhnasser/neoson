"""Navegador do sandbox (ADR-026).

Instalado em `/usr/local/lib/neoson-sandbox/browser.py`. Roda como `neoson-sandbox`,
dentro da unidade do wrapper, com o Chromium do sistema. A URL vem
no argumento; o pedido (`action`, `fields`, `submit`, `expect`, `screenshot`),
como JSON na entrada. A saída é um JSON com a URL final, o título, o texto da página, a
impressão do formulário e, quando pedida, a captura em JPEG (base64).

Ações: `read` lê; `fill` preenche sem enviar; `submit` preenche de novo, confere a
impressão aprovada pelo dono e só então clica no envio.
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


def fingerprint(page: Page, fields: list[dict[str, str]], submit: str) -> str:
    """URL, estrutura dos campos e do botão (antes de preencher) e os valores."""
    digest = hashlib.sha256(page.url.encode())
    for selector, value in [(f["selector"], f["value"]) for f in fields] + [
        (submit, "")
    ]:
        html = element(page, selector).evaluate("e => e.outerHTML")
        digest.update(f"\0{selector}\0{html}\0{value}".encode())
    return digest.hexdigest()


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
            result["fingerprint"] = fingerprint(page, fields, submit)
            if action == "submit" and result["fingerprint"] != request.get("expect"):
                return 3, {"error": "changed", **result}
            for item in fields:
                put(element(page, item["selector"]), item["value"])
            if action == "submit":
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

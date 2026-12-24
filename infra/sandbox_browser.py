"""Navegador do sandbox (ADR-026).

Instalado em `/usr/local/lib/neoson-sandbox/browser.py`. Roda como `neoson-sandbox`,
dentro da unidade do wrapper, com o Chromium do sistema. A URL vem no argumento; o
pedido (`action`, `fields`, `submit`, `expect`, `screenshot`), como JSON na entrada. A
saída é um JSON com a URL final, o título, o texto da página, a impressão do formulário,
o destino, o que mais vai junto e, quando pedida, a captura em JPEG (base64).

Ações: `read` lê; `fill` preenche sem enviar; `submit` preenche de novo, confere a
impressão aprovada pelo dono e só então clica no envio, sem deixar a página navegar para
outro destino. Preencher acontece offline (rede emulada, WebSockets fechados e sem
WebRTC): nada do que é digitado sai antes do sim. O Chromium roda sem o sandbox próprio
(precisa de namespaces, que a unidade proíbe); quem isola é a unidade do systemd.

Limite: JavaScript malicioso da própria página pode mexer no DOM que este script lê. O
dono vê a captura, o destino e os campos extras antes de aprovar.
"""

import base64
import hashlib
import json
import os
import re
import sys
from typing import Any

from playwright.sync_api import Locator, Page, Route, WebSocketRoute, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

CHROMIUM = os.environ.get("NEOSON_BROWSER", "/usr/bin/chromium")
TEXT_LIMIT = 40_000
LOAD_MS = 30_000
SETTLE_MS = 8_000
ELEMENT_MS = 10_000
TRUE = {"1", "true", "sim", "yes", "on", "x"}
NO_RTC = (
    "for (const k of ['RTCPeerConnection', 'webkitRTCPeerConnection']) "
    "delete window[k];"
)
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


def fingerprint(
    page: Page, fields: list[dict[str, str]], submit: str
) -> tuple[str, str, list[str]]:
    """Impressão, destino e o que mais vai junto no envio."""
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
    destination = shape["action"] or "definido pelo JavaScript da página"
    extras = [
        f"{name}={value[:80]}" + (" (oculto)" if kind == "hidden" else "")
        for name, kind, value in shape["extras"][:20]
    ]
    return digest.hexdigest(), destination, extras


def put(target: Locator, value: str) -> None:
    kind = target.evaluate("e => e.tagName.toLowerCase() + ':' + (e.type || '')")
    if kind.startswith("select"):
        target.select_option(value)
    elif kind in ("input:checkbox", "input:radio"):
        target.set_checked(value.strip().lower() in TRUE)
    else:
        target.fill(value)


def bare(url: str) -> str:
    return url.split("#")[0].split("?")[0]


class Network:
    """Corta e devolve a rede: emulação offline, WebSockets e navegação aprovada."""

    def __init__(self, page: Page) -> None:
        self.page, self.offline = page, False
        self.sockets: list[WebSocketRoute] = []
        self.allowed: str | None = None
        self.blocked = False
        page.context.route_web_socket(re.compile(".*"), self._socket)

    def _socket(self, socket: WebSocketRoute) -> None:
        if self.offline:
            socket.close()
            return
        self.sockets += [socket, socket.connect_to_server()]

    def cut(self) -> None:
        self.offline = True
        self.page.context.set_offline(True)
        for socket in self.sockets:
            socket.close()

    def release_to(self, destination: str) -> None:
        """Volta a rede, mas a primeira navegação só pode ir ao destino aprovado."""
        if destination.startswith(("http://", "https://")):
            self.allowed = bare(destination)
            self.page.route(re.compile(".*"), self._guard)
        self.offline = False
        self.page.context.set_offline(False)

    def _guard(self, route: Route) -> None:
        request = route.request
        if (
            self.allowed is not None
            and request.is_navigation_request()
            and request.frame == self.page.main_frame
        ):
            if bare(request.url) != self.allowed:
                self.blocked = True
                route.abort()
                return
            self.allowed = None  # depois do envio, o resto segue normal
        route.continue_()


def browse(url: str, request: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    action = request.get("action", "read")
    fields: list[dict[str, str]] = request.get("fields") or []
    submit: str = request.get("submit") or ""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=CHROMIUM,
            args=[
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--no-first-run",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        )
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            accept_downloads=False,
            locale="pt-BR",
        )
        context.add_init_script(NO_RTC)
        page = context.new_page()
        network = Network(page)
        page.set_default_timeout(ELEMENT_MS)
        page.goto(url, wait_until="domcontentloaded", timeout=LOAD_MS)
        settle(page)
        result: dict[str, Any] = {}
        if action in ("fill", "submit"):
            network.cut()
            for item in fields:
                put(element(page, item["selector"]), item["value"])
            print_, destination, extras = fingerprint(page, fields, submit)
            result.update(fingerprint=print_, destination=destination, extras=extras)
            if action == "submit":
                if print_ != request.get("expect"):
                    return 3, {"error": "changed", **result}
                network.release_to(destination)
                element(page, submit).click()
                page.wait_for_timeout(1000)
                settle(page)
                if network.blocked:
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

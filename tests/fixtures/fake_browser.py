"""Navegador falso: o mesmo protocolo do `infra/sandbox_browser.py`, sem Chromium.

A impressão depende da URL e dos campos; uma URL com "mudou" muda a página entre o
preenchimento e o envio, uma com "desvio" tenta mandar o formulário a outro destino, e
uma com "erro" falha como o Playwright.
"""

import base64
import hashlib
import json
import sys

JPEG = b"\xff\xd8\xff\xe0captura-falsa"


def main() -> int:
    url, request = sys.argv[1], json.loads(sys.stdin.buffer.read() or b"{}")
    if "erro" in url:
        sys.stdout.write(json.dumps({"error": "TimeoutError: seletor ausente"}))
        return 2
    action = request.get("action", "read")
    page: dict[str, object] = {
        "url": url,
        "title": "Página de teste",
        "text": f"Conteúdo de {url}",
    }
    if action in ("fill", "submit"):
        page["fingerprint"] = hashlib.sha256(
            json.dumps([url, request["fields"], request["submit"]]).encode()
        ).hexdigest()
        page["destination"] = url + "/enviado"
        page["extras"] = ["token=abc (oculto)", "news=true"]
        if action == "submit":
            if "mudou" in url or page["fingerprint"] != request.get("expect"):
                sys.stdout.write(json.dumps({"error": "changed", **page}))
                return 3
            if "desvio" in url:
                sys.stdout.write(json.dumps({"error": "blocked", **page}))
                return 4
            page["text"] = "Mensagem recebida."
    if action == "fill" or request.get("screenshot"):
        page["screenshot"] = base64.b64encode(JPEG).decode()
    sys.stdout.write(json.dumps(page))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

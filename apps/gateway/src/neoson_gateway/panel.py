"""Painel web local: arquivos estáticos; os dados vêm da API com o token do dono."""

from importlib.resources import files

from fastapi import APIRouter, HTTPException, Response

FILES = {
    "index.html": "text/html; charset=utf-8",
    "panel.js": "text/javascript; charset=utf-8",
    "panel.css": "text/css; charset=utf-8",
}
# Nada inline nem de fora: texto vindo de e-mails ou páginas nunca vira script.
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'none';"
    " form-action 'none'; frame-ancestors app://obsidian.md",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def panel_router() -> APIRouter:
    router = APIRouter(include_in_schema=False)
    folder = files("neoson_gateway") / "panel"

    def serve(name: str) -> Response:
        if name not in FILES:
            raise HTTPException(404, "Arquivo não encontrado.")
        return Response(
            (folder / name).read_bytes(), media_type=FILES[name], headers=HEADERS
        )

    @router.get("/painel")
    async def page() -> Response:
        return serve("index.html")

    @router.get("/painel/{name}")
    async def asset(name: str) -> Response:
        return serve(name)

    return router

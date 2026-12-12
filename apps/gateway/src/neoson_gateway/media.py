"""API autenticada para transportar ativos entre a ponte, gateway e worker."""

import re
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response

from neoson_contracts.api.v1.media import MediaAssetResponse
from neoson_core.media.assets import MediaAsset, MediaAssetStore, MediaRejected

AssetId = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
_MIME = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)


async def _bytes(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise HTTPException(413, "Mídia acima do limite.")
        data.extend(chunk)
    return bytes(data)


def media_router(
    store: MediaAssetStore,
    auth: Callable[..., Awaitable[None]],
) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/media", tags=["media"], dependencies=[Depends(auth)]
    )

    @router.post("/assets", response_model=MediaAssetResponse, status_code=201)
    async def upload(request: Request) -> MediaAssetResponse:
        mime_type = request.headers.get(
            "x-neoson-mime", request.headers.get("content-type", "")
        )
        file_name = request.headers.get("x-neoson-name", "media")
        source = request.headers.get("x-neoson-source", "whatsapp")
        if not _MIME.fullmatch(mime_type) or source not in {
            "whatsapp",
            "generated",
            "edited",
        }:
            raise HTTPException(422, "Metadados de mídia inválidos.")
        try:
            asset = store.save(
                await _bytes(request, store.max_bytes),
                mime_type=mime_type,
                file_name=file_name,
                source=source,
            )
        except MediaRejected as error:
            raise HTTPException(422, str(error)) from None
        return _response(asset)

    @router.get("/assets/{asset_id}")
    async def download(asset_id: AssetId) -> Response:
        asset = store.get(asset_id)
        if asset is None:
            raise HTTPException(404, "Ativo não encontrado.")
        try:
            data = store.read(asset_id)
        except MediaRejected as error:
            raise HTTPException(410, str(error)) from None
        return Response(
            data,
            media_type=asset.mime_type,
            headers={
                "Cache-Control": "no-store",
                "X-Neoson-Media-Kind": asset.kind,
                "X-Neoson-Media-Name": asset.file_name,
            },
        )

    return router


def _response(asset: MediaAsset) -> MediaAssetResponse:
    # A função aceita o dataclass sem expor o pacote de domínio nos contratos.
    return MediaAssetResponse(
        id=asset.id,
        sha256=asset.sha256,
        mime_type=asset.mime_type,
        file_name=asset.file_name,
        kind=asset.kind,
        size_bytes=asset.size_bytes,
    )

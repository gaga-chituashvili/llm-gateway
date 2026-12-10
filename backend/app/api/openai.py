"""The public, OpenAI-compatible part of the gateway."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.auth import require_api_key
from app.errors import GatewayError
from app.models import ApiKey
from app.schemas import ChatCompletionRequest

router = APIRouter(prefix="/v1", tags=["openai"])


@router.post("/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest, request: Request, key: ApiKey = Depends(require_api_key)
):
    gateway = request.app.state.router

    if body.stream:
        result = await gateway.stream(body, key.id)
        headers = result.headers() | {
            "Cache-Control": "no-cache",
            # nginx and some proxies buffer responses unless told not to
            "X-Accel-Buffering": "no",
        }
        return StreamingResponse(result.body, media_type="text/event-stream", headers=headers)

    result = await gateway.complete(body, key.id)
    return JSONResponse(result.body, headers=result.headers() | {"X-Gateway-Cost": format(result.cost, "f")})


@router.get("/models")
async def list_models(request: Request, _: ApiKey = Depends(require_api_key)):
    catalog = request.app.state.catalog
    created = request.app.state.started_at
    return {
        "object": "list",
        "data": [
            {"id": alias, "object": "model", "created": created, "owned_by": "gateway"}
            for alias in catalog.aliases
        ],
    }


@router.get("/models/{alias}")
async def get_model(alias: str, request: Request, _: ApiKey = Depends(require_api_key)):
    if alias not in request.app.state.catalog.aliases:
        raise GatewayError(404, f"The model '{alias}' does not exist.", code="model_not_found", param="model")
    return {"id": alias, "object": "model", "created": request.app.state.started_at, "owned_by": "gateway"}


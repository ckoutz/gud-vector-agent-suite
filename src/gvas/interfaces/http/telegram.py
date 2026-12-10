from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from gvas.infrastructure.telegram.ingress import (
    SECRET_HEADER,
    TelegramIngress,
    TelegramPayloadError,
    TelegramSecretError,
)


def create_telegram_router(
    ingress: TelegramIngress, *, path: str = "/telegram/webhook"
) -> APIRouter:
    """The pilot bot's webhook: verify the secret, persist, acknowledge."""

    router = APIRouter()

    @router.post(path)
    async def telegram_webhook(request: Request) -> JSONResponse:
        secret = request.headers.get(SECRET_HEADER)
        try:
            # The secret is checked before the body is read.
            ingress.verify(secret)
            outcome = await ingress.handle(body=await request.body(), secret=secret)
        except TelegramSecretError:
            return JSONResponse({"status": "invalid_secret"}, status_code=401)
        except TelegramPayloadError:
            return JSONResponse({"status": "invalid_payload"}, status_code=400)
        return JSONResponse({"status": outcome.result.value}, status_code=200)

    return router

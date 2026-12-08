"""GitHub webhook. Its content is not used: it only wakes the engine, which asks GitHub."""

import hashlib
import hmac

from fastapi import APIRouter, Request

from board.core import config
from board.core.errors import ApiError

router = APIRouter()


@router.post("/webhooks/github", status_code=202)
async def github_webhook(request: Request):
    if config.WEBHOOK_SECRET is None:
        raise ApiError(404, "NO_WEBHOOK", "MAO_GITHUB_WEBHOOK_SECRET is not set")
    digest = hmac.new(config.WEBHOOK_SECRET.encode(), digestmod=hashlib.sha256)
    async for chunk in request.stream():  # hashed as it comes, never kept in memory
        digest.update(chunk)
    given = request.headers.get("x-hub-signature-256", "")
    if not hmac.compare_digest(given.encode(), f"sha256={digest.hexdigest()}".encode()):
        raise ApiError(401, "BAD_SIGNATURE", "invalid signature")
    request.app.state.worker.wake()
    return {"ok": True}

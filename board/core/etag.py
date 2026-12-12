"""Strong ETags made by hashing the response body; `If-None-Match` on GET and `If-Match` on PATCH.

Both headers are compared ignoring a `W/` prefix on the client's tags: proxies such as Cloudflare hand clients
`W/"<hash>"` for the strong tag sent here, and since the tag hashes the whole body, a weak match is an exact one."""

import hashlib

from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from board.core.errors import ApiError


def of_body(body: bytes) -> str:
    return f'"{hashlib.sha256(body).hexdigest()}"'


def of(content) -> str:
    """The ETag of the JSON response FastAPI would make of `content`."""
    return of_body(JSONResponse(jsonable_encoder(content)).body)


def _tags(header: str) -> list[str]:
    """The tags of a header, each without a `W/` prefix."""
    return [tag.strip().removeprefix("W/") for tag in header.split(",") if tag.strip()]


def none_match(header: str | None, etag: str) -> bool:
    """False when `If-None-Match` names `etag` or is `*`."""
    if header is None:
        return True
    return not any(tag in ("*", etag) for tag in _tags(header))


def check_match(if_match: str | None, content) -> None:
    """Refuse (412) unless `If-Match` is absent, `*`, or names the current ETag of `content`."""
    if if_match is None:
        return
    current = of(content)
    if not any(tag in ("*", current) for tag in _tags(if_match)):
        raise ApiError(412, "PRECONDITION_FAILED", f"If-Match {if_match} does not match the current ETag {current}")


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def _etag(request: Request, call_next):
        response = await call_next(request)
        if request.method != "GET":
            return response
        body = b"".join([chunk async for chunk in response.body_iterator])
        etag = of_body(body)
        headers = {k: v for k, v in response.headers.items() if k != "content-length"}
        headers["etag"] = etag
        if response.status_code == 200 and not none_match(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers={"etag": etag})
        return Response(body, status_code=response.status_code, headers=headers, media_type=response.media_type)

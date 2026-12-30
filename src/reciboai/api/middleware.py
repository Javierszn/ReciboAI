import logging
from time import perf_counter
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from reciboai.api.problems import problem
from reciboai.infrastructure.storage import MAX_FILE_BYTES

logger = logging.getLogger(__name__)


class RequestMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        request = Request(scope)
        path = request.url.path
        method = request.method
        status = 500

        async def send_response(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers.setdefault("X-Frame-Options", "DENY")
                if not path.startswith("/static/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        try:
            if method in {"POST", "PATCH"} and path.startswith("/api/"):
                headers = Headers(scope=scope)
                origin = headers.get("origin")
                expected_origin = f"{request.url.scheme}://{request.url.netloc}"
                if headers.get("sec-fetch-site") == "cross-site" or (
                    origin and origin != expected_origin
                ):
                    response = problem(
                        request, 403, "Abre el panel desde el mismo origen de ReciboAI."
                    )
                    await response(scope, receive, send_response)
                    return
                limit = (MAX_FILE_BYTES + 64 * 1024) if method == "POST" else 64 * 1024
                length = headers.get("content-length", "")
                if length and (not length.isascii() or not length.isdecimal() or len(length) > 12):
                    response = problem(request, 400, "Content-Length inválido.")
                    await response(scope, receive, send_response)
                    return
                body = bytearray()
                too_large = bool(length and int(length) > limit)
                while not too_large:
                    chunk = await receive()
                    if chunk["type"] == "http.disconnect":
                        status = 499
                        return
                    if len(body) + len(chunk.get("body", b"")) > limit:
                        too_large = True
                        break
                    body.extend(chunk.get("body", b""))
                    if not chunk.get("more_body", False):
                        break
                if too_large:
                    detail = (
                        "El archivo debe pesar como máximo 8 MB."
                        if method == "POST"
                        else "La solicitud supera 64 KiB."
                    )
                    response = problem(request, 413, detail, code="body-too-large")
                    await response(scope, receive, send_response)
                    return

                pending_body: bytes | None = bytes(body)
                del body

                async def bounded_receive() -> Message:
                    nonlocal pending_body
                    if pending_body is not None:
                        message = {
                            "type": "http.request",
                            "body": pending_body,
                            "more_body": False,
                        }
                        pending_body = None
                        return message
                    return await receive()

                await self.app(scope, bounded_receive, send_response)
            else:
                await self.app(scope, receive, send_response)
        finally:
            route = getattr(scope.get("route"), "path", None)
            logger.info(
                "http_request",
                extra={
                    "request_id": request_id,
                    "method": method,
                    "route": route,
                    "status": status,
                    "duration_ms": round((perf_counter() - started) * 1000, 2),
                },
            )

import asyncio
import logging
from base64 import b64encode
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from datetime import date
from html import escape
from pathlib import Path
from secrets import compare_digest
from typing import Annotated, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from telegram.error import TelegramError

from reciboai.api.middleware import RequestMiddleware
from reciboai.api.problems import documented_problems, problem
from reciboai.application.dto import (
    IntegrationStatus,
    ReceiptFilters,
    ReceiptPage,
    ReceiptPatch,
    ReceiptPreview,
    ReceiptResponse,
    ReceiptSummary,
)
from reciboai.application.errors import (
    DuplicateReceipt,
    InvalidDateRange,
    PreviewUnavailable,
    ReceiptError,
)
from reciboai.application.service import ReceiptService
from reciboai.config import Settings
from reciboai.domain.receipts import Category, ReceiptSource, ReceiptStatus
from reciboai.infrastructure.cfdi import read_cfdi
from reciboai.infrastructure.database import SQLiteRepository
from reciboai.infrastructure.exports import SpreadsheetExporter
from reciboai.infrastructure.extractors import (
    DemoReceiptExtractor,
    DocumentReceiptExtractor,
    GeminiReceiptExtractor,
)
from reciboai.infrastructure.pdf_preview import pdf_page_count, render_pdf_page
from reciboai.infrastructure.storage import MAX_FILE_BYTES, LocalFileStorage
from reciboai.infrastructure.telegram import TelegramBotRunner
from reciboai.infrastructure.webhooks import HttpWebhookNotifier, deliver_webhooks

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
RASTER_MIMES = {"image/jpeg", "image/png"}
FRAME_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'self'; sandbox",
    "X-Frame-Options": "SAMEORIGIN",
}


def receipt_service(request: Request) -> ReceiptService:
    return cast(ReceiptService, request.app.state.receipts)


def receipt_filters(
    q: Annotated[str, Query(max_length=254)] = "",
    from_date: Annotated[date | None, Query(alias="from")] = None,
    to_date: Annotated[date | None, Query(alias="to")] = None,
    category: Category | None = None,
) -> ReceiptFilters:
    if from_date is not None and to_date is not None and from_date > to_date:
        raise InvalidDateRange("La fecha inicial debe ser anterior o igual a la fecha final.")
    return ReceiptFilters(q.strip(), from_date, to_date, category)


def pdf_frame(body: str, *, enlarged: bool = False, status: int = 200) -> HTMLResponse:
    image_style = (
        "min-width: max(100vw, 800px);" if enlarged else "max-width: 100%; max-height: 100vh;"
    )
    return HTMLResponse(
        '<!doctype html><html lang="es"><meta charset="utf-8"><title>Vista previa del PDF</title>'
        "<style>body{margin:0;background:#ebebdf;color:#20352b;display:grid;place-items:start center;"
        "font:14px system-ui}img{display:block;width:auto;height:auto;"
        f"{image_style}"
        "}p{padding:24px;margin:0}</style>" + body + "</html>",
        status_code=status,
        headers=FRAME_HEADERS,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            config.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            storage = LocalFileStorage(config.data_dir / "files")
            repository = SQLiteRepository(config.data_dir / "reciboai.db")
            stack.callback(repository.close)
            await run_in_threadpool(repository.initialize)
            client = await stack.enter_async_context(httpx.AsyncClient(follow_redirects=False))
            timezone = ZoneInfo(config.timezone)
            key = config.gemini_api_key.get_secret_value().strip() if config.gemini_api_key else ""
            gemini = GeminiReceiptExtractor(client, key, config.gemini_model) if key else None
            extractor = DocumentReceiptExtractor(DemoReceiptExtractor(timezone), gemini)
            service = ReceiptService(
                repository,
                storage,
                extractor,
                SpreadsheetExporter(),
                min_confidence=config.min_confidence,
                timezone=timezone,
                enqueue_webhook=config.webhook_url is not None,
            )
            app.state.receipts = service
            app.state.repository = repository
            app.state.telegram_runner = None
            app.state.webhook_task = None
            if config.telegram_bot_token and (
                token := config.telegram_bot_token.get_secret_value().strip()
            ):
                try:
                    runner = TelegramBotRunner(token, config.telegram_allowed_chat_ids, service)
                    await stack.enter_async_context(runner.polling())
                    app.state.telegram_runner = runner
                except TelegramError as exc:
                    logger.warning(
                        "No se pudo iniciar el bot de Telegram",
                        extra={"error_type": type(exc).__name__},
                    )
            async with asyncio.TaskGroup() as tasks:
                stop = asyncio.Event()
                if config.webhook_url is not None:
                    secret = (
                        config.webhook_secret.get_secret_value() if config.webhook_secret else None
                    )
                    notifier = HttpWebhookNotifier(client, str(config.webhook_url), secret)
                    app.state.webhook_task = tasks.create_task(
                        deliver_webhooks(repository, notifier, stop)
                    )
                logger.info("reciboai_started", extra={"mode": service.mode.value})
                try:
                    yield
                finally:
                    stop.set()

    app = FastAPI(title="ReciboAI", version="1.0.0", lifespan=lifespan)
    app.add_middleware(RequestMiddleware)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.exception_handler(ReceiptError)
    async def receipt_error(request: Request, exc: ReceiptError) -> JSONResponse:
        duplicate = exc if isinstance(exc, DuplicateReceipt) else None
        return problem(
            request,
            exc.status,
            str(exc),
            title=exc.title,
            code=exc.code,
            existing_receipt_id=str(duplicate.existing_receipt_id) if duplicate else None,
            duplicate_by=duplicate.duplicate_by if duplicate else None,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"field": ".".join(map(str, error["loc"])), "message": error["msg"]}
            for error in exc.errors()
        ]
        return problem(
            request, 422, "Revisa los campos de la solicitud.", code="validation", errors=errors
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code < 400:
            return await http_exception_handler(request, cast(HTTPException, exc))
        return problem(request, exc.status_code, str(exc.detail), headers=exc.headers)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "")
        logger.error(
            "unexpected_error", extra={"request_id": request_id, "error_type": type(exc).__name__}
        )
        return problem(
            request,
            500,
            "Ocurrió un error interno. Consulta el identificador de solicitud.",
            headers={
                "X-Request-ID": request_id,
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    basic = HTTPBasic(auto_error=False)

    def authorize(credentials: Annotated[HTTPBasicCredentials | None, Depends(basic)]) -> None:
        if not config.web_password or not config.web_password.get_secret_value():
            return
        if credentials is not None:
            user_ok = compare_digest(credentials.username.encode(), config.web_username.encode())
            password_ok = compare_digest(
                credentials.password.encode(), config.web_password.get_secret_value().encode()
            )
            if user_ok and password_ok:
                return
        raise HTTPException(
            401,
            "Indica las credenciales del panel.",
            headers={"WWW-Authenticate": 'Basic realm="ReciboAI"'},
        )

    protected = [Depends(authorize)] if config.web_password else []
    api = APIRouter(prefix="/api/receipts", tags=["Comprobantes"], dependencies=protected)

    @app.get("/", include_in_schema=False, dependencies=protected)
    def panel() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "index.html",
            headers={
                "Content-Security-Policy": "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            },
        )

    @app.get("/health", tags=["Operación"], responses=documented_problems(503))
    def health(request: Request) -> Response:
        repository = cast(SQLiteRepository, request.app.state.repository)
        try:
            repository.ping()
        except SQLAlchemyError:
            return problem(
                request, 503, "No se pudo consultar SQLite.", code="database-unavailable"
            )
        return JSONResponse(
            {"status": "ok", "extraction_mode": receipt_service(request).mode.value}
        )

    @app.get(
        "/api/integrations",
        tags=["Operación"],
        dependencies=protected,
        responses=documented_problems(401),
    )
    def integrations(request: Request) -> IntegrationStatus:
        bot = cast(TelegramBotRunner | None, request.app.state.telegram_runner)
        webhook = cast(asyncio.Task[None] | None, request.app.state.webhook_task)
        return IntegrationStatus(
            extraction_mode=receipt_service(request).mode,
            min_confidence=receipt_service(request).min_confidence,
            telegram_active=bot is not None and bot.running,
            webhook_active=webhook is not None and not webhook.done(),
        )

    @api.post(
        "/extract",
        status_code=201,
        responses=documented_problems(400, 401, 403, 409, 413, 415, 422, 502, 503),
    )
    async def extract(request: Request, file: Annotated[UploadFile, File()]) -> ReceiptResponse:
        content = await file.read(MAX_FILE_BYTES + 1)
        receipt = await receipt_service(request).extract(
            file.filename or "comprobante", content, ReceiptSource.WEB
        )
        return ReceiptResponse.from_receipt(receipt)

    @api.get("", responses=documented_problems(401, 422))
    def list_receipts(
        request: Request,
        filters: Annotated[ReceiptFilters, Depends(receipt_filters)],
        status: ReceiptStatus | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
    ) -> ReceiptPage:
        return receipt_service(request).page(replace(filters, status=status), limit, offset)

    @api.get("/summary", responses=documented_problems(401, 422))
    def summary(
        request: Request,
        filters: Annotated[ReceiptFilters, Depends(receipt_filters)],
        status: ReceiptStatus | None = None,
    ) -> ReceiptSummary:
        return receipt_service(request).summary(replace(filters, status=status))

    @api.get(
        "/export",
        response_class=Response,
        responses={
            **documented_problems(401, 422),
            200: {"content": {XLSX_MIME: {}, "text/csv": {}}},
        },
    )
    def export(
        request: Request,
        filters: Annotated[ReceiptFilters, Depends(receipt_filters)],
        format: Literal["xlsx", "csv"] = "xlsx",
    ) -> Response:
        return Response(
            receipt_service(request).export(format, filters),
            media_type=XLSX_MIME if format == "xlsx" else "text/csv",
            headers={"Content-Disposition": f'attachment; filename="reciboai.{format}"'},
        )

    @api.get("/{receipt_id}", responses=documented_problems(401, 404, 422))
    def get_receipt(request: Request, receipt_id: UUID) -> ReceiptResponse:
        return ReceiptResponse.from_receipt(receipt_service(request).get(receipt_id))

    @api.patch("/{receipt_id}", responses=documented_problems(401, 403, 404, 409, 413, 422))
    def patch_receipt(request: Request, receipt_id: UUID, patch: ReceiptPatch) -> ReceiptResponse:
        return ReceiptResponse.from_receipt(receipt_service(request).patch(receipt_id, patch))

    @api.get("/{receipt_id}/preview", responses=documented_problems(401, 404, 422))
    def preview(request: Request, receipt_id: UUID) -> ReceiptPreview:
        receipt, path = receipt_service(request).original(receipt_id)
        if receipt.media_type == "application/xml":
            return ReceiptPreview(
                media_type=receipt.media_type, fiscal=read_cfdi(path.read_bytes())
            )
        if receipt.media_type == "application/pdf":
            return ReceiptPreview(media_type=receipt.media_type, page_count=pdf_page_count(path))
        return ReceiptPreview(media_type=receipt.media_type)

    @api.get(
        "/{receipt_id}/preview/image",
        response_class=FileResponse,
        responses=documented_problems(401, 404, 422),
    )
    def preview_image(request: Request, receipt_id: UUID) -> FileResponse:
        receipt, path = receipt_service(request).original(receipt_id)
        if receipt.media_type not in RASTER_MIMES:
            raise PreviewUnavailable("Solo se pueden mostrar imágenes JPG y PNG en esta ruta.")
        return FileResponse(path, media_type=receipt.media_type)

    @api.get(
        "/{receipt_id}/preview/pdf",
        response_class=HTMLResponse,
        responses=documented_problems(401, 404, 422),
    )
    def preview_pdf(
        request: Request,
        receipt_id: UUID,
        page: Annotated[int, Query(ge=1)] = 1,
        zoom: bool = False,
    ) -> HTMLResponse:
        receipt, path = receipt_service(request).original(receipt_id)
        if receipt.media_type != "application/pdf":
            raise PreviewUnavailable("Este comprobante no es un PDF.")
        try:
            encoded = b64encode(render_pdf_page(path, page)).decode("ascii")
        except PreviewUnavailable as exc:
            return pdf_frame(f"<p>{escape(str(exc))} Puedes descargar el original.</p>", status=422)
        return pdf_frame(
            f'<img alt="Página {page} del PDF" src="data:image/png;base64,{encoded}">',
            enlarged=zoom,
        )

    @api.get(
        "/{receipt_id}/file",
        response_class=FileResponse,
        responses={
            **documented_problems(401, 404, 422),
            200: {
                "content": {
                    "image/jpeg": {},
                    "image/png": {},
                    "application/pdf": {},
                    "application/xml": {},
                }
            },
        },
    )
    def original(request: Request, receipt_id: UUID) -> FileResponse:
        receipt, path = receipt_service(request).original(receipt_id)
        return FileResponse(path, filename=receipt.file_name, media_type=receipt.media_type)

    app.include_router(api)
    return app


app = create_app()

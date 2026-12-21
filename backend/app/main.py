import logging
from pathlib import Path
from typing import Literal

import psycopg
from fastapi import FastAPI, Request, Response, status
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.comparison import router as comparison_router
from app.database import check_database
from app.datasets import router
from app.imports import LIMIT, MAX_BYTES
from app.snapshot_actions import router as actions_router
from app.versions import router as versions_router

logger = logging.getLogger("uvicorn.error")

app = FastAPI(
    title="AuVer API",
    description="Audit & Version — Snapshot, Delta и Hybrid, сравнение, восстановление, экспорт и проверка целостности.",
    version="0.11.0",
    docs_url=None,
    redoc_url=None,
)

app.include_router(router)
app.include_router(versions_router)
app.include_router(comparison_router)
app.include_router(actions_router)


@app.middleware("http")
async def request_limits(request: Request, call_next):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.headers['host']}"
        if request.headers.get("sec-fetch-site") == "cross-site" or (origin is not None and origin != expected):
            return JSONResponse({"detail": "Изменения с другого сайта запрещены."}, 403)
    length = request.headers.get("content-length")
    if request.headers.get("transfer-encoding") or (
        length is None and request.method == "POST" and request.url.path.rstrip("/") == "/api/datasets/import"
    ):
        return JSONResponse({"detail": "Укажите размер запроса Content-Length."}, 411)
    if length is not None:
        if not length.isdecimal() or len(length) > 20:
            return JSONResponse({"detail": "Некорректный размер запроса."}, 400)
        if int(length) > MAX_BYTES + 1024**2:
            return JSONResponse({"detail": f"Запрос слишком велик. Лимит файла — {LIMIT} МиБ."}, 413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response


app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "backend"])


@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    field = error.errors()[0]["loc"][-1]
    detail = {"message": "Введите описание версии от 1 до 500 символов.",
              "versioning_method": "Выберите метод snapshot, delta или hybrid.",
              "storage_method": "Выберите метод snapshot, delta или hybrid.",
              "from_version_id": "Укажите UUID исходной версии.",
              "to_version_id": "Укажите UUID целевой версии.",
              "status": "Выберите фильтр changes, all, added, deleted, modified или unchanged.",
              "format": "Выберите формат csv или json.",
              "X-Dataset-Revision": "Передайте актуальный идентификатор состояния набора.",
              "version_id": "Некорректный UUID версии.",
              "row_id": "Некорректный UUID строки.",
              "X-Row-Revision": "Передайте актуальный идентификатор состояния строки.",
              "file": "Выберите файл CSV или JSON.", "dataset_id": "Некорректный UUID набора.",
              "view": "Выберите формат list или history.",
              "page": "Укажите номер страницы от 1 до 2147483647.",
              "page_size": "Размер страницы должен быть от 1 до 100."}
    if error.errors()[0]["type"] == "extra_forbidden":
        return JSONResponse({"detail": "Запрос содержит неизвестные или служебные поля."}, 422)
    return JSONResponse({"detail": detail.get(field, "Проверьте параметры запроса.")}, 422)


@app.exception_handler(psycopg.Error)
async def database_error(request, error):
    logger.error("Dataset query failed (%s)", type(error).__name__)
    return JSONResponse({"detail": "Ошибка базы данных. Повторите попытку позже."}, 503)


# Bundle documentation assets locally so Swagger also works without a CDN.
app.mount(
    "/docs-assets",
    StaticFiles(directory=Path(__file__).parent / "static" / "swagger"),
    name="docs-assets",
)


@app.get("/docs", include_in_schema=False)
async def swagger_docs() -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="AuVer API — Swagger",
        swagger_js_url="/docs-assets/swagger-ui-bundle.js",
        swagger_css_url="/docs-assets/swagger-ui.css",
        swagger_favicon_url="/docs-assets/favicon-32x32.png",
        swagger_ui_parameters={"defaultModelsExpandDepth": -1, "validatorUrl": None},
    )


class DatabaseHealth(BaseModel):
    status: Literal["connected", "unavailable"]


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    service: Literal["AuVer API"] = "AuVer API"
    database: DatabaseHealth


@app.get(
    "/api/health",
    response_model=HealthResponse,
    tags=["Состояние системы"],
    summary="Проверить API и подключение к PostgreSQL",
    responses={
        200: {"description": "API и PostgreSQL доступны"},
        503: {
            "model": HealthResponse,
            "description": "PostgreSQL недоступен",
            "content": {
                "application/json": {
                    "example": {
                        "status": "degraded",
                        "service": "AuVer API",
                        "database": {"status": "unavailable"},
                    }
                }
            },
        },
    },
)
async def health(response: Response) -> HealthResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        await check_database()
    except (psycopg.Error, TimeoutError) as error:
        # Exception messages may contain connection details. Log only the type.
        logger.warning("PostgreSQL health check failed (%s)", type(error).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(
            status="degraded", database=DatabaseHealth(status="unavailable")
        )

    return HealthResponse(status="ok", database=DatabaseHealth(status="connected"))

"""Точка входа приложения «Реестр научных проектов Южного университета (ИУБиП)».

Одна кодовая база и одна реляционная база данных (п.3.1 ТЗ). Модульное
веб-приложение: закрытая рабочая зона (/api) и отдельная публичная проекция
(/api/public/v1) без доступа к рабочим таблицам (SEC-03).
"""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import errors
from .access import AccessDenied
from .config import BASE_DIR, settings

logger = logging.getLogger("registry")


@asynccontextmanager
async def lifespan(app: FastAPI):
    from .db import run_migrations
    from .security import purge_expired_sessions

    settings.ensure_secret()
    # Путь к базе печатается при старте намеренно: если процесс запущен не из
    # ожидаемого каталога, он молча создаст пустую базу рядом с собой, и это
    # обнаружится только на приёмке. (Урок отдела: молчаливый снимок/файл.)
    print(f"[registry] база данных: {settings.db_file}", flush=True)
    print(f"[registry] каталог проекта: {BASE_DIR}", flush=True)
    applied = run_migrations()
    if applied:
        logger.info("Применены миграции: %s", ", ".join(applied))
    from .services.publication_journals import ensure_catalog
    catalog_count = ensure_catalog()
    if catalog_count:
        logger.info("Построена проекция каталога журналов: %d", catalog_count)
    purged = purge_expired_sessions()
    if purged:
        logger.info("Удалено истёкших сессий: %d", purged)
    logger.info("%s: база %s", settings.app_name, settings.db_file)
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "Электронная информационная система «Реестр научных проектов "
        "Южного университета (ИУБиП)». Разработана по техническому заданию "
        "версии 1.0 от 06.10.2026."
    ),
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

# CORS: только явно разрешённые источники. Пустой список = запросы без Origin
# (curl, серверные интеграции) плюс тот же origin. Публичный API использует те
# же настройки; заголовки формирует только это middleware — ни nginx, ни
# обработчики публичного API своих Access-Control-* не добавляют.
_origins = list(settings.cors_origins) or list(settings.public_allowed_origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in _origins if o],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
    max_age=600,
)


# ---------------------------------------------------------------------------
#  Обработка ошибок
# ---------------------------------------------------------------------------

#: Сообщения Pydantic приходят по-английски. Пользователь видит их в интерфейсе,
#: поэтому переводим типовые случаи на сервере: иначе одно и то же поле
#: объясняется по-разному в браузере и в выгрузке обращений.
_VALIDATION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^Field required$"), "обязательное поле"),
    (re.compile(r"^String should have at least (\d+) characters?$"),
     "не короче {0} символов"),
    (re.compile(r"^String should have at most (\d+) characters?$"),
     "не длиннее {0} символов"),
    (re.compile(r"^Input should be a valid boolean$"), "должно быть «да» или «нет»"),
    (re.compile(r"^Input should be a valid integer$"), "должно быть целым числом"),
    (re.compile(r"^Input should be a valid string$"), "должно быть текстом"),
    (re.compile(r"^Input should be a valid date"), "должно быть датой"),
    (re.compile(r"^String should match pattern"), "недопустимое значение"),
)


def _validation_reason(message: str) -> str:
    for pattern, template in _VALIDATION_PATTERNS:
        match = pattern.match(message)
        if match:
            return template.format(*match.groups())
    return message


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    """Ошибка указывает поле и способ исправления (п.10.2 п.6)."""
    problems = []
    for err in exc.errors():
        location = [str(p) for p in err.get("loc", []) if p not in ("body", "query", "path")]
        message = _validation_reason(err.get("msg", "некорректное значение"))
        problems.append({
            "field": ".".join(location) or "запрос",
            # reason — то же, что message: единый ключ для клиента и отчётов.
            "reason": message,
            "message": message,
            "type": err.get("type"),
        })
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"error": "Проверка входных данных не пройдена", "problems": problems},
    )


@app.exception_handler(AccessDenied)
async def access_denied_handler(request: Request, exc: AccessDenied):
    """Отказ в правах — это 403, а не внутренняя ошибка 500.

    До этого обработчика AccessDenied из проверок прав попадал в общий
    перехватчик Exception и пользователь видел «Внутренняя ошибка сервера»
    вместо объяснения, какая роль нужна.
    """
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"error": str(exc), "required_roles": exc.required},
    )


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception):
    """Внутренняя ошибка не должна выдавать служебные подробности (ПС-01).

    Подробности — в журнал сервера, наружу — нейтральный текст и
    идентификатор для поиска по журналу. Дополнительно ошибка кладётся
    в круг app.errors, откуда её забирает отчёт для разработчика: иначе
    пользователь пришлёт нам только код, а расшифровать его можно лишь
    на этой машине.
    """
    import uuid as _uuid
    ref = str(_uuid.uuid4())[:8]
    logger.exception("Необработанная ошибка [%s] на %s %s", ref, request.method, request.url.path)
    try:
        errors.record("server", f"{type(exc).__name__}: {exc}",
                      reference=ref, path=f"{request.method} {request.url.path}")
    except Exception:  # noqa: BLE001 — сбор ошибок не должен ломать ответ
        logger.exception("не удалось записать ошибку в круг сбора [%s]", ref)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"error": "Внутренняя ошибка сервера",
                 "reference": ref,
                 "hint": "Сообщите администратору код обращения"},
    )


# ---------------------------------------------------------------------------
#  Маршруты
# ---------------------------------------------------------------------------

def _include_routers() -> None:
    from .api import (
        admin, analytics, audit_api, auth, calendar, education, feedback, grants,
        notifications, programs, projects, public_api, publication_compliance,
        publication_cycle, publication_lifecycle, results, review, science,
        transfer, work,
    )
    for module in (auth, programs, projects, work, review, results, education,
                   analytics, transfer, public_api, science, feedback, admin,
                   audit_api, grants, publication_cycle, publication_lifecycle,
                   publication_compliance, notifications, calendar):
        app.include_router(module.router)


_include_routers()


@app.get("/api/health", tags=["Служебные"])
def health():
    """Проверка состояния. Не раскрывает путей и версий внутренних компонентов."""
    from .db import query_one
    ok = query_one("SELECT 1") is not None
    return {"status": "ok" if ok else "degraded", "app": settings.app_name,
            "version": app.version}


@app.get("/api/meta/roles", tags=["Служебные"])
def roles_matrix():
    """Матрица ролей для поставки (п.15, позиция 5)."""
    from .domain.taxonomy import DECISION_MATRIX, GLOBAL_ROLES
    return {"roles": GLOBAL_ROLES, "decision_matrix": DECISION_MATRIX}


@app.get("/api/meta/fields", tags=["Служебные"])
def field_dictionary():
    """Словарь полей карточки (Приложение А)."""
    from .domain.validation import dictionary_document
    return {"fields": dictionary_document(), "count": len(dictionary_document())}


# ---------------------------------------------------------------------------
#  Интерфейс (SPA) и публичная витрина
# ---------------------------------------------------------------------------

FRONTEND_DIST = BASE_DIR / "frontend" / "dist"

#: index.html ссылается на конкретную сборку. Если браузер закеширует старый
#: index, после выкладки он попросит удалённый файл сборки и покажет пустой
#: экран или бесконечную загрузку. Сами файлы сборки хешированы и кешируются,
#: а точку входа запрещаем кешировать.
INDEX_HEADERS = {"Cache-Control": "no-cache, no-store, must-revalidate"}

if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"),
              name="assets")

    @app.get("/public", include_in_schema=False)
    @app.get("/", include_in_schema=False)
    def spa_root():
        return FileResponse(FRONTEND_DIST / "index.html", headers=INDEX_HEADERS)

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_catchall(full_path: str):
        """SPA-маршрутизация: неизвестный путь отдаёт index.html, но не API."""
        if full_path.startswith("api/"):
            return JSONResponse(status_code=404,
                                content={"error": "Неизвестный метод API"})
        root = FRONTEND_DIST.resolve()
        candidate = (root / full_path).resolve()
        if root != candidate and root not in candidate.parents:
            return JSONResponse(status_code=404, content={"error": "Недопустимый путь"})
        if full_path and candidate.is_file():
            return FileResponse(candidate, headers=INDEX_HEADERS)
        return FileResponse(root / "index.html", headers=INDEX_HEADERS)
else:
    @app.get("/", include_in_schema=False)
    def no_frontend():
        return JSONResponse(
            status_code=200,
            content={"app": settings.app_name, "api": "/api/docs",
                     "public_api": "/api/public/v1",
                     "note": "Интерфейс не собран: выполните "
                             "cd frontend && npm install && npm run build"})
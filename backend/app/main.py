import logging
import time
import re
import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from backend.app.core.config import settings
from backend.app.core.database import init_db, get_db
from backend.app.api.deps import get_current_user_optional, accessible_exam
from backend.app.api import api_router
from backend.app.services.retention import retention_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: инициализация БД
    logger.info("Инициализация базы данных и каталогов...")
    await init_db()
    cleanup_task = asyncio.create_task(retention_loop())
    logger.info("Система готова к работе по регламенту ФИПИ 2027.")
    try:
        yield
    finally:
        cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup_task
        logger.info("Завершение работы приложения...")


app = FastAPI(
    title=settings.app_title,
    version=settings.app_version,
    lifespan=lifespan,
)

# CORS для локальной разработки и образовательной сети
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests_middleware(request, call_next):
    start = time.time()
    response = await call_next(request)
    duration_ms = int((time.time() - start) * 1000)
    logger.info(f"{request.method} {request.url.path} - {response.status_code} ({duration_ms}ms)")
    return response


# Подключение всех API маршрутов (/api/...)
app.include_router(api_router)

# Статика и фронтенд
static_dir = str(settings.frontend_dir)
app.mount("/static", StaticFiles(directory=static_dir), name="static")

# Записи экзаменов выдаются после проверки владельца или школы учителя.
@app.get("/recordings/{storage_path:path}")
async def serve_recording(
    storage_path: str,
    db: AsyncSession = Depends(get_db),
    user: dict | None = Depends(get_current_user_optional),
):
    parts = storage_path.split("/")
    base = settings.recordings_dir.resolve()
    path = (base / storage_path).resolve()
    if len(parts) != 2 or not path.is_relative_to(base):
        raise HTTPException(status_code=404, detail="Запись не найдена")
    # Отдельные тренировочные записи доступны только по непредсказуемой ссылке.
    if not re.fullmatch(r"practice_[0-9a-f]{32}", parts[0]):
        if not user:
            raise HTTPException(status_code=401, detail="Требуется авторизация")
        await accessible_exam(db, parts[0], user)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Запись не найдена")
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})


@app.get("/")
async def serve_index():
    return FileResponse(settings.frontend_dir / "index.html")


@app.get("/style.css")
async def serve_css():
    return FileResponse(settings.frontend_dir / "style.css", media_type="text/css")


@app.get("/privacy", include_in_schema=False)
async def serve_privacy():
    return FileResponse(settings.frontend_dir / "legal" / "privacy.html")


@app.get("/terms", include_in_schema=False)
async def serve_terms():
    return FileResponse(settings.frontend_dir / "legal" / "terms.html")


@app.get("/script.js")
async def serve_js():
    return FileResponse(settings.frontend_dir / "script.js", media_type="application/javascript")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=settings.host, port=settings.port)

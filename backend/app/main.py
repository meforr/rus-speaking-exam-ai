import logging
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from backend.app.core.config import settings
from backend.app.core.database import init_db
from backend.app.api import api_router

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
    logger.info("Система готова к работе по регламенту ФИПИ 2027.")
    yield
    # Shutdown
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

# Медиа-хранилище записей ответов учеников
recordings_dir = str(settings.recordings_dir)
app.mount("/recordings", StaticFiles(directory=recordings_dir), name="recordings")


@app.get("/")
async def serve_index():
    return FileResponse(settings.frontend_dir / "index.html")


@app.get("/style.css")
async def serve_css():
    return FileResponse(settings.frontend_dir / "style.css", media_type="text/css")


@app.get("/script.js")
async def serve_js():
    return FileResponse(settings.frontend_dir / "script.js", media_type="application/javascript")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=settings.host, port=settings.port)

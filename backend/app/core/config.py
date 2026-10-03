import os
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv
from pydantic import BaseModel, Field

# Корневая директория репозитория
ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
BACKEND_DIR = ROOT_DIR / "backend"

# Загружаем переменные окружения
for env_name in [".env", "backend/conf.env", "conf.env"]:
    env_path = ROOT_DIR / env_name
    if env_path.is_file():
        load_dotenv(env_path, override=True)

load_dotenv(override=False)


class Settings(BaseModel):
    app_title: str = "Интеллектуальный веб-тренажер устного собеседования (ФИПИ 2027)"
    app_version: str = "2.0.0"

    host: str = Field(default_factory=lambda: os.getenv("HOST", "127.0.0.1"))
    port: int = Field(default_factory=lambda: int(os.getenv("PORT", 8000)))

    gemini_api_key: Optional[str] = Field(default_factory=lambda: os.getenv("GEMINI_API_KEY"))
    gemini_model: str = Field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-2.5-flash"))

    http_proxy: Optional[str] = Field(
        default_factory=lambda: os.getenv("HTTP_PROXY") or os.getenv("http_proxy")
    )
    https_proxy: Optional[str] = Field(
        default_factory=lambda: os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    )
    all_proxy: Optional[str] = Field(
        default_factory=lambda: os.getenv("ALL_PROXY") or os.getenv("all_proxy")
    )

    mock_fallback: bool = Field(
        default_factory=lambda: os.getenv("MOCK_FALLBACK", "false").strip().lower() in ("true", "1", "yes")
    )

    database_url: str = Field(
        default_factory=lambda: os.getenv("DATABASE_URL", f"sqlite+aiosqlite:///{ROOT_DIR / 'data' / 'exam_school.db'}")
    )
    jwt_secret_key: str = Field(
        default_factory=lambda: os.getenv("JWT_SECRET_KEY", "rus-speaking-exam-ai-secret-2027")
    )

    root_dir: Path = ROOT_DIR
    data_dir: Path = ROOT_DIR / "data"
    tasks_dir: Path = ROOT_DIR / "data" / "tasks"
    models_dir: Path = ROOT_DIR / "data" / "models"
    recordings_dir: Path = ROOT_DIR / "data" / "recordings"
    frontend_dir: Path = ROOT_DIR / "frontend"

    def apply_proxy(self):
        proxy = self.https_proxy or self.http_proxy or self.all_proxy
        if proxy:
            os.environ["http_proxy"] = proxy
            os.environ["https_proxy"] = proxy
            os.environ["HTTP_PROXY"] = proxy
            os.environ["HTTPS_PROXY"] = proxy
            os.environ["ALL_PROXY"] = proxy
            os.environ["all_proxy"] = proxy

    def get_proxy_url(self) -> Optional[str]:
        return self.https_proxy or self.http_proxy or self.all_proxy


settings = Settings()
settings.apply_proxy()

# Гарантируем наличие необходимых каталогов
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.tasks_dir.mkdir(parents=True, exist_ok=True)
settings.recordings_dir.mkdir(parents=True, exist_ok=True)

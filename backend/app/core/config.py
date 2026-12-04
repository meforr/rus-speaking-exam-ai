import os
import json
from pathlib import Path
from typing import Optional, Literal
from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

# Корневая директория репозитория
ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
BACKEND_DIR = ROOT_DIR / "backend"

# Загружаем переменные окружения
for env_name in [".env", "backend/conf.env", "conf.env"]:
    env_path = ROOT_DIR / env_name
    if env_path.is_file():
        load_dotenv(env_path, override=True)

load_dotenv(override=False)


class SchoolRegistration(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    name: str = Field(min_length=2, max_length=160)
    city: Optional[str] = Field(default=None, min_length=2, max_length=100)
    teacher_code: SecretStr

    @field_validator("name", "city")
    @classmethod
    def clean_name(cls, value):
        if value is None:
            return None
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Укажите название школы или города")
        return value

    @field_validator("teacher_code")
    @classmethod
    def check_code(cls, value):
        code = value.get_secret_value()
        if not 8 <= len(code) <= 256 or code != code.strip():
            raise ValueError("Код учителей должен содержать от 8 до 256 символов без пробелов по краям")
        return value


class Settings(BaseModel):
    app_title: str = "Интеллектуальный веб-тренажер устного собеседования (ФИПИ 2027)"
    app_version: str = "2.0.0"

    host: str = Field(default_factory=lambda: os.getenv("HOST", "127.0.0.1"))
    port: int = Field(default_factory=lambda: int(os.getenv("PORT", 8000)))

    gemini_api_key: Optional[str] = Field(default_factory=lambda: os.getenv("GEMINI_API_KEY"))
    gemini_model: str = Field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-2.5-flash"))
    ai_provider: Literal["gemini", "qwen", "aitunnel"] = Field(default_factory=lambda: os.getenv("AI_PROVIDER", "gemini").strip().lower())
    aitunnel_api_key: Optional[str] = Field(default_factory=lambda: os.getenv("AITUNNEL_API_KEY"))
    qwen_api_key: Optional[str] = Field(default_factory=lambda: os.getenv("DASHSCOPE_API_KEY"))
    qwen_model: str = Field(default_factory=lambda: os.getenv("QWEN_MODEL", "qwen3.8-omni-flash"))
    qwen_base_url: str = Field(default_factory=lambda: os.getenv("QWEN_BASE_URL", "").strip())

    proxy_enabled: bool = Field(
        default_factory=lambda: os.getenv("PROXY_ENABLED", "true").strip().lower() in ("true", "1", "yes")
    )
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
    schools: list[SchoolRegistration] = Field(
        default_factory=lambda: json.loads(os.getenv("SCHOOLS_JSON", "[]")),
        validate_default=True,
    )
    legacy_school_id: Optional[str] = Field(default_factory=lambda: os.getenv("LEGACY_SCHOOL_ID") or None)
    cookie_secure: bool = Field(
        default_factory=lambda: os.getenv("COOKIE_SECURE", "false").lower() in ("true", "1", "yes")
    )

    @model_validator(mode="after")
    def check_schools(self):
        ids = [school.id for school in self.schools]
        codes = [school.teacher_code.get_secret_value() for school in self.schools]
        if len(set(ids)) != len(ids) or len(set(codes)) != len(codes):
            raise ValueError("У каждой школы должны быть уникальные id и код учителей")
        if self.legacy_school_id and self.legacy_school_id not in ids:
            raise ValueError("LEGACY_SCHOOL_ID должен совпадать с id школы из SCHOOLS_JSON")
        if self.schools and (len(self.jwt_secret_key) < 32 or self.jwt_secret_key == "rus-speaking-exam-ai-secret-2027"):
            raise ValueError("Для школ задайте собственный JWT_SECRET_KEY длиной не менее 32 символов")
        return self

    root_dir: Path = ROOT_DIR
    data_dir: Path = ROOT_DIR / "data"
    tasks_dir: Path = ROOT_DIR / "data" / "tasks"
    models_dir: Path = ROOT_DIR / "data" / "models"
    recordings_dir: Path = ROOT_DIR / "data" / "recordings"
    frontend_dir: Path = ROOT_DIR / "frontend"

    def apply_proxy(self):
        if not self.proxy_enabled:
            # Отключаем также прокси, унаследованные SDK из окружения процесса.
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                os.environ.pop(name, None)
            return
        proxy = self.https_proxy or self.http_proxy or self.all_proxy
        if proxy:
            os.environ["http_proxy"] = proxy
            os.environ["https_proxy"] = proxy
            os.environ["HTTP_PROXY"] = proxy
            os.environ["HTTPS_PROXY"] = proxy
            os.environ["ALL_PROXY"] = proxy
            os.environ["all_proxy"] = proxy

    def get_proxy_url(self) -> Optional[str]:
        if not self.proxy_enabled:
            return None
        return self.https_proxy or self.http_proxy or self.all_proxy


settings = Settings()
settings.apply_proxy()

# Гарантируем наличие необходимых каталогов
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.tasks_dir.mkdir(parents=True, exist_ok=True)
settings.recordings_dir.mkdir(parents=True, exist_ok=True)

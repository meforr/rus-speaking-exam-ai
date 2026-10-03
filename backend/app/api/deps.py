from functools import lru_cache
from typing import Optional
from fastapi import Depends, HTTPException, Security, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import jwt

from backend.app.core.config import settings
from backend.app.services.task_repository import TaskRepository
from backend.app.services.ai_evaluator import AIEvaluator
from backend.app.services.dsp_analyzer import DSPAnalyzer
from backend.app.services.storage_service import StorageService, storage_service

security = HTTPBearer(auto_error=False)


@lru_cache()
def get_task_repository() -> TaskRepository:
    return TaskRepository()


@lru_cache()
def get_ai_evaluator() -> AIEvaluator:
    return AIEvaluator()


@lru_cache()
def get_dsp_analyzer() -> DSPAnalyzer:
    return DSPAnalyzer()


def get_storage_service() -> StorageService:
    return storage_service


def decode_token(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, settings.jwt_secret_key, algorithms=["HS256"])
    except Exception:
        return None


async def get_current_user_optional(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Security(security),
) -> Optional[dict]:
    """Извлечение пользователя из Authorization Header или Cookie session_token"""
    token = None
    if auth:
        token = auth.credentials
    elif "session_token" in request.cookies:
        token = request.cookies.get("session_token")

    if not token:
        return None

    return decode_token(token)


async def get_current_user(
    user: Optional[dict] = Depends(get_current_user_optional),
) -> dict:
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    return user


async def require_teacher(
    user: dict = Depends(get_current_user),
) -> dict:
    if user.get("role") != "teacher":
        raise HTTPException(status_code=403, detail="Доступ разрешен только преподавателям")
    return user

from functools import lru_cache
from hashlib import sha256
from typing import Optional
from fastapi import Depends, HTTPException, Security, Request, Response
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
import jwt

from backend.app.core.config import settings
from backend.app.core.database import get_db, User, School, ExamSession
from backend.app.services.task_repository import TaskRepository
from backend.app.services.ai_evaluator import AIEvaluator
from backend.app.services.dsp_analyzer import DSPAnalyzer
from backend.app.services.storage_service import StorageService, storage_service

security = HTTPBearer(auto_error=False)
GUEST_EXAM_COOKIE = "guest_exam_token"
GUEST_SESSION_DAYS = 14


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


def serialize_user(user: User, school: Optional[School]) -> dict:
    return {
        "id": user.id, "sub": str(user.id), "username": user.username,
        "full_name": user.full_name, "role": user.role, "class_name": user.class_name,
        "school_id": user.school_id, "school_name": school.name if school else None,
        "city": school.city if school else None,
    }


async def get_current_user_optional(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Security(security),
    db: AsyncSession = Depends(get_db),
) -> Optional[dict]:
    """Извлечение пользователя из Authorization Header или Cookie session_token"""
    token = None
    if auth:
        token = auth.credentials
    elif "session_token" in request.cookies:
        token = request.cookies.get("session_token")

    if not token:
        return None

    payload = decode_token(token)
    if not payload:
        return None
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError):
        return None
    user = await db.get(User, user_id)
    if not user or user.role not in ("student", "teacher"):
        return None
    school = await db.get(School, user.school_id) if user.school_id else None
    return serialize_user(user, school)


async def get_current_user(
    user: Optional[dict] = Depends(get_current_user_optional),
) -> dict:
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    return user


async def get_exam_user_optional(
    request: Request,
    user: Optional[dict] = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
) -> Optional[dict]:
    if user:
        return user
    token = request.cookies.get(GUEST_EXAM_COOKIE)
    if not token or len(token) != 43:
        return None
    guest = await db.scalar(select(User).where(User.username == guest_username(token), User.role == "guest"))
    return serialize_user(guest, None) if guest else None


async def get_exam_user(user: Optional[dict] = Depends(get_exam_user_optional)) -> dict:
    if user is None:
        raise HTTPException(status_code=401, detail="Откройте экзамен в браузере, в котором он был начат.")
    return user


def guest_username(token: str) -> str:
    return "guest_" + sha256(token.encode()).hexdigest()[:56]


def set_guest_exam_cookie(response: Response, token: str):
    response.set_cookie(
        GUEST_EXAM_COOKIE, token, max_age=GUEST_SESSION_DAYS * 86400, httponly=True,
        secure=settings.cookie_secure, samesite="lax",
    )


async def require_teacher(
    user: dict = Depends(get_current_user),
) -> dict:
    if user.get("role") != "teacher":
        raise HTTPException(status_code=403, detail="Доступ разрешен только преподавателям")
    if not user.get("school_id"):
        raise HTTPException(status_code=403, detail="Аккаунт не привязан к школе. Создайте аккаунт по коду приглашения.")
    return user


async def accessible_exam(db: AsyncSession, session_id: str, user: dict, *, write: bool = False):
    """Ученик работает со своей сессией; учитель читает сессии своей школы."""
    query = select(ExamSession).join(User, User.id == ExamSession.student_id).where(ExamSession.id == session_id)
    if user.get("role") == "teacher" and not write and user.get("school_id"):
        query = query.where(or_(
            ExamSession.student_id == user["id"],
            (User.school_id == user["school_id"]) & (User.role == "student"),
        ))
    else:
        query = query.where(ExamSession.student_id == user["id"])
    session = await db.scalar(query)
    if not session:
        raise HTTPException(status_code=404, detail="Сессия экзамена не найдена")
    return session

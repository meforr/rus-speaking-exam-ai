import datetime
import re
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Response, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
import jwt

from backend.app.core.config import settings
from backend.app.core.database import get_db, User, hash_password
from backend.app.api.deps import get_current_user_optional

router = APIRouter(prefix="/auth", tags=["auth"])


class QuickStudentRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    class_name: str = Field(..., min_length=1, max_length=20)


class LoginRequest(BaseModel):
    username: str
    password: str


class AuthResponse(BaseModel):
    token: str
    user: dict


def create_token(user: User) -> str:
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
        "class_name": user.class_name,
        "exp": datetime.datetime.utcnow() + datetime.timedelta(days=7),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")


@router.post("/quick-student", response_model=AuthResponse)
async def quick_student_login(
    req: QuickStudentRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Быстрый школьный вход ученика без пароля (для классных компьютеров)"""
    clean_name = req.full_name.strip()
    clean_class = req.class_name.strip().upper()

    # Генерация username из ФИО и класса
    slug = re.sub(r"[^a-zA-Zа-яА-Я0-9]", "_", f"{clean_class}_{clean_name}").lower()
    if len(slug) > 50:
        slug = slug[:50]

    # Ищем существующего ученика или создаем нового
    result = await db.execute(
        select(User).where(User.full_name == clean_name, User.class_name == clean_class)
    )
    user = result.scalar_one_or_none()

    if not user:
        user = User(
            username=f"st_{slug}",
            password_hash=hash_password("student_auto"),
            full_name=clean_name,
            role="student",
            class_name=clean_class,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)

    token = create_token(user)
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=False,
        max_age=7 * 24 * 3600,
        samesite="lax",
    )

    return AuthResponse(
        token=token,
        user={
            "id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "role": user.role,
            "class_name": user.class_name,
        },
    )


@router.post("/login", response_model=AuthResponse)
async def login(
    req: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Авторизация преподавателя (логин/пароль teacher/teacher123)"""
    hashed = hash_password(req.password)
    result = await db.execute(
        select(User).where(User.username == req.username, User.password_hash == hashed)
    )
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=401, detail="Неверное имя пользователя или пароль")

    token = create_token(user)
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=False,
        max_age=7 * 24 * 3600,
        samesite="lax",
    )

    return AuthResponse(
        token=token,
        user={
            "id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "role": user.role,
            "class_name": user.class_name,
        },
    )


@router.get("/me")
async def get_me(user: Optional[dict] = Depends(get_current_user_optional)):
    if not user:
        return {"authenticated": False, "user": None}
    return {"authenticated": True, "user": user}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(key="session_token")
    return {"status": "ok", "message": "Вы вышли из системы"}

import asyncio
import datetime
import hmac
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
import jwt

from backend.app.core.config import settings
from backend.app.core.database import get_db, User, School
from backend.app.core.passwords import hash_password, verify_password
from backend.app.api.deps import get_current_user_optional, serialize_user

router = APIRouter(prefix="/auth", tags=["auth"])
_DUMMY_HASH = hash_password("unused-login-timing-value")


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class InvitationRequest(BaseModel):
    invitation_code: str = Field(min_length=1, max_length=256)


class RegistrationRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
    school_id: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Укажите ФИО")
        return value

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value):
        return value.lower()


class RegisterStudentRequest(RegistrationRequest):
    city: str = Field(min_length=2, max_length=100)
    class_name: str = Field(min_length=1, max_length=20)

    @field_validator("class_name")
    @classmethod
    def normalize_class(cls, value):
        value = value.strip().upper()
        if not value:
            raise ValueError("Укажите класс")
        match = re.fullmatch(r"(\d{1,2})\s*[-–—]?\s*([А-ЯЁA-Z])", value)
        if match:
            return f"{match[1]}-{match[2]}"
        return value


class RegisterTeacherRequest(RegistrationRequest, InvitationRequest):
    password_confirmation: str = Field(min_length=8, max_length=128)

    @model_validator(mode="after")
    def matching_passwords(self):
        if self.password != self.password_confirmation:
            raise ValueError("Пароли не совпадают")
        return self


class AuthResponse(BaseModel):
    token: str
    user: dict


def field_error(field: str, message: str, status_code: int = 422):
    raise HTTPException(status_code=status_code, detail={"fields": {field: message}})


def school_from_code(code: str):
    for school in settings.schools:
        if hmac.compare_digest(code.strip().encode(), school.teacher_code.get_secret_value().encode()):
            return school
    field_error("invitation_code", "Код приглашения не найден. Уточните код у школы.")


def create_token(user: User) -> str:
    return jwt.encode(
        {"sub": str(user.id), "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)},
        settings.jwt_secret_key, algorithm="HS256",
    )


def authenticated_response(user: User, school: School, response: Response) -> AuthResponse:
    token = create_token(user)
    response.set_cookie(
        key="session_token", value=token, httponly=True, secure=settings.cookie_secure,
        max_age=7 * 24 * 3600, samesite="lax",
    )
    return AuthResponse(token=token, user=serialize_user(user, school))


@router.get("/schools")
async def list_schools():
    # В открытом списке нет кодов приглашения.
    return {"schools": [{"id": school.id, "name": school.name, "city": school.city} for school in settings.schools]}


@router.post("/resolve-school")
async def resolve_school(req: InvitationRequest):
    school = school_from_code(req.invitation_code)
    return {"id": school.id, "name": school.name}


@router.post("/register-teacher", response_model=AuthResponse, status_code=201)
async def register_teacher(req: RegisterTeacherRequest, response: Response, db: AsyncSession = Depends(get_db)):
    school_config = school_from_code(req.invitation_code)
    if req.school_id != school_config.id:
        field_error("school_id", "Выбранная школа не соответствует коду приглашения.")
    return await register_account(req, response, db, role="teacher")


@router.post("/register-student", response_model=AuthResponse, status_code=201)
async def register_student(req: RegisterStudentRequest, response: Response, db: AsyncSession = Depends(get_db)):
    if not any(school.city == req.city for school in settings.schools):
        field_error("city", "Выберите город из списка.")
    if not any(school.id == req.school_id and school.city == req.city for school in settings.schools):
        field_error("school_id", "Выберите школу в указанном городе.")
    return await register_account(req, response, db, role="student", class_name=req.class_name)


async def register_account(
    req: RegistrationRequest, response: Response, db: AsyncSession, *, role: str, class_name: str | None = None,
):
    existing = await db.scalar(select(User.id).where(func.lower(User.username) == req.username))
    if existing:
        field_error("username", "Этот логин уже занят. Выберите другой.", 409)
    user = User(
        username=req.username, full_name=req.full_name, role=role, school_id=req.school_id, class_name=class_name,
        password_hash=await asyncio.to_thread(hash_password, req.password),
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        field_error("username", "Этот логин уже занят. Выберите другой.", 409)
    await db.refresh(user)
    school = await db.get(School, user.school_id)
    return authenticated_response(user, school, response)


@router.post("/login", response_model=AuthResponse)
async def login(req: LoginRequest, response: Response, db: AsyncSession = Depends(get_db)):
    return await login_account(req, response, db, role="teacher")


@router.post("/login-student", response_model=AuthResponse)
async def login_student(req: LoginRequest, response: Response, db: AsyncSession = Depends(get_db)):
    return await login_account(req, response, db, role="student")


async def login_account(req: LoginRequest, response: Response, db: AsyncSession, *, role: str):
    username = req.username.strip()
    user = await db.scalar(select(User).where(User.username == username, User.role == role))
    if not user:
        user = await db.scalar(select(User).where(User.username == username.lower(), User.role == role))
    valid = await asyncio.to_thread(verify_password, req.password, user.password_hash if user else _DUMMY_HASH)
    if not user or not valid or not user.school_id:
        raise HTTPException(status_code=401, detail="Неверный логин или пароль")
    if not user.password_hash.startswith("pbkdf2_sha256$"):
        user.password_hash = await asyncio.to_thread(hash_password, req.password)
        await db.commit()
    school = await db.get(School, user.school_id)
    return authenticated_response(user, school, response)


@router.get("/me")
async def get_me(user: Optional[dict] = Depends(get_current_user_optional)):
    return {"authenticated": user is not None, "user": user}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(key="session_token", secure=settings.cookie_secure, httponly=True, samesite="lax")
    return {"status": "ok", "message": "Вы вышли из системы"}

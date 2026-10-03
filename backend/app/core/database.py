import datetime
import hashlib
import json
import logging
import uuid
from typing import AsyncGenerator, Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base, relationship

from backend.app.core.config import settings

logger = logging.getLogger("database")

Base = declarative_base()


def hash_password(password: str) -> str:
    """Хеширование пароля через SHA-256 с солью приложения"""
    salt = settings.jwt_secret_key
    return hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), unique=True, index=True, nullable=False)
    password_hash = Column(String(128), nullable=False)
    full_name = Column(String(128), nullable=False)
    role = Column(String(20), default="student", nullable=False)  # student, teacher
    class_name = Column(String(20), nullable=True)  # например "9-А"
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    sessions = relationship("ExamSession", back_populates="student", cascade="all, delete-orphan")


class ExamSession(Base):
    __tablename__ = "exam_sessions"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    variant_id = Column(Integer, default=1, nullable=False)
    regulation = Column(String(20), default="2027", nullable=False)
    status = Column(String(20), default="in_progress")  # in_progress, completed
    started_at = Column(DateTime, default=datetime.datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)

    total_score = Column(Integer, default=0)
    max_score = Column(Integer, default=17)
    is_passed = Column(Boolean, default=False)

    # Детальная разбивка в JSON
    scores_json = Column(Text, default="{}")
    feedback_json = Column(Text, default="{}")

    # Ручная корректировка учителем
    teacher_comment = Column(Text, nullable=True)
    teacher_overridden = Column(Boolean, default=False)

    student = relationship("User", back_populates="sessions")
    attempts = relationship("TaskAttempt", back_populates="session", cascade="all, delete-orphan")


class TaskAttempt(Base):
    __tablename__ = "task_attempts"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String(36), ForeignKey("exam_sessions.id"), nullable=False, index=True)
    task_type = Column(String(32), nullable=False)  # reading, dialogue, monologue
    task_id = Column(Integer, default=1)
    theme_id = Column(Integer, nullable=True)  # для выбора темы монолога 1, 2, 3

    audio_path = Column(String(256), nullable=True)
    duration_sec = Column(Float, default=0.0)
    transcript = Column(Text, default="")

    score = Column(Integer, default=0)
    max_score = Column(Integer, default=3)
    criteria_json = Column(Text, default="{}")
    dsp_json = Column(Text, default="{}")
    feedback = Column(Text, default="")

    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    session = relationship("ExamSession", back_populates="attempts")
    dialogue_answers = relationship("DialogueAnswer", back_populates="attempt", cascade="all, delete-orphan")


class DialogueAnswer(Base):
    __tablename__ = "dialogue_answers"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    attempt_id = Column(String(36), ForeignKey("task_attempts.id"), nullable=False, index=True)
    question_index = Column(Integer, nullable=False)  # 1..5
    question_text = Column(Text, nullable=False)
    audio_path = Column(String(256), nullable=True)
    transcript = Column(Text, default="")
    score = Column(Integer, default=0)  # 0 или 1
    feedback = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    attempt = relationship("TaskAttempt", back_populates="dialogue_answers")


# Async Engine & Session
engine = create_async_engine(
    settings.database_url,
    echo=False,
    connect_args={"check_same_thread": False} if "sqlite" in settings.database_url else {},
)

async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_maker() as session:
        try:
            yield session
        finally:
            await session.close()


async def init_db():
    """Инициализация базы данных и создание стандартного профиля учителя"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with async_session_maker() as session:
        # Проверяем наличие учителя по умолчанию
        result = await session.execute(select(User).where(User.username == "teacher"))
        teacher = result.scalar_one_or_none()
        if not teacher:
            default_teacher = User(
                username="teacher",
                password_hash=hash_password("teacher123"),
                full_name="Преподаватель русского языка",
                role="teacher",
                class_name="Все классы",
            )
            session.add(default_teacher)
            await session.commit()
            logger.info("Создана учетная запись учителя по умолчанию: логин 'teacher', пароль 'teacher123'")

"""Удаление учебных работ и аудио по согласованному сроку хранения."""
import asyncio
import datetime
import logging
from pathlib import Path
import re
import shutil

from sqlalchemy import delete, func, select

from backend.app.core.config import settings
from backend.app.core.database import async_session_maker, DialogueAnswer, ExamSession, TaskAttempt, User

logger = logging.getLogger("retention")
RETENTION_DAYS = 14
CLEANUP_INTERVAL_SECONDS = 3600
_RECORDING_FOLDER = re.compile(r"(?:[0-9a-f-]{36}|practice_[0-9a-f]{32}|practice_(?:reading|dialogue|monologue))")


def latest_file_time(folder: Path) -> datetime.datetime | None:
    if not folder.is_dir() or folder.is_symlink():
        return None
    timestamps = [folder.stat().st_mtime]
    timestamps.extend(path.stat().st_mtime for path in folder.iterdir() if path.is_file() and not path.is_symlink())
    return datetime.datetime.fromtimestamp(max(timestamps), datetime.timezone.utc).replace(tzinfo=None)


def remove_recordings(base: Path, session_id: str):
    # Путь из БД не должен позволять удалять данные вне каталога записей.
    if not _RECORDING_FOLDER.fullmatch(session_id):
        return
    folder = base / session_id
    if folder.is_symlink() or not folder.resolve().is_relative_to(base.resolve()):
        return
    if folder.is_dir():
        shutil.rmtree(folder)


async def cleanup_expired_data(*, session_factory=None, recordings_dir=None, now=None) -> dict:
    session_factory = session_factory or async_session_maker
    base = Path(recordings_dir or settings.recordings_dir)
    now = now or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if now.tzinfo:
        now = now.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    cutoff = now - datetime.timedelta(days=RETENTION_DAYS)
    removed_sessions = 0
    removed_folders = 0
    async with session_factory() as db:
        candidates = (await db.scalars(
            select(ExamSession).where(func.coalesce(ExamSession.completed_at, ExamSession.started_at) <= cutoff)
        )).all()
        for session in candidates:
            if session.status == "completed":
                if (session.completed_at or session.started_at) > cutoff:
                    continue
            else:
                last_attempt = await db.scalar(
                    select(func.max(TaskAttempt.created_at)).where(TaskAttempt.session_id == session.id)
                )
                last_file = await asyncio.to_thread(latest_file_time, base / session.id)
                if max(value for value in (session.started_at, last_attempt, last_file) if value) > cutoff:
                    continue
            # Файлы удаляются до записей БД: при ошибке файловой системы остаётся
            # сессия, которую можно повторно обработать на следующем проходе.
            try:
                await asyncio.to_thread(remove_recordings, base, session.id)
            except OSError:
                logger.exception("Не удалось удалить просроченные записи сессии %s", session.id)
                continue
            attempt_ids = select(TaskAttempt.id).where(TaskAttempt.session_id == session.id)
            await db.execute(delete(DialogueAnswer).where(DialogueAnswer.attempt_id.in_(attempt_ids)))
            await db.execute(delete(TaskAttempt).where(TaskAttempt.session_id == session.id))
            await db.execute(delete(ExamSession).where(ExamSession.id == session.id))
            await db.commit()
            removed_sessions += 1
        live_ids = set(await db.scalars(select(ExamSession.id)))
        await db.execute(delete(User).where(
            User.role == "guest", User.created_at <= cutoff,
            ~select(ExamSession.id).where(ExamSession.student_id == User.id).exists(),
        ))
        await db.commit()
    # Тренировки и оставшиеся файлы заменённых/удалённых работ не должны
    # оставаться в файловом хранилище бессрочно.
    if base.is_dir():
        for folder in base.iterdir():
            if folder.name in live_ids or not _RECORDING_FOLDER.fullmatch(folder.name) or folder.is_symlink():
                continue
            try:
                last_file = await asyncio.to_thread(latest_file_time, folder)
                if last_file and last_file <= cutoff:
                    await asyncio.to_thread(remove_recordings, base, folder.name)
                    removed_folders += 1
            except OSError:
                logger.exception("Не удалось удалить просроченную папку записей %s", folder.name)
    if removed_sessions or removed_folders:
        logger.info("Срок хранения: удалено работ %s, папок записей %s", removed_sessions, removed_folders)
    return {"sessions": removed_sessions, "folders": removed_folders}


async def retention_loop():
    while True:
        try:
            await cleanup_expired_data()
        except Exception:
            logger.exception("Ошибка очистки по сроку хранения; повтор через час")
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)

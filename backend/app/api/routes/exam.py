import asyncio
import datetime
import json
import logging
import secrets
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.database import get_db, ExamSession, TaskAttempt, User
from backend.app.api.deps import (
    get_task_repository,
    get_ai_evaluator,
    get_exam_user_optional,
    get_exam_user,
    guest_username,
    GUEST_EXAM_COOKIE,
    set_guest_exam_cookie,
    accessible_exam,
    get_storage_service,
)
from backend.app.services.task_repository import TaskRepository
from backend.app.services.ai_evaluator import AIEvaluator
from backend.app.services.storage_service import StorageService

logger = logging.getLogger("exam_routes")
router = APIRouter(prefix="/exam", tags=["exam"])


class StartExamRequest(BaseModel):
    variant_id: Optional[int] = 1


class CompleteExamRequest(BaseModel):
    pass


@router.post("/start")
async def start_exam_session(
    req: StartExamRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    repo: TaskRepository = Depends(get_task_repository),
    user: Optional[dict] = Depends(get_exam_user_optional),
):
    """Начать новую сквозную экзаменационную сессию по регламенту ФИПИ 2027 года"""
    variant_id = req.variant_id or 1
    if variant_id < 1 or variant_id > 4:
        variant_id = 1

    guest_token = None
    if user is None:
        guest_token = secrets.token_urlsafe(32)
        guest = User(username=guest_username(guest_token), password_hash="!",
                     full_name="Гость", role="guest")
        db.add(guest)
        await db.flush()
        student_id = guest.id
    else:
        student_id = user["id"]
        if user["role"] == "guest":
            guest_token = request.cookies[GUEST_EXAM_COOKIE]

    session = ExamSession(
        student_id=student_id,
        variant_id=variant_id,
        regulation="2027",
        status="in_progress",
        total_score=0,
        max_score=17,
        is_passed=False,
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    if guest_token:
        set_guest_exam_cookie(response, guest_token)

    # Получаем задания для этого варианта
    reading_task = repo.get_task("reading", variant_id)
    dialogue_task = repo.get_task("dialogue", variant_id)
    all_monologues = repo.get_monologue_options()

    return {
        "session_id": session.id,
        "variant_id": variant_id,
        "regulation": "2027",
        "status": session.status,
        "reading_task": reading_task.dict(),
        "dialogue_task": dialogue_task.dict(),
        "monologue_options": [m.dict() for m in all_monologues],
        "message": "Экзаменационная сессия создана. Регламент 2027: Чтение (3 б.) -> Беседа (5 б.) -> Монолог (3 б.) + Грамотность речи (6 б.). Всего 17 баллов.",
    }


@router.get("/{session_id}")
async def get_exam_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_exam_user),
):
    """Получить статус и результаты экзаменационной сессии"""
    await accessible_exam(db, session_id, user)
    result = await db.execute(
        select(ExamSession)
        .options(selectinload(ExamSession.attempts), selectinload(ExamSession.student))
        .where(ExamSession.id == session_id)
    )
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="Сессия экзамена не найдена")

    attempts_data = []
    for att in session.attempts:
        crit = json.loads(att.criteria_json or "{}")
        dsp = json.loads(att.dsp_json or "{}")
        attempts_data.append(
            {
                "id": att.id,
                "task_type": att.task_type,
                "score": att.score,
                "max_score": att.max_score,
                "duration_sec": att.duration_sec,
                "audio_url": f"/recordings/{att.audio_path}" if att.audio_path else None,
                "transcript": att.transcript,
                "criteria": crit,
                "dsp": dsp,
                "feedback": att.feedback,
            }
        )

    scores_breakdown = json.loads(session.scores_json or "{}")
    feedback_data = json.loads(session.feedback_json or "{}")

    return {
        "session_id": session.id,
        "student_name": session.student.full_name if session.student else "Ученик",
        "class_name": session.student.class_name if session.student else "9-й класс",
        "variant_id": session.variant_id,
        "regulation": session.regulation,
        "status": session.status,
        "started_at": session.started_at.isoformat() if session.started_at else None,
        "completed_at": session.completed_at.isoformat() if session.completed_at else None,
        "total_score": session.total_score,
        "max_score": session.max_score,
        "is_passed": session.is_passed,
        "scores_breakdown": scores_breakdown,
        "feedback": feedback_data,
        "full_recording_url": feedback_data.get("full_recording_url"),
        "attempts": attempts_data,
        "teacher_comment": session.teacher_comment,
        "teacher_overridden": session.teacher_overridden,
    }


@router.post("/{session_id}/recording")
async def save_exam_recording(
    session_id: str,
    audio: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
    user: dict = Depends(get_exam_user),
):
    """Сохранить непрерывную запись экзамена без изменения схемы базы."""
    session = await accessible_exam(db, session_id, user, write=True)
    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Передан пустой аудиофайл")
    audio_mime = (audio.content_type or "audio/webm").split(";")[0].lower().strip()
    extension = {"audio/ogg": "ogg", "audio/mp4": "m4a", "audio/wav": "wav"}.get(audio_mime, "webm")
    path = await storage.save_recording(session.id, "full_exam", audio_bytes, extension=extension)
    recording_url = f"/recordings/{path}"
    metadata = json.loads(session.feedback_json or "{}")
    metadata.update(full_recording_url=recording_url, full_recording_mime=audio_mime)
    session.feedback_json = json.dumps(metadata, ensure_ascii=False)
    await db.commit()
    return {"status": "success", "session_id": session.id, "full_recording_url": recording_url}


@router.post("/{session_id}/finalize")
async def finalize_exam_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    ai_evaluator: AIEvaluator = Depends(get_ai_evaluator),
    storage: StorageService = Depends(get_storage_service),
    user: dict = Depends(get_exam_user),
):
    """Завершить экзамен, рассчитать итоговые баллы и грамотность речи (Р1-Р3)"""
    await accessible_exam(db, session_id, user, write=True)
    result = await db.execute(
        select(ExamSession)
        .options(selectinload(ExamSession.attempts), selectinload(ExamSession.student))
        .where(ExamSession.id == session_id)
    )
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="Сессия экзамена не найдена")

    reading_score = 0
    dialogue_score = 0
    monologue_score = 0
    transcripts = []

    for att in session.attempts:
        if att.task_type in {"reading", "dialogue", "monologue"} and (att.transcript or "").strip():
            transcripts.append({"task": att.task_type, "text": att.transcript})

        if att.task_type == "reading":
            reading_score = max(reading_score, att.score)
        elif att.task_type == "dialogue":
            dialogue_score = max(dialogue_score, att.score)
        elif att.task_type == "monologue":
            monologue_score = max(monologue_score, att.score)

    metadata = json.loads(session.feedback_json or "{}")
    # Если не начаты два из трёх заданий, по всем критериям грамотности ставится 0.
    speech_norms_score = 0
    speech_norms_data = {
        "score": 0,
        "max_score": 6,
        "criteria": {
            code: {"score": 0, "max_score": 2}
            for code in ("Р1", "Р2", "Р3")
        },
        "feedback": "Выполнено менее двух заданий: по условию ФИПИ грамотность речи оценивается в 0 баллов.",
    }

    if len({item["task"] for item in transcripts}) >= 2:
        recording_url = metadata.get("full_recording_url", "")
        path = storage.get_file_path(recording_url.removeprefix("/recordings/")) if recording_url else None
        if not path:
            raise HTTPException(status_code=409, detail="Для проверки грамотности, включая орфоэпию, загрузите полную аудиозапись экзамена.")
        if not ai_evaluator.is_available():
            raise HTTPException(status_code=503, detail="AI-сервис недоступен. Результаты сохранены; повторите завершение экзамена позже.")
        try:
            recording_bytes = await asyncio.to_thread(path.read_bytes)
            if not recording_bytes:
                raise ValueError("Полная аудиозапись пуста")
            eval_res = await ai_evaluator.evaluate_speech_norms(
                transcripts, audio_bytes=recording_bytes,
                audio_mime=metadata.get("full_recording_mime", "audio/webm"),
            )
            speech_norms_score = eval_res.get("score")
            if type(speech_norms_score) is not int or not 0 <= speech_norms_score <= 6:
                raise ValueError("AI-сервис не вернул корректную оценку грамотности")
            speech_norms_data = {
                "score": speech_norms_score,
                "max_score": 6,
                "criteria": eval_res.get("criteria", {}),
                "feedback": eval_res.get("feedback", ""),
                "orthoepy_notes": eval_res.get("orthoepy_notes", []),
            }
        except Exception as e:
            logger.warning("Ошибка при оценке грамотности речи: %s", e)
            raise HTTPException(status_code=503, detail="Не удалось проверить грамотность речи. Результаты сохранены; повторите завершение экзамена.") from e

    total_score = reading_score + dialogue_score + monologue_score + speech_norms_score
    is_passed = total_score >= 10

    scores_breakdown = {
        "reading": {"score": reading_score, "max_score": 3, "label": "Задание 1: Чтение текста"},
        "dialogue": {"score": dialogue_score, "max_score": 5, "label": "Задание 2: Беседа по тексту"},
        "monologue": {"score": monologue_score, "max_score": 3, "label": "Задание 3: Монолог"},
        "speech_norms": {"score": speech_norms_score, "max_score": 6, "label": "Грамотность речи (Р1-Р3)"},
        "total": total_score,
        "max_total": 17,
        "pass_threshold": 10,
        "is_passed": is_passed,
    }

    session.total_score = total_score
    session.max_score = 17
    session.is_passed = is_passed
    session.status = "completed"
    session.completed_at = datetime.datetime.utcnow()
    session.scores_json = json.dumps(scores_breakdown, ensure_ascii=False)
    session.feedback_json = json.dumps({**metadata, **speech_norms_data}, ensure_ascii=False)

    await db.commit()
    await db.refresh(session)

    return {
        "session_id": session.id,
        "status": "completed",
        "total_score": total_score,
        "max_score": 17,
        "is_passed": is_passed,
        "verdict": "ЗАЧЕТ" if is_passed else "НЕЗАЧЕТ",
        "scores_breakdown": scores_breakdown,
        "speech_norms": speech_norms_data,
    }

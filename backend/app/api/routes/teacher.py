import json
import logging
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.database import get_db, User, ExamSession, TaskAttempt
from backend.app.api.deps import require_teacher

logger = logging.getLogger("teacher_routes")
router = APIRouter(prefix="/teacher", tags=["teacher"])


class OverrideScoreRequest(BaseModel):
    total_score: int = Field(..., ge=0, le=17)
    teacher_comment: Optional[str] = None


@router.get("/classes")
async def get_teacher_classes(
    db: AsyncSession = Depends(get_db),
    current_teacher: dict = Depends(require_teacher),
):
    """Получить сводную статистику по классам школы"""
    # Список уникальных классов
    result = await db.execute(
        select(User.class_name, func.count(User.id))
        .where(User.role == "student", User.school_id == current_teacher["school_id"], User.class_name.isnot(None))
        .group_by(User.class_name)
    )
    class_stats = []
    for row in result.all():
        c_name, s_count = row[0], row[1]
        # Число сданных экзаменов
        sess_res = await db.execute(
            select(func.count(ExamSession.id), func.sum(ExamSession.is_passed))
            .join(User, User.id == ExamSession.student_id)
            .where(User.role == "student", User.school_id == current_teacher["school_id"],
                   User.class_name == c_name, ExamSession.status == "completed")
        )
        sess_data = sess_res.first()
        total_exams = sess_data[0] or 0
        passed_exams = int(sess_data[1] or 0)
        pass_rate = round((passed_exams / total_exams * 100), 1) if total_exams > 0 else 0.0

        class_stats.append(
            {
                "class_name": c_name,
                "students_count": s_count,
                "total_exams": total_exams,
                "passed_exams": passed_exams,
                "pass_rate_pct": pass_rate,
            }
        )

    return {"classes": class_stats}


@router.get("/sessions")
async def get_teacher_sessions(
    class_name: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_teacher: dict = Depends(require_teacher),
):
    """Журнал экзаменационных сессий для преподавателя с фильтрацией"""
    query = (
        select(ExamSession)
        .join(User, User.id == ExamSession.student_id)
        .where(User.school_id == current_teacher["school_id"], User.role == "student")
        .options(selectinload(ExamSession.student))
        .order_by(ExamSession.started_at.desc())
    )

    if class_name:
        query = query.where(User.class_name == class_name)
    if status:
        query = query.where(ExamSession.status == status)

    result = await db.execute(query)
    sessions = result.scalars().all()

    items = []
    for s in sessions:
        items.append(
            {
                "session_id": s.id,
                "student_id": s.student_id,
                "student_name": s.student.full_name if s.student else "Неизвестный ученик",
                "class_name": s.student.class_name if s.student else "—",
                "variant_id": s.variant_id,
                "started_at": s.started_at.strftime("%d.%m.%Y %H:%M") if s.started_at else "",
                "status": s.status,
                "total_score": s.total_score,
                "max_score": s.max_score,
                "is_passed": s.is_passed,
                "teacher_overridden": s.teacher_overridden,
                "teacher_comment": s.teacher_comment,
            }
        )

    return {"sessions": items, "total": len(items)}


@router.get("/session/{session_id}")
async def get_teacher_session_detail(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_teacher: dict = Depends(require_teacher),
):
    """Детальный протокол экзамена ученика с записями аудио каждого задания"""
    result = await db.execute(
        select(ExamSession)
        .join(User, User.id == ExamSession.student_id)
        .options(
            selectinload(ExamSession.student),
            selectinload(ExamSession.attempts).selectinload(TaskAttempt.dialogue_answers),
        )
        .where(ExamSession.id == session_id, User.school_id == current_teacher["school_id"], User.role == "student")
    )
    s = result.scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail="Экзаменационная работа не найдена")

    attempts_data = []
    for a in s.attempts:
        crit = json.loads(a.criteria_json or "{}")
        dsp = json.loads(a.dsp_json or "{}")
        answers = [
            {
                "question_index": q.question_index,
                "question_text": q.question_text,
                "audio_url": f"/recordings/{q.audio_path}" if q.audio_path else None,
                "transcript": q.transcript,
                "score": q.score,
                "feedback": q.feedback,
            }
            for q in a.dialogue_answers
        ]

        attempts_data.append(
            {
                "id": a.id,
                "task_type": a.task_type,
                "task_id": a.task_id,
                "score": a.score,
                "max_score": a.max_score,
                "duration_sec": a.duration_sec,
                "audio_url": f"/recordings/{a.audio_path}" if a.audio_path else None,
                "transcript": a.transcript,
                "feedback": a.feedback,
                "criteria": crit,
                "dsp": dsp,
                "dialogue_answers": answers,
            }
        )

    return {
        "session_id": s.id,
        "student_name": s.student.full_name if s.student else "—",
        "class_name": s.student.class_name if s.student else "—",
        "variant_id": s.variant_id,
        "started_at": s.started_at.strftime("%d.%m.%Y %H:%M") if s.started_at else "",
        "completed_at": s.completed_at.strftime("%d.%m.%Y %H:%M") if s.completed_at else "",
        "status": s.status,
        "total_score": s.total_score,
        "max_score": s.max_score,
        "is_passed": s.is_passed,
        "scores_breakdown": json.loads(s.scores_json or "{}"),
        "feedback": json.loads(s.feedback_json or "{}"),
        "teacher_comment": s.teacher_comment,
        "teacher_overridden": s.teacher_overridden,
        "attempts": attempts_data,
    }


@router.post("/session/{session_id}/override")
async def override_teacher_score(
    session_id: str,
    req: OverrideScoreRequest,
    db: AsyncSession = Depends(get_db),
    current_teacher: dict = Depends(require_teacher),
):
    """Корректировка баллов и вердикта преподавателем вручную"""
    result = await db.execute(
        select(ExamSession).join(User, User.id == ExamSession.student_id)
        .where(ExamSession.id == session_id, User.school_id == current_teacher["school_id"], User.role == "student")
    )
    s = result.scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail="Сессия не найдена")

    s.total_score = req.total_score
    s.is_passed = req.total_score >= 10
    s.teacher_overridden = True
    s.teacher_comment = req.teacher_comment

    await db.commit()
    await db.refresh(s)

    return {
        "status": "success",
        "message": f"Оценка изменена преподавателем: {s.total_score}/17 ({'ЗАЧЕТ' if s.is_passed else 'НЕЗАЧЕТ'})",
        "total_score": s.total_score,
        "is_passed": s.is_passed,
    }

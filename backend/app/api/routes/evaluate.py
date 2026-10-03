import json
import logging
from dataclasses import asdict
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import get_db, TaskAttempt, DialogueAnswer, ExamSession
from backend.app.api.deps import (
    get_task_repository,
    get_ai_evaluator,
    get_dsp_analyzer,
    get_storage_service,
)
from backend.app.services.task_repository import TaskRepository
from backend.app.services.ai_evaluator import AIEvaluator, AIConnectionError
from backend.app.services.dsp_analyzer import DSPAnalyzer
from backend.app.services.storage_service import StorageService

logger = logging.getLogger("evaluate_route")
router = APIRouter(prefix="/evaluate", tags=["evaluate"])


@router.post("/reading")
async def evaluate_reading_task(
    task_id: int = Form(...),
    session_id: Optional[str] = Form(None),
    audio: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    repo: TaskRepository = Depends(get_task_repository),
    ai_evaluator: AIEvaluator = Depends(get_ai_evaluator),
    dsp_analyzer: DSPAnalyzer = Depends(get_dsp_analyzer),
    storage: StorageService = Depends(get_storage_service),
):
    """Оценивание Задания 1: Выразительное чтение вслух (макс 3 балла, Ч1-Ч3)"""
    try:
        task = repo.get_task("reading", task_id)
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Текст для чтения не найден: {e}")

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Передан пустой аудиофайл")

    mime_type = audio.content_type or "audio/webm"

    # 1. Сохранение аудиозаписи
    save_session = session_id or "practice_reading"
    audio_path = await storage.save_recording(save_session, f"reading_{task_id}", audio_bytes)

    # 2. Вызов AI Evaluator (Gemini) без моков
    try:
        ai_res = await ai_evaluator.evaluate_reading(
            audio_bytes=audio_bytes,
            audio_mime=mime_type,
            task_content=task.content,
            task_instructions=task.instructions,
        )
    except AIConnectionError as e:
        logger.error(f"Сбой связи с ИИ при проверке чтения: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Нет подключения к AI-сервису: {str(e)}",
        )
    except Exception as e:
        logger.error(f"Непредвиденная ошибка при вызове ИИ: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Ошибка анализа аудио через ИИ: {str(e)}",
        )

    transcript = ai_res.get("transcript", "")

    # 3. Честный акустический анализ (DSP)
    dsp_res = dsp_analyzer.analyze(
        audio_bytes=audio_bytes,
        task_content=task.content,
        transcript=transcript,
        mime_type=mime_type,
        task_type="reading",
    )
    dsp_data = asdict(dsp_res)

    # 4. Сохранение в сессию экзамена (если передана)
    if session_id:
        attempt = TaskAttempt(
            session_id=session_id,
            task_type="reading",
            task_id=task_id,
            audio_path=audio_path,
            duration_sec=dsp_res.total_duration_sec,
            transcript=transcript,
            score=ai_res.get("score", 0),
            max_score=3,
            criteria_json=json.dumps(ai_res.get("criteria", {}), ensure_ascii=False),
            dsp_json=json.dumps(dsp_data, ensure_ascii=False),
            feedback=ai_res.get("feedback", ""),
        )
        db.add(attempt)
        await db.commit()

    return {
        "status": "success",
        "task_type": "reading",
        "score": ai_res.get("score", 0),
        "max_score": 3,
        "transcript": transcript,
        "spoken_word_count": ai_res.get("spoken_word_count", 0),
        "criteria": ai_res.get("criteria", {}),
        "feedback": ai_res.get("feedback", ""),
        "orthoepy_notes": ai_res.get("orthoepy_notes", []),
        "dsp": dsp_data,
        "audio_url": f"/recordings/{audio_path}",
    }


@router.post("/dialogue-step")
async def evaluate_dialogue_step(
    variant_id: int = Form(...),
    question_index: int = Form(...),
    question_text: str = Form(...),
    session_id: Optional[str] = Form(None),
    audio: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    repo: TaskRepository = Depends(get_task_repository),
    ai_evaluator: AIEvaluator = Depends(get_ai_evaluator),
    dsp_analyzer: DSPAnalyzer = Depends(get_dsp_analyzer),
    storage: StorageService = Depends(get_storage_service),
):
    """Пошаговое оценивание одного вопроса беседы (Задание 2, макс 1 балл за вопрос)"""
    try:
        reading_task = repo.get_task("reading", variant_id)
        task_content = reading_task.content
    except Exception:
        task_content = ""

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Передан пустой аудиофайл")

    mime_type = audio.content_type or "audio/webm"
    save_session = session_id or "practice_dialogue"
    audio_path = await storage.save_recording(save_session, f"dialogue_q{question_index}", audio_bytes)

    # Вызов Gemini для оценки конкретного ответа
    try:
        ai_res = await ai_evaluator.evaluate_dialogue_question(
            audio_bytes=audio_bytes,
            audio_mime=mime_type,
            task_content=task_content,
            question_index=question_index,
            question_text=question_text,
        )
    except AIConnectionError as e:
        logger.error(f"Сбой связи с ИИ при проверке вопроса беседы: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Нет подключения к AI-сервису: {str(e)}",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка проверки ответа: {e}")

    transcript = ai_res.get("transcript", "")
    dsp_res = dsp_analyzer.analyze(
        audio_bytes=audio_bytes,
        transcript=transcript,
        mime_type=mime_type,
        task_type="dialogue",
    )

    # Если есть активная сессия экзамена, сохраняем ответ
    if session_id:
        # Ищем или создаем попытку задания dialogue в сессии
        res = await db.execute(
            select(TaskAttempt).where(
                TaskAttempt.session_id == session_id, TaskAttempt.task_type == "dialogue"
            )
        )
        attempt = res.scalar_one_or_none()
        if not attempt:
            attempt = TaskAttempt(
                session_id=session_id,
                task_type="dialogue",
                task_id=variant_id,
                audio_path=audio_path,
                duration_sec=dsp_res.total_duration_sec,
                transcript=f"В{question_index}: {transcript}\n",
                score=ai_res.get("score", 0),
                max_score=5,
                criteria_json="{}",
                dsp_json=json.dumps(asdict(dsp_res), ensure_ascii=False),
                feedback=f"Ответ на вопрос {question_index}: {ai_res.get('feedback', '')}\n",
            )
            db.add(attempt)
            await db.commit()
            await db.refresh(attempt)
        else:
            attempt.score += ai_res.get("score", 0)
            attempt.duration_sec += dsp_res.total_duration_sec
            attempt.transcript += f"В{question_index}: {transcript}\n"
            attempt.feedback += f"Вопрос {question_index}: {ai_res.get('feedback', '')}\n"
            await db.commit()

        # Сохраняем индивидуальный ответ на вопрос
        answer_rec = DialogueAnswer(
            attempt_id=attempt.id,
            question_index=question_index,
            question_text=question_text,
            audio_path=audio_path,
            transcript=transcript,
            score=ai_res.get("score", 0),
            feedback=ai_res.get("feedback", ""),
        )
        db.add(answer_rec)
        await db.commit()

    return {
        "status": "success",
        "question_index": question_index,
        "score": ai_res.get("score", 0),
        "max_score": 1,
        "transcript": transcript,
        "feedback": ai_res.get("feedback", ""),
        "audio_url": f"/recordings/{audio_path}",
    }


@router.post("/monologue")
async def evaluate_monologue_task(
    theme_id: int = Form(...),
    theme_title: str = Form(...),
    theme_type: str = Form("photo"),
    session_id: Optional[str] = Form(None),
    audio: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    repo: TaskRepository = Depends(get_task_repository),
    ai_evaluator: AIEvaluator = Depends(get_ai_evaluator),
    dsp_analyzer: DSPAnalyzer = Depends(get_dsp_analyzer),
    storage: StorageService = Depends(get_storage_service),
):
    """Оценивание Задания 3: Монологическое высказывание (макс 3 балла, М1-М2)"""
    try:
        mono_item = repo.get_task("monologue", theme_id)
        task_content = mono_item.content
    except Exception:
        task_content = theme_title

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Передан пустой аудиофайл")

    mime_type = audio.content_type or "audio/webm"
    save_session = session_id or "practice_monologue"
    audio_path = await storage.save_recording(save_session, f"monologue_t{theme_id}", audio_bytes)

    # Вызов Gemini без моков
    try:
        ai_res = await ai_evaluator.evaluate_monologue(
            audio_bytes=audio_bytes,
            audio_mime=mime_type,
            theme_title=theme_title,
            task_content=task_content,
            theme_type=theme_type,
        )
    except AIConnectionError as e:
        logger.error(f"Сбой связи с ИИ при проверке монолога: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Нет подключения к AI-сервису: {str(e)}",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ошибка проверки монолога: {e}")

    transcript = ai_res.get("transcript", "")
    dsp_res = dsp_analyzer.analyze(
        audio_bytes=audio_bytes,
        task_content=task_content,
        transcript=transcript,
        mime_type=mime_type,
        task_type="monologue",
    )
    dsp_data = asdict(dsp_res)

    if session_id:
        attempt = TaskAttempt(
            session_id=session_id,
            task_type="monologue",
            task_id=theme_id,
            theme_id=theme_id,
            audio_path=audio_path,
            duration_sec=dsp_res.total_duration_sec,
            transcript=transcript,
            score=ai_res.get("score", 0),
            max_score=3,
            criteria_json=json.dumps(ai_res.get("criteria", {}), ensure_ascii=False),
            dsp_json=json.dumps(dsp_data, ensure_ascii=False),
            feedback=ai_res.get("feedback", ""),
        )
        db.add(attempt)
        await db.commit()

    return {
        "status": "success",
        "task_type": "monologue",
        "score": ai_res.get("score", 0),
        "max_score": 3,
        "transcript": transcript,
        "spoken_word_count": ai_res.get("spoken_word_count", 0),
        "criteria": ai_res.get("criteria", {}),
        "feedback": ai_res.get("feedback", ""),
        "dsp": dsp_data,
        "audio_url": f"/recordings/{audio_path}",
    }

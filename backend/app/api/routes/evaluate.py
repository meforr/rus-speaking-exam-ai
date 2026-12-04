import asyncio
import json
import logging
import uuid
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
    get_exam_user_optional,
    accessible_exam,
)
from backend.app.services.task_repository import TaskRepository
from backend.app.services.ai_evaluator import AIEvaluator, AIConnectionError
from backend.app.services.dsp_analyzer import (
    DSPAnalyzer, AudioDecodeError, AudioAnalysisUnavailableError,
)
from backend.app.services.storage_service import StorageService

logger = logging.getLogger("evaluate_route")
router = APIRouter(prefix="/evaluate", tags=["evaluate"])


async def _save_session_attempt(db: AsyncSession, session_id: str, task_type: str, **values):
    """Повтор отправки заменяет результат задания в этой сессии."""
    result = await db.execute(
        select(TaskAttempt)
        .where(TaskAttempt.session_id == session_id, TaskAttempt.task_type == task_type)
        .order_by(TaskAttempt.created_at.desc())
    )
    attempts = list(result.scalars())
    if attempts:
        attempt = attempts[0]
        # Удаляем дубли прежних отправок, чтобы finalize не выбрал старый максимум.
        for duplicate in attempts[1:]:
            await db.delete(duplicate)
    else:
        attempt = TaskAttempt(session_id=session_id, task_type=task_type)
        db.add(attempt)
    for name, value in values.items():
        setattr(attempt, name, value)
    await db.commit()


async def _audio_operation(operation, **kwargs):
    try:
        return await asyncio.to_thread(operation, **kwargs)
    except AudioDecodeError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except AudioAnalysisUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


def _no_speech_result(criteria_limits):
    return {
        "score": 0, "transcript": "", "spoken_word_count": 0,
        "feedback": "Речь в записи не обнаружена. Проверьте микрофон и запишите ответ заново.",
        "criteria": {code: {"score": 0, "max_score": limit} for code, limit in criteria_limits.items()},
        "orthoepy_notes": [],
    }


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
    user: Optional[dict] = Depends(get_exam_user_optional),
):
    """Оценивание Задания 1: Выразительное чтение вслух (макс 3 балла, Ч1-Ч3)"""
    if session_id:
        if not user:
            raise HTTPException(status_code=401, detail="Требуется авторизация")
        await accessible_exam(db, session_id, user, write=True)
    try:
        task = repo.get_task("reading", task_id)
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Текст для чтения не найден: {e}")

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Передан пустой аудиофайл")

    mime_type = audio.content_type or "audio/webm"

    # 1. Сохранение аудиозаписи
    save_session = session_id or f"practice_{uuid.uuid4().hex}"
    audio_path = await storage.save_recording(save_session, f"reading_{task_id}", audio_bytes)

    # Наличие речи проверяется до отправки записи и текста в AI.
    inspection = await _audio_operation(
        dsp_analyzer.inspect_audio, audio_bytes=audio_bytes, mime_type=mime_type,
    )
    no_speech = not inspection.speech_detected
    if no_speech:
        ai_res = _no_speech_result({"Ч1": 1, "Ч2": 1, "Ч3": 1})
    else:
        # 2. Вызов AI Evaluator (Gemini) без моков
        try:
            ai_res = await ai_evaluator.evaluate_reading(
                audio_bytes=audio_bytes,
                audio_mime=mime_type,
                task_content=task.content,
                task_instructions=task.instructions,
                practice=not session_id,
            )
        except AIConnectionError as e:
            logger.error(f"Сбой связи с ИИ при проверке чтения: {e}")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(e),
            )
        except Exception as e:
            logger.error(f"Непредвиденная ошибка при вызове ИИ: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Ошибка анализа аудио через ИИ: {str(e)}",
            )

    transcript = ai_res.get("transcript", "")

    # 3. Честный акустический анализ (DSP)
    dsp_res = await _audio_operation(
        dsp_analyzer.analyze, inspection=inspection,
        audio_bytes=audio_bytes,
        task_content=task.content,
        transcript=transcript,
        mime_type=mime_type,
        task_type="reading",
    )
    dsp_data = asdict(dsp_res)

    # 4. Сохранение в сессию экзамена (если передана)
    if session_id:
        await _save_session_attempt(
            db, session_id, "reading",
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

    return {
        "status": "no_speech" if no_speech else "success",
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
    user: Optional[dict] = Depends(get_exam_user_optional),
):
    """Пошаговое оценивание одного вопроса беседы (Задание 2, макс 1 балл за вопрос)"""
    if session_id:
        if not user:
            raise HTTPException(status_code=401, detail="Требуется авторизация")
        await accessible_exam(db, session_id, user, write=True)
    try:
        reading_task = repo.get_task("reading", variant_id)
        task_content = reading_task.content
        dialogue_task = repo.get_task("dialogue", variant_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    canonical_question = next(
        (question for question in (dialogue_task.questions or []) if question.index == question_index), None
    )
    if canonical_question is None:
        raise HTTPException(status_code=422, detail="Номер вопроса должен быть от 1 до 5 и присутствовать в варианте")
    question_text = canonical_question.text
    if session_id:
        session = await db.get(ExamSession, session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Сессия экзамена не найдена")
        if session.variant_id != variant_id:
            raise HTTPException(status_code=422, detail="Вариант вопроса не совпадает с вариантом сессии")

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Передан пустой аудиофайл")

    mime_type = audio.content_type or "audio/webm"
    save_session = session_id or f"practice_{uuid.uuid4().hex}"
    audio_path = await storage.save_recording(save_session, f"dialogue_q{question_index}", audio_bytes)

    # Наличие речи проверяется до отправки записи и текста в AI.
    inspection = await _audio_operation(
        dsp_analyzer.inspect_audio, audio_bytes=audio_bytes, mime_type=mime_type,
    )
    no_speech = not inspection.speech_detected
    if no_speech:
        ai_res = _no_speech_result({f"Д{question_index}": 1})
    else:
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
                detail=str(e),
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Ошибка проверки ответа: {e}")

    transcript = ai_res.get("transcript", "")
    dsp_res = await _audio_operation(
        dsp_analyzer.analyze, inspection=inspection,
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
                duration_sec=0,
                transcript="",
                score=0,
                max_score=5,
                criteria_json="{}",
                dsp_json=json.dumps(asdict(dsp_res), ensure_ascii=False),
                feedback="",
            )
            db.add(attempt)
            await db.flush()

        answer_result = await db.execute(
            select(DialogueAnswer).where(DialogueAnswer.attempt_id == attempt.id)
        )
        # Повторная отправка заменяет ответ, а не добавляет баллы повторно.
        answers_by_index = {}
        for answer in answer_result.scalars():
            if answer.question_index in answers_by_index:
                await db.delete(answer)
            else:
                answers_by_index[answer.question_index] = answer
        answer_rec = answers_by_index.get(question_index)
        if answer_rec is None:
            answer_rec = DialogueAnswer(attempt_id=attempt.id, question_index=question_index)
            answers_by_index[question_index] = answer_rec
            db.add(answer_rec)
        answer_rec.question_text = question_text
        answer_rec.audio_path = audio_path
        answer_rec.transcript = transcript
        answer_rec.score = ai_res.get("score", 0)
        answer_rec.feedback = ai_res.get("feedback", "")

        answers = sorted(answers_by_index.values(), key=lambda answer: answer.question_index)
        attempt.score = sum(answer.score for answer in answers)
        attempt.transcript = "\n".join(
            f"В{answer.question_index}: {answer.transcript}" for answer in answers if (answer.transcript or "").strip()
        )
        attempt.feedback = "\n".join(f"Вопрос {answer.question_index}: {answer.feedback}" for answer in answers)
        attempt.audio_path = audio_path
        dsp_data = json.loads(attempt.dsp_json or "{}")
        per_question_dsp = dsp_data.get("answers", {})
        per_question_dsp[str(question_index)] = asdict(dsp_res)
        attempt.duration_sec = sum(item.get("total_duration_sec", 0) for item in per_question_dsp.values())
        attempt.dsp_json = json.dumps({"answers": per_question_dsp, "total_duration_sec": attempt.duration_sec}, ensure_ascii=False)
        criteria = json.loads(attempt.criteria_json or "{}")
        criteria[f"Д{question_index}"] = {"score": answer_rec.score, "max_score": 1, "comment": answer_rec.feedback}
        attempt.criteria_json = json.dumps(criteria, ensure_ascii=False)
        await db.commit()

    return {
        "status": "no_speech" if no_speech else "success",
        "question_index": question_index,
        "dsp": asdict(dsp_res),
        "criteria": ai_res.get("criteria", {}),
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
    user: Optional[dict] = Depends(get_exam_user_optional),
):
    """Оценивание Задания 3: Монологическое высказывание (макс 3 балла, М1-М2)"""
    if session_id:
        if not user:
            raise HTTPException(status_code=401, detail="Требуется авторизация")
        await accessible_exam(db, session_id, user, write=True)
    try:
        mono_item = repo.get_task("monologue", theme_id)
        task_content = mono_item.content
    except Exception:
        task_content = theme_title

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Передан пустой аудиофайл")

    mime_type = audio.content_type or "audio/webm"
    save_session = session_id or f"practice_{uuid.uuid4().hex}"
    audio_path = await storage.save_recording(save_session, f"monologue_t{theme_id}", audio_bytes)

    # Наличие речи проверяется до отправки записи и текста в AI.
    inspection = await _audio_operation(
        dsp_analyzer.inspect_audio, audio_bytes=audio_bytes, mime_type=mime_type,
    )
    no_speech = not inspection.speech_detected
    if no_speech:
        ai_res = _no_speech_result({"М1": 2, "М2": 1})
    else:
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
                detail=str(e),
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Ошибка проверки монолога: {e}")

    transcript = ai_res.get("transcript", "")
    dsp_res = await _audio_operation(
        dsp_analyzer.analyze, inspection=inspection,
        audio_bytes=audio_bytes,
        task_content=task_content,
        transcript=transcript,
        mime_type=mime_type,
        task_type="monologue",
    )
    dsp_data = asdict(dsp_res)

    if session_id:
        await _save_session_attempt(
            db, session_id, "monologue",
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

    return {
        "status": "no_speech" if no_speech else "success",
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

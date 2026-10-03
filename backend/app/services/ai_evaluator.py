import asyncio
import json
import logging
from typing import Dict, Any, Optional, List

from google import genai
from google.genai import types

from backend.app.core.config import settings
from backend.app.prompts.fipi_2027 import (
    FIPI_2027_SYSTEM_PROMPT,
    get_reading_prompt_2027,
    get_dialogue_question_prompt_2027,
    get_monologue_prompt_2027,
    get_speech_norms_prompt_2027,
)

logger = logging.getLogger("ai_evaluator")


class AIConnectionError(Exception):
    """Исключение при отсутствии соединения с Google Gemini API или сетевых ошибках"""
    pass


class AIEvaluator:
    """Сервис строгой проверки устных ответов по регламенту ФИПИ 2027 через Google Gemini API."""

    def __init__(self):
        self.client: Optional[genai.Client] = None
        self.model_name: str = settings.gemini_model
        self.available: bool = False
        self.init_error: Optional[str] = None
        self._init_client()

    def _init_client(self):
        api_key = settings.gemini_api_key
        if not api_key:
            self.init_error = "Ключ GEMINI_API_KEY не задан в .env файле."
            logger.warning(self.init_error)
            self.available = False
            return

        api_key_clean = api_key.strip()
        if len(api_key_clean) < 15:
            self.init_error = f"Некорректный GEMINI_API_KEY (длина {len(api_key_clean)})."
            logger.warning(self.init_error)
            self.available = False
            return

        try:
            proxy_url = settings.get_proxy_url()
            http_options = None
            if proxy_url:
                logger.info(f"Инициализация Gemini клиента с прокси: {proxy_url.split('@')[-1]}")
                http_options = types.HttpOptions(client_args={"proxy": proxy_url})

            self.client = genai.Client(api_key=api_key_clean, http_options=http_options)
            self.available = True
            self.init_error = None
            logger.info(f"Google Gemini клиент успешно инициализирован. Модель: {self.model_name}")
        except Exception as e:
            self.init_error = f"Ошибка инициализации Gemini Client: {str(e)}"
            logger.error(self.init_error)
            self.client = None
            self.available = False

    def is_available(self) -> bool:
        return self.available

    def _ensure_client_ready(self):
        if not self.available or self.client is None:
            self._init_client()
            if not self.available or self.client is None:
                raise AIConnectionError(
                    f"Нет подключения к AI-сервису: {self.init_error or 'Клиент Gemini не инициализирован.'}"
                )

    async def evaluate_reading(
        self,
        audio_bytes: bytes,
        audio_mime: str,
        task_content: str,
        task_instructions: str = "",
    ) -> Dict[str, Any]:
        """Оценивание Задания 1: Выразительное чтение вслух (макс 3 балла)"""
        user_prompt = get_reading_prompt_2027(task_content, task_instructions)
        return await self._call_gemini_audio(audio_bytes, audio_mime, user_prompt, max_score=3)

    async def evaluate_dialogue_question(
        self,
        audio_bytes: bytes,
        audio_mime: str,
        task_content: str,
        question_index: int,
        question_text: str,
    ) -> Dict[str, Any]:
        """Оценивание одного вопроса беседы Задания 2 (макс 1 балл)"""
        user_prompt = get_dialogue_question_prompt_2027(task_content, question_index, question_text)
        return await self._call_gemini_audio(audio_bytes, audio_mime, user_prompt, max_score=1)

    async def evaluate_monologue(
        self,
        audio_bytes: bytes,
        audio_mime: str,
        theme_title: str,
        task_content: str,
        theme_type: str = "photo",
    ) -> Dict[str, Any]:
        """Оценивание Задания 3: Монологическое высказывание (макс 3 балла)"""
        user_prompt = get_monologue_prompt_2027(theme_title, task_content, theme_type)
        return await self._call_gemini_audio(audio_bytes, audio_mime, user_prompt, max_score=3)

    async def evaluate_speech_norms(self, transcripts: List[Dict[str, str]]) -> Dict[str, Any]:
        """Сквозная оценка грамотности речи за весь экзамен (Р1-Р3, макс 6 баллов) с автоповтором при перегрузке"""
        self._ensure_client_ready()
        user_prompt = get_speech_norms_prompt_2027(transcripts)
        contents = f"{FIPI_2027_SYSTEM_PROMPT}\n\n{user_prompt}"

        generation_config = {
            "temperature": 0.1,
            "response_mime_type": "application/json",
        }

        max_retries = 3
        last_error = None
        for attempt in range(1, max_retries + 1):
            try:
                response = self.client.models.generate_content(
                    model=self.model_name,
                    contents=contents,
                    config=generation_config,
                )
                return self._parse_json(response.text, default_max=6)
            except Exception as e:
                last_error = e
                err_str = str(e)
                if ("503" in err_str or "UNAVAILABLE" in err_str or "429" in err_str) and attempt < max_retries:
                    wait_sec = attempt * 3
                    logger.warning(f"Сервер Gemini временно перегружен (503/429). Повтор через {wait_sec} сек (попытка {attempt}/{max_retries})...")
                    await asyncio.sleep(wait_sec)
                    continue
                logger.error(f"Ошибка при оценке грамотности речи в Gemini: {e}")
                raise AIConnectionError(f"Нет подключения к AI-сервису при проверке грамотности: {str(e)}")

    async def _call_gemini_audio(
        self,
        audio_bytes: bytes,
        audio_mime: str,
        user_prompt: str,
        max_score: int,
    ) -> Dict[str, Any]:
        """Прямой вызов Google Gemini с передачей аудиофайла без моков (с автоповтором при перегрузке)"""
        self._ensure_client_ready()

        if not audio_bytes:
            raise ValueError("Передан пустой аудиофайл.")

        normalized_mime = (audio_mime or "audio/webm").split(";")[0].strip().lower()
        if normalized_mime.startswith("audio/webm"):
            normalized_mime = "audio/webm"

        contents = [
            FIPI_2027_SYSTEM_PROMPT,
            user_prompt,
            types.Part.from_bytes(data=audio_bytes, mime_type=normalized_mime),
        ]

        generation_config = {
            "temperature": 0.2,
            "response_mime_type": "application/json",
        }

        max_retries = 3
        last_error = None
        for attempt in range(1, max_retries + 1):
            try:
                logger.info(f"Отправка запроса к Gemini ({self.model_name}) [попытка {attempt}/{max_retries}], аудио {len(audio_bytes)} байт...")
                response = self.client.models.generate_content(
                    model=self.model_name,
                    contents=contents,
                    config=generation_config,
                )

                result = self._parse_json(response.text, default_max=max_score)
                logger.info(f"Ответ Gemini получен: балл {result.get('score')}/{result.get('max_score')}")
                return result

            except Exception as e:
                last_error = e
                err_str = str(e)
                if ("503" in err_str or "UNAVAILABLE" in err_str or "429" in err_str) and attempt < max_retries:
                    wait_sec = attempt * 3
                    logger.warning(f"Сервер Gemini перегружен (503/429). Повтор через {wait_sec} сек (попытка {attempt}/{max_retries})...")
                    await asyncio.sleep(wait_sec)
                    continue

                error_msg = str(e)
                logger.error(f"Сбой запроса к Gemini API: {error_msg}")
                raise AIConnectionError(f"Нет подключения к AI-сервису: {error_msg}")

    def _parse_json(self, text: str, default_max: int = 3) -> Dict[str, Any]:
        cleaned = text.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        if cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

        try:
            data = json.loads(cleaned)
            if "score" not in data:
                data["score"] = 0
            if "max_score" not in data:
                data["max_score"] = default_max
            return data
        except json.JSONDecodeError as err:
            logger.error(f"Не удалось распарсить JSON ответа Gemini: {err}\nСырой ответ: {text}")
            raise AIConnectionError(f"Ошибка формата данных от AI-сервиса: ответ не является валидным JSON.")

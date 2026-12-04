import asyncio
import json
import logging
import random
from typing import Dict, Any, Optional, List

from google import genai
from google.genai import types, errors

from backend.app.core.config import settings
from backend.app.services.qwen_client import AITUNNEL_MODEL, QwenClient, QwenAPIError
from backend.app.prompts.fipi_2027 import (
    FIPI_2027_SYSTEM_PROMPT,
    get_reading_prompt_2027,
    get_dialogue_question_prompt_2027,
    get_monologue_prompt_2027,
    get_speech_norms_prompt_2027,
)

logger = logging.getLogger("ai_evaluator")
RETRY_DELAYS_SEC = (2, 4, 8, 16)
RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
CRITERIA = {
    "Ч1": (1, "Интонация"), "Ч2": (1, "Темп чтения"), "Ч3": (1, "Искажения слов"),
    **{f"Д{i}": (1, f"Ответ на вопрос {i}") for i in range(1, 6)},
    "М1": (2, "Выполнение коммуникативной задачи"), "М2": (1, "Логичность монолога"),
    "Р1": (2, "Орфоэпические нормы"), "Р2": (2, "Грамматические нормы"),
    "Р3": (2, "Речевые нормы"),
}


class AIConnectionError(Exception):
    """Ошибка настройки, запроса или ответа AI-провайдера."""
    pass


class AIEvaluator:
    """Сервис строгой проверки устных ответов по регламенту ФИПИ 2027 через выбранный AI-провайдер."""

    def __init__(self):
        self.client: Optional[genai.Client | QwenClient] = None
        self.provider = settings.ai_provider
        self.provider_name, self.model_name = {
            "qwen": ("Qwen (Alibaba Model Studio)", settings.qwen_model),
            "aitunnel": ("Qwen (AITUNNEL)", AITUNNEL_MODEL),
            "gemini": ("Google Gemini", settings.gemini_model),
        }[self.provider]
        self.available: bool = False
        self.init_error: Optional[str] = None
        self._init_client()

    def _init_client(self):
        if self.provider in ("qwen", "aitunnel"):
            try:
                if self.provider == "aitunnel":
                    self.client = QwenClient(
                        settings.aitunnel_api_key, "https://api.aitunnel.ru/v1", self.model_name,
                        aitunnel=True,
                    )
                else:
                    self.client = QwenClient(settings.qwen_api_key, settings.qwen_base_url, self.model_name, settings.get_proxy_url())
                self.available = True
                self.init_error = None
            except ValueError as exc:
                self.client = None
                self.available = False
                self.init_error = str(exc)
            return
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
            # JSON-ответы нужны всем проверкам. Не полагаемся на версию по умолчанию SDK.
            http_options = types.HttpOptions(
                api_version="v1beta", timeout=60000,
                # Повторами управляет один общий цикл, без умножения попыток в SDK.
                retry_options=types.HttpRetryOptions(attempts=1),
            )
            if proxy_url:
                logger.info(f"Инициализация Gemini клиента с прокси: {proxy_url.split('@')[-1]}")
                http_options.client_args = {"proxy": proxy_url}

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
                    f"Не удалось настроить AI-сервис: {self.init_error or 'AI-клиент не инициализирован.'}"
                )

    async def _generate_content(self, contents, config):
        """Ограниченные повторы только временных ошибок, с увеличением пауз."""
        for attempt in range(len(RETRY_DELAYS_SEC) + 1):
            try:
                if isinstance(self.client, QwenClient):
                    audio = contents[2].inline_data
                    return await asyncio.to_thread(
                        self.client.generate_content, system_prompt=contents[0], user_prompt=contents[1],
                        audio_bytes=audio.data, audio_mime=audio.mime_type,
                        temperature=config.get("temperature", 0.2),
                    )
                return await asyncio.to_thread(
                    self.client.models.generate_content,
                    model=self.model_name, contents=contents, config=config,
                )
            except (errors.APIError, QwenAPIError) as error:
                if error.code not in RETRYABLE_STATUS_CODES:
                    if isinstance(error, QwenAPIError):
                        raise AIConnectionError(str(error)) from error
                    raise
                if attempt == len(RETRY_DELAYS_SEC):
                    logger.warning("AI %s недоступен после %s попыток: HTTP %s",
                                   self.model_name, attempt + 1, error.code)
                    message = (
                        "AI-сервис временно ограничил запросы. Повторите проверку позже."
                        if error.code == 429 else
                        "AI-сервис временно недоступен или перегружен. Повторите проверку через минуту."
                    )
                    raise AIConnectionError(message) from error
                delay = RETRY_DELAYS_SEC[attempt] + random.uniform(0, 1)
                logger.warning("AI HTTP %s: повтор %s/4 через %.1f с",
                               error.code, attempt + 1, delay)
                await asyncio.sleep(delay)

    async def evaluate_reading(
        self,
        audio_bytes: bytes,
        audio_mime: str,
        task_content: str,
        task_instructions: str = "",
        *,
        practice: bool = False,
    ) -> Dict[str, Any]:
        """Оценивание Задания 1: Выразительное чтение вслух (макс 3 балла)"""
        user_prompt = get_reading_prompt_2027(task_content, task_instructions, practice=practice)
        result = await self._call_gemini_audio(audio_bytes, audio_mime, user_prompt, max_score=3)
        result = self._validate_result(result, ("Ч1", "Ч2", "Ч3"))
        if practice:
            major_omissions = result.pop("major_omissions", None)
            if type(major_omissions) is not bool:
                raise AIConnectionError("Не удалось проверить, полностью ли прочитан текст. Повторите проверку.")
            if major_omissions:
                result["score"] = 0
                result["feedback"] = "Вы пропустили значительную часть текста. Чтение не засчитано. Попробуйте прочитать текст целиком."
                for criterion in result["criteria"].values():
                    criterion["score"] = 0
                    criterion["comment"] = "Чтение не засчитано из-за большого пропуска текста."
        return result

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
        result = await self._call_gemini_audio(audio_bytes, audio_mime, user_prompt, max_score=1)
        return self._validate_result(result, (f"Д{question_index}",))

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
        result = await self._call_gemini_audio(audio_bytes, audio_mime, user_prompt, max_score=3)
        result = self._validate_result(result, ("М1", "М2"))
        phrases = result.get("phrase_count")
        errors_count = result.get("factual_error_count")
        if any(type(value) is not int or value < 0 for value in (phrases, errors_count)):
            raise AIConnectionError("AI-сервис не вернул количество фраз и фактических ошибок монолога")
        expected_m1 = 0 if errors_count >= 2 or phrases < 5 else (2 if phrases >= 10 else 1)
        if result["criteria"]["М1"]["score"] != expected_m1:
            raise AIConnectionError("Оценка М1 не соответствует количеству фраз и фактических ошибок")
        if expected_m1 == 0 and result["criteria"]["М2"]["score"] != 0:
            raise AIConnectionError("При М1 = 0 оценка М2 должна быть равна 0")
        return result

    async def evaluate_speech_norms(
        self, transcripts: List[Dict[str, str]],
        audio_bytes: Optional[bytes] = None, audio_mime: str = "audio/webm",
    ) -> Dict[str, Any]:
        """Сквозная оценка грамотности речи за весь экзамен (Р1-Р3, макс 6 баллов) с автоповтором при перегрузке"""
        self._ensure_client_ready()
        user_prompt = get_speech_norms_prompt_2027(transcripts)
        if not audio_bytes:
            raise ValueError("Для проверки орфоэпии нужна полная аудиозапись экзамена")
        contents = [
            FIPI_2027_SYSTEM_PROMPT, user_prompt,
            types.Part.from_bytes(data=audio_bytes, mime_type=audio_mime.split(";")[0].strip()),
        ]

        generation_config = {
            "temperature": 0.1,
            "response_mime_type": "application/json",
        }

        try:
            response = await self._generate_content(contents, generation_config)
            result = self._parse_json(response.text, default_max=6)
            return self._validate_result(result, ("Р1", "Р2", "Р3"), require_transcript=False)
        except AIConnectionError:
            raise
        except Exception as e:
            logger.error(f"Ошибка при оценке грамотности речи в AI: {e}")
            raise AIConnectionError(f"Не удалось проверить грамотность речи: {str(e)}") from e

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

        try:
            logger.info("Отправка запроса к %s (%s), аудио %s байт", self.provider_name, self.model_name, len(audio_bytes))
            response = await self._generate_content(contents, generation_config)
            result = self._parse_json(response.text, default_max=max_score)
            logger.info(f"Ответ AI получен: балл {result.get('score')}/{result.get('max_score')}")
            return result
        except AIConnectionError:
            raise
        except Exception as e:
            logger.error("Сбой запроса к AI API: %s", e)
            raise AIConnectionError(f"Ошибка AI-сервиса: {e}") from e

    def _validate_result(self, data, codes, require_transcript=True):
        """Проверить полный набор критериев до сохранения оценки в БД."""
        maximum = sum(CRITERIA[code][0] for code in codes)
        if (type(data.get("score")) is not int or not 0 <= data["score"] <= maximum
                or type(data.get("max_score", maximum)) is not int
                or data.get("max_score", maximum) != maximum):
            raise AIConnectionError("AI-сервис вернул некорректный итоговый балл или максимум")
        for field in (("transcript", "feedback") if require_transcript else ("feedback",)):
            if not isinstance(data.get(field), str):
                raise AIConnectionError(f"Поле {field} в ответе AI должно быть строкой")
        if require_transcript:
            word_count = data.get("spoken_word_count")
            if type(word_count) is not int or word_count < 0:
                raise AIConnectionError("AI-сервис не вернул корректное количество произнесённых слов")
        criteria = data.get("criteria")
        if not isinstance(criteria, dict) or set(criteria) != set(codes):
            raise AIConnectionError("AI-сервис вернул неполный или неверный набор критериев")
        for code in codes:
            item = criteria[code]
            limit, name = CRITERIA[code]
            if (not isinstance(item, dict) or type(item.get("score")) is not int
                    or not 0 <= item["score"] <= limit
                    or type(item.get("max_score", limit)) is not int
                    or item.get("max_score", limit) != limit
                    or not isinstance(item.get("comment"), str) or not item["comment"].strip()):
                raise AIConnectionError(f"AI-сервис вернул некорректную оценку или пояснение {code}")
            item.update(name=name, max_score=limit)
        total = sum(criteria[code]["score"] for code in codes)
        if self.provider == "aitunnel":
            data["score"] = total
        elif total != data["score"]:
            raise AIConnectionError("Сумма баллов по критериям не совпадает с итоговой оценкой")
        data["max_score"] = maximum
        return data

    def _parse_json(self, text: str, default_max: int = 3) -> Dict[str, Any]:
        if not isinstance(text, str) or not text.strip():
            raise AIConnectionError("AI-сервис вернул пустой ответ вместо JSON")
        cleaned = text.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        if cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

        try:
            def unique_object(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise AIConnectionError(f"Повторяющийся ключ в JSON ответа AI: {key}")
                    result[key] = value
                return result

            def invalid_constant(value):
                raise AIConnectionError(f"Недопустимое значение в JSON ответа AI: {value}")

            data = json.loads(cleaned, object_pairs_hook=unique_object, parse_constant=invalid_constant)
            if not isinstance(data, dict) or type(data.get("score")) is not int or not 0 <= data["score"] <= default_max:
                raise AIConnectionError("AI-сервис не вернул корректный балл за задание")
            if type(data.get("max_score", default_max)) is not int or data.get("max_score", default_max) != default_max:
                raise AIConnectionError("AI-сервис вернул неверный максимальный балл")
            data["max_score"] = default_max
            return data
        except json.JSONDecodeError as err:
            logger.error("AI-сервис вернул неверный JSON: %s", err)
            raise AIConnectionError(f"Ошибка формата данных от AI-сервиса: ответ не является валидным JSON.")

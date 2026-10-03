import logging
import os
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

from backend.app.core.config import settings

logger = logging.getLogger("storage_service")


class StorageBackend(ABC):
    @abstractmethod
    async def save_audio(
        self, session_id: str, task_name: str, file_bytes: bytes, extension: str = "webm"
    ) -> str:
        """Сохранить аудио и вернуть относительный URI или URL файла"""
        pass

    @abstractmethod
    def get_local_path(self, storage_path: str) -> Optional[Path]:
        """Получить локальный путь к файлу для чтения (если поддерживается)"""
        pass


class LocalStorageBackend(StorageBackend):
    def __init__(self, base_dir: Optional[Path] = None):
        self.base_dir = base_dir or settings.recordings_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    async def save_audio(
        self, session_id: str, task_name: str, file_bytes: bytes, extension: str = "webm"
    ) -> str:
        # Папка сессии
        clean_session_id = "".join(c for c in session_id if c.isalnum() or c in "-_")
        session_folder = self.base_dir / clean_session_id
        session_folder.mkdir(parents=True, exist_ok=True)

        # Имя файла: task_timestamp.ext
        timestamp = int(time.time() * 1000)
        clean_task = "".join(c for c in task_name if c.isalnum() or c in "-_")
        filename = f"{clean_task}_{timestamp}.{extension}"
        file_path = session_folder / filename

        with open(file_path, "wb") as f:
            f.write(file_bytes)

        # Относительный путь для БД
        relative_path = f"{clean_session_id}/{filename}"
        logger.info(f"Аудио сохранено: {file_path} ({len(file_bytes)} байт)")
        return relative_path

    def get_local_path(self, storage_path: str) -> Optional[Path]:
        path = self.base_dir / storage_path
        if path.exists() and path.is_file():
            return path
        return None


class StorageService:
    def __init__(self, backend: Optional[StorageBackend] = None):
        self.backend = backend or LocalStorageBackend()

    async def save_recording(
        self, session_id: str, task_name: str, audio_bytes: bytes, extension: str = "webm"
    ) -> str:
        return await self.backend.save_audio(session_id, task_name, audio_bytes, extension)

    def get_file_path(self, storage_path: str) -> Optional[Path]:
        return self.backend.get_local_path(storage_path)


storage_service = StorageService()

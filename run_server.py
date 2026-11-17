#!/usr/bin/env python
"""
Точка входа для запуска веб-тренажера устного собеседования (Регламент ФИПИ 2027).
Запускает модульный FastAPI бэкенд (backend.app.main:app).
"""
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backend.app.core.config import settings
import uvicorn

if __name__ == "__main__":
    host = settings.host
    port = settings.port

    print(f"================================================================")
    print(f"  Интеллектуальный веб-тренажер устного собеседования (ФИПИ 2027)")
    print(f"  Запуск сервера: http://{host}:{port}")
    if settings.get_proxy_url():
        print("  Сетевой прокси: включён")
    print(f"================================================================")

    uvicorn.run(
        "backend.app.main:app",
        host=host,
        port=port,
        reload=True,
        log_level="info",
    )

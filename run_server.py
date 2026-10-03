#!/usr/bin/env python
"""
Точка входа для запуска веб-тренажера устного собеседования (Регламент ФИПИ 2027).
Запускает модульный FastAPI бэкенд (backend.app.main:app).
"""
import os
import sys
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

# Загрузка переменных окружения из .env
load_dotenv(BASE_DIR / ".env", override=True)

# Настройка системных прокси из переменных окружения (если указаны)
http_proxy = os.getenv("HTTP_PROXY") or os.getenv("http_proxy")
https_proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
all_proxy = os.getenv("ALL_PROXY") or os.getenv("all_proxy")

if http_proxy:
    os.environ["HTTP_PROXY"] = http_proxy
    os.environ["http_proxy"] = http_proxy
if https_proxy:
    os.environ["HTTPS_PROXY"] = https_proxy
    os.environ["https_proxy"] = https_proxy
if all_proxy:
    os.environ["ALL_PROXY"] = all_proxy
    os.environ["all_proxy"] = all_proxy

import uvicorn

if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", 8000))

    print(f"================================================================")
    print(f"  Интеллектуальный веб-тренажер устного собеседования (ФИПИ 2027)")
    print(f"  Запуск сервера: http://{host}:{port}")
    if https_proxy:
        print(f"  Сетевой прокси: {https_proxy}")
    print(f"================================================================")

    uvicorn.run(
        "backend.app.main:app",
        host=host,
        port=port,
        reload=True,
        log_level="info",
    )

#!/usr/bin/env bash
set -euo pipefail

# Запуск из любой рабочей директории, включая пути с пробелами.
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "Для обработки аудиозаписей нужен FFmpeg. На Arch Linux: sudo pacman -S ffmpeg" >&2
    exit 1
fi

if [[ ! -x .venv/bin/python ]]; then
    python_bin="${PYTHON_BIN:-python3}"
    if ! command -v "$python_bin" >/dev/null 2>&1; then
        echo "Не найден Python. На Arch Linux установите его: sudo pacman -S python" >&2
        exit 1
    fi
    "$python_bin" -m venv .venv
fi

.venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Нужен Python 3.11 или новее.")'

echo "Подготовка зависимостей в .venv..."
if ! .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt; then
    echo "Не удалось установить зависимости. Проверьте подключение к PyPI и повторите ./start.sh." >&2
    exit 1
fi

echo "Откройте в браузере адрес сервера, указанный ниже. Для остановки нажмите Ctrl+C."
exec .venv/bin/python run_server.py

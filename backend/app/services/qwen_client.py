"""Qwen-Omni Chat Completions: исходное аудио и потоковый текстовый ответ."""
import base64
import json
import shutil
import subprocess
import time
from types import SimpleNamespace
from urllib import error, parse, request

MAX_BASE64_BYTES = 9_900_000


class QwenAPIError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class QwenClient:
    def __init__(self, api_key, base_url, model, proxy=None):
        parsed = parse.urlsplit(base_url)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or '{' in base_url):
            raise ValueError('Задайте QWEN_BASE_URL: полный HTTPS API Host из кабинета Model Studio, без шаблонов.')
        if not api_key or not api_key.strip():
            raise ValueError('Задайте DASHSCOPE_API_KEY в .env.')
        if proxy and parse.urlsplit(proxy).scheme not in ('http', 'https'):
            raise ValueError('Для Qwen используйте HTTP(S)-прокси или PROXY_ENABLED=false.')
        self.api_key = api_key.strip()
        self.url = base_url.rstrip('/') + '/chat/completions'
        self.model = model
        self.opener = request.build_opener(request.ProxyHandler({'https': proxy} if proxy else {}))

    @staticmethod
    def encode_audio(audio_bytes, audio_mime):
        mime = audio_mime.split(';')[0].lower().strip()
        formats = {'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/mpeg': 'mp3', 'audio/mp3': 'mp3'}
        if mime in formats and 4 * ((len(audio_bytes) + 2) // 3) < MAX_BASE64_BYTES:
            return base64.b64encode(audio_bytes).decode('ascii'), formats[mime]
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise ValueError('Для отправки браузерного аудио в Qwen установите FFmpeg и добавьте его в PATH.')
        for bitrate in ('64k', '32k'):
            try:
                result = subprocess.run(
                    [ffmpeg, '-hide_banner', '-loglevel', 'error', '-i', 'pipe:0', '-vn',
                     '-ac', '1', '-ar', '24000', '-codec:a', 'libmp3lame', '-b:a', bitrate,
                     '-f', 'mp3', 'pipe:1'], input=audio_bytes, capture_output=True, timeout=60,
                )
            except subprocess.TimeoutExpired as exc:
                raise ValueError('Подготовка аудио для Qwen заняла слишком много времени.') from exc
            if result.returncode or not result.stdout:
                raise ValueError('Не удалось подготовить аудио для Qwen. Проверьте запись и FFmpeg.')
            encoded = base64.b64encode(result.stdout).decode('ascii')
            if len(encoded) < MAX_BASE64_BYTES:
                return encoded, 'mp3'
        raise ValueError('Запись слишком велика для передачи Qwen через Base64. Сократите длительность записи.')

    def generate_content(self, *, system_prompt, user_prompt, audio_bytes, audio_mime, temperature):
        if not audio_bytes:
            raise ValueError('Передан пустой аудиофайл.')
        encoded, audio_format = self.encode_audio(audio_bytes, audio_mime)
        payload = {
            'model': self.model,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': [
                    {'type': 'text', 'text': user_prompt + '\nВерните только JSON по заданной схеме, без Markdown.'},
                    {'type': 'input_audio', 'input_audio': {
                        'data': f'data:audio/{audio_format};base64,{encoded}', 'format': audio_format,
                    }},
                ]},
            ],
            'modalities': ['text'], 'stream': True, 'stream_options': {'include_usage': True},
            'temperature': temperature, 'max_tokens': 4096,
        }
        if self.model.startswith('qwen3.8-omni'):
            payload['reasoning_effort'] = 'none'
        else:
            payload['enable_thinking'] = False
        req = request.Request(self.url, data=json.dumps(payload).encode('utf-8'), headers={
            'Authorization': f'Bearer {self.api_key}', 'Content-Type': 'application/json',
            'Accept': 'text/event-stream',
        })
        try:
            with self.opener.open(req, timeout=60) as response:
                return self.read_stream(response)
        except error.HTTPError as exc:
            code = exc.code
            exc.close()
            messages = {
                400: 'Qwen отклонил запрос. Проверьте модель Omni, API Host и доступность аудиовхода.',
                401: 'Qwen: ключ не принят. Проверьте DASHSCOPE_API_KEY и регион API Host.',
                403: 'Qwen: нет доступа. Проверьте права ключа, активацию модели и биллинг.',
                404: 'Qwen: модель или API Host не найдены. Проверьте QWEN_MODEL и QWEN_BASE_URL.',
                413: 'Qwen: превышен допустимый размер аудиозаписи.',
                429: 'Qwen: превышен лимит запросов или квота.',
            }
            raise QwenAPIError(code, messages.get(code, f'Сервис Qwen вернул HTTP {code}.')) from None
        except (error.URLError, TimeoutError, OSError):
            raise QwenAPIError(503, 'Нет соединения с Qwen. Проверьте сеть, API Host и настройки прокси.') from None

    @staticmethod
    def read_stream(response):
        chunks = []
        total = 0
        finished = False
        deadline = time.monotonic() + 180
        while True:
            if time.monotonic() > deadline:
                raise QwenAPIError(504, 'Qwen не завершил ответ за отведённое время.')
            line = response.readline(1_048_577)
            if not line:
                break
            total += len(line)
            if total > 1_048_576:
                raise QwenAPIError(502, 'Qwen вернул слишком большой ответ.')
            if not line.startswith(b'data:'):
                continue
            data = line[5:].strip()
            if data == b'[DONE]':
                break
            if not data:
                continue
            try:
                event = json.loads(data)
                if event.get('error'):
                    raise QwenAPIError(502, 'Qwen сообщил об ошибке во время генерации ответа.')
                for choice in event.get('choices') or []:
                    if choice.get('finish_reason') == 'stop':
                        finished = True
                    elif choice.get('finish_reason'):
                        raise QwenAPIError(502, 'Qwen прервал ответ. Попробуйте повторить проверку.')
                    content = choice.get('delta', {}).get('content')
                    if content:
                        if not isinstance(content, str):
                            raise ValueError()
                        chunks.append(content)
            except (ValueError, TypeError, AttributeError, KeyError):
                raise QwenAPIError(502, 'Qwen вернул некорректный поток ответа.') from None
        if not finished or not chunks:
            raise QwenAPIError(502, 'Qwen не вернул полный ответ. Повторите проверку.')
        return SimpleNamespace(text=''.join(chunks))

"""Qwen-Omni Chat Completions: исходное аудио и потоковый текстовый ответ."""
import base64
import io
import json
import shutil
import subprocess
import time
import wave
from types import SimpleNamespace
from urllib import error, parse, request
from websockets.exceptions import InvalidStatus, WebSocketException
from websockets.sync.client import connect

MAX_BASE64_BYTES = 9_900_000
REALTIME_MODEL = 'qwen3.8-omni-flash-realtime'
AITUNNEL_MODEL = 'qwen3.8-omni-flash'
PCM_BYTES_PER_SECOND = 32_000
REALTIME_AUDIO_LIMIT = 600


class QwenAPIError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class QwenClient:
    def __init__(self, api_key, base_url, model, proxy=None, *, aitunnel=False):
        parsed = parse.urlsplit(base_url)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or '{' in base_url):
            raise ValueError('Задайте QWEN_BASE_URL: полный HTTPS API Host из кабинета Model Studio, без шаблонов.')
        if not api_key or not api_key.strip():
            key_name = 'AITUNNEL_API_KEY' if aitunnel else 'DASHSCOPE_API_KEY'
            raise ValueError(f'Задайте {key_name} в .env.')
        if proxy and parse.urlsplit(proxy).scheme not in ('http', 'https'):
            raise ValueError('Для Qwen используйте HTTP(S)-прокси или PROXY_ENABLED=false.')
        self.api_key = api_key.strip()
        self.url = base_url.rstrip('/') + '/chat/completions'
        self.model = model
        self.aitunnel = aitunnel
        self.opener = request.build_opener(request.ProxyHandler({'https': proxy} if proxy else {}))
        self.proxy = proxy
        self.realtime_url = parse.urlunsplit((
            'wss', parsed.netloc, '/api-ws/v1/realtime', parse.urlencode({'model': model}), '',
        ))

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
        if self.model == REALTIME_MODEL:
            return self.generate_realtime(system_prompt, user_prompt, audio_bytes)
        if self.aitunnel:
            audio_parts = self.aitunnel_audio_parts(audio_bytes, audio_mime)
        else:
            encoded, audio_format = self.encode_audio(audio_bytes, audio_mime)
            audio_parts = [{'data': f'data:audio/{audio_format};base64,{encoded}', 'format': audio_format}]
        payload = {
            'model': self.model,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': [
                    {'type': 'text', 'text': user_prompt + '\nВерните только JSON по заданной схеме, без Markdown.'},
                    *({'type': 'input_audio', 'input_audio': part} for part in audio_parts),
                ]},
            ],
            'modalities': ['text'], 'stream': True, 'stream_options': {'include_usage': True},
            'temperature': temperature, 'max_tokens': 4096,
        }
        if self.aitunnel:
            payload.pop('stream_options')
            payload.pop('modalities')
            payload['stream'] = False
        if self.model.startswith('qwen3.8-omni'):
            payload['reasoning_effort'] = 'none'
        else:
            payload['enable_thinking'] = False
        req = request.Request(self.url, data=json.dumps(payload).encode('utf-8'), headers={
            'Authorization': f'Bearer {self.api_key}', 'Content-Type': 'application/json',
            'Accept': 'application/json' if self.aitunnel else 'text/event-stream',
        })
        try:
            with self.opener.open(req, timeout=60) as response:
                return self.read_aitunnel_response(response) if self.aitunnel else self.read_stream(response)
        except error.HTTPError as exc:
            if self.aitunnel:
                try:
                    raise self.aitunnel_error(exc.code, exc)
                finally:
                    exc.close()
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
            if self.aitunnel:
                raise QwenAPIError(503, 'Нет соединения с AITUNNEL. Повторите проверку позже.') from None
            raise QwenAPIError(503, 'Нет соединения с Qwen. Проверьте сеть, API Host и настройки прокси.') from None

    @staticmethod
    def aitunnel_audio_parts(audio_bytes, audio_mime):
        # WAV проверен на живом API: с MP3 модель вернула пустую расшифровку.
        chunk_bytes = 225 * PCM_BYTES_PER_SECOND
        max_seconds = 1100
        if audio_mime.split(';', 1)[0].lower().strip() in ('audio/wav', 'audio/x-wav') and len(audio_bytes) <= chunk_bytes:
            return [{'data': base64.b64encode(audio_bytes).decode('ascii'), 'format': 'wav'}]
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise ValueError('Для отправки записи в AITUNNEL установите FFmpeg.')
        try:
            result = subprocess.run(
                [ffmpeg, '-hide_banner', '-loglevel', 'error', '-i', 'pipe:0',
                 '-t', str(max_seconds + 1), '-vn', '-ac', '1', '-ar', '16000',
                 '-f', 's16le', 'pipe:1'], input=audio_bytes, capture_output=True, timeout=60,
            )
        except subprocess.TimeoutExpired:
            raise ValueError('Подготовка аудио для AITUNNEL заняла слишком много времени.') from None
        if result.returncode or not result.stdout:
            raise ValueError('Не удалось декодировать запись для AITUNNEL.')
        if len(result.stdout) > max_seconds * PCM_BYTES_PER_SECOND:
            raise ValueError('Запись слишком длинная для одного запроса AITUNNEL.')
        parts = []
        for offset in range(0, len(result.stdout), chunk_bytes):
            output = io.BytesIO()
            with wave.open(output, 'wb') as wav:
                wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                wav.writeframes(result.stdout[offset:offset + chunk_bytes])
            parts.append({'data': base64.b64encode(output.getvalue()).decode('ascii'), 'format': 'wav'})
        return parts

    @staticmethod
    def aitunnel_error(status, response):
        messages = {
            400: 'AITUNNEL отклонил запрос на проверку аудио.',
            401: 'AITUNNEL не принял ключ. Проверьте AITUNNEL_API_KEY.',
            402: 'Проверьте баланс и бюджет ключа в кабинете AITUNNEL.',
            403: 'Ключ AITUNNEL не имеет доступа к модели.',
            404: 'Модель Qwen Omni недоступна в каталоге AITUNNEL.',
            413: 'Запись превышает допустимый размер для AITUNNEL.',
            429: 'Достигнут лимит запросов AITUNNEL. Повторите проверку позже.',
        }
        if status == 402:
            try:
                kind = json.loads(response.read(8192))['error']['type']
            except (ValueError, KeyError, TypeError):
                kind = None
            if kind == 'budget_exceeded':
                return QwenAPIError(status, 'Исчерпан бюджет ключа AITUNNEL. Проверьте лимит ключа в кабинете.')
            if kind == 'insufficient_balance':
                return QwenAPIError(status, 'Недостаточно средств на балансе AITUNNEL.')
        return QwenAPIError(status, messages.get(status, f'AITUNNEL вернул HTTP {status}.'))

    @staticmethod
    def read_aitunnel_response(response):
        body = response.read(1_048_577)
        if len(body) > 1_048_576:
            raise QwenAPIError(502, 'AITUNNEL вернул слишком большой ответ.')
        try:
            choice = json.loads(body)['choices'][0]
            content = choice['message']['content']
            if choice['finish_reason'] == 'stop' and isinstance(content, str) and content.strip():
                return SimpleNamespace(text=content)
        except (ValueError, KeyError, IndexError, TypeError):
            pass
        raise QwenAPIError(502, 'AITUNNEL не вернул полный текст проверки.')

    @staticmethod
    def realtime_event(ws, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        event = json.loads(ws.recv(timeout=remaining))
        if event.get('type') == 'error' or ('type' not in event and 'code' in event):
            code = (event.get('error') or event).get('code')
            messages = {
                'Arrearage': 'Проверьте баланс и задолженность в Alibaba Cloud.',
                'AccessDenied.Unpurchased': 'Проверьте активацию Model Studio и завершение регистрации.',
                'AllocationQuota.FreeTierOnly': 'Проверьте настройку Free Quota Only в Model Studio.',
            }
            if code in messages:
                raise QwenAPIError(403, f'Qwen Realtime ({code}): {messages[code]}')
            raise QwenAPIError(400, 'Qwen Realtime отклонил запрос. Проверьте доступ к модели в Model Studio.')
        return event

    def generate_realtime(self, system_prompt, user_prompt, audio_bytes):
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise ValueError('Для проверки через Qwen Realtime установите FFmpeg.')
        try:
            pcm = subprocess.run(
                [ffmpeg, '-hide_banner', '-loglevel', 'error', '-i', 'pipe:0',
                 '-t', str(REALTIME_AUDIO_LIMIT + 1), '-vn', '-ac', '1', '-ar', '16000',
                 '-f', 's16le', 'pipe:1'], input=audio_bytes, capture_output=True, timeout=60,
            )
        except subprocess.TimeoutExpired:
            raise ValueError('Подготовка аудио для Qwen заняла слишком много времени.') from None
        if pcm.returncode or not pcm.stdout:
            raise ValueError('Не удалось подготовить аудио для Qwen Realtime.')
        if len(pcm.stdout) > REALTIME_AUDIO_LIMIT * PCM_BYTES_PER_SECOND:
            raise ValueError('Qwen Realtime принимает до 10 минут записи за одну проверку.')

        try:
            with connect(
                self.realtime_url, proxy=self.proxy, open_timeout=15, close_timeout=3,
                additional_headers={'Authorization': f'Bearer {self.api_key}'},
            ) as ws:
                deadline = time.monotonic() + 120

                def send(event_type, **data):
                    ws.send(json.dumps({'type': event_type, **data}))

                def wait_for(event_type):
                    while self.realtime_event(ws, deadline)['type'] != event_type:
                        pass

                wait_for('session.created')
                send('session.update', session={
                    'modalities': ['text'], 'input_audio_format': 'pcm', 'turn_detection': None,
                    'instructions': f'{system_prompt}\n\n{user_prompt}\n\nВерните только JSON по заданной схеме, без Markdown.',
                })
                wait_for('session.updated')
                for offset in range(0, len(pcm.stdout), PCM_BYTES_PER_SECOND):
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    chunk = pcm.stdout[offset:offset + PCM_BYTES_PER_SECOND]
                    send('input_audio_buffer.append', audio=base64.b64encode(chunk).decode('ascii'))
                send('input_audio_buffer.commit')
                wait_for('input_audio_buffer.committed')
                send('response.create')

                chunks = []
                size = 0
                while True:
                    event = self.realtime_event(ws, deadline)
                    if event['type'] == 'response.text.delta':
                        delta = event['delta']
                        size += len(delta)
                        if size > 1_048_576:
                            raise QwenAPIError(502, 'Qwen Realtime вернул слишком большой ответ.')
                        chunks.append(delta)
                    elif event['type'] == 'response.done':
                        if event['response']['status'] != 'completed' or not chunks:
                            raise QwenAPIError(502, 'Qwen Realtime не вернул полный ответ.')
                        return SimpleNamespace(text=''.join(chunks))
        except InvalidStatus as exc:
            code = exc.response.status_code
            raise QwenAPIError(code, f'Qwen Realtime отклонил соединение (HTTP {code}).') from None
        except TimeoutError:
            raise QwenAPIError(504, 'Qwen Realtime не ответил вовремя.') from None
        except (OSError, WebSocketException):
            raise QwenAPIError(503, 'Соединение с Qwen Realtime прервалось.') from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise QwenAPIError(502, 'Qwen Realtime вернул некорректный ответ.') from None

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

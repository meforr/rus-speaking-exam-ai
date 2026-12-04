import asyncio
import base64
import io
import json
import math
import shutil
import struct
import subprocess
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
import wave

from backend.app.core.config import settings
from backend.app.services.ai_evaluator import AIEvaluator, AIConnectionError
from backend.app.services.qwen_client import QwenClient, QwenAPIError, REALTIME_MODEL


def stream(text, finish='stop'):
    pieces = [text[:7], text[7:]]
    events = [{'choices': [{'delta': {'reasoning_content': 'not the answer'}}]}]
    events.extend({'choices': [{'delta': {'content': piece}}]} for piece in pieces)
    events.append({'choices': [{'delta': {}, 'finish_reason': finish}]})
    events.append({'choices': [], 'usage': {'total_tokens': 10}})
    return io.BytesIO(b''.join(b'data: ' + json.dumps(e, ensure_ascii=False).encode() + b'\n\n' for e in events) + b'data: [DONE]\n\n')


class FakeOpener:
    def __init__(self, text):
        self.text = text
        self.sent = None

    def open(self, req, timeout):
        self.sent = req
        return stream(self.text)


class QwenChecks(unittest.TestCase):
    def test_large_reading_omissions_invalidate_only_practice(self):
        grade = {
            'score': 2, 'max_score': 3, 'transcript': 'Начало текста.', 'spoken_word_count': 2,
            'feedback': 'Замечание об искажении слова.',
            'criteria': {code: {'score': score, 'max_score': 1, 'comment': 'Комментарий.'}
                         for code, score in (('Ч1', 1), ('Ч2', 1), ('Ч3', 0))},
        }
        with patch.object(settings, 'ai_provider', 'qwen'), patch.object(settings, 'qwen_api_key', 'fake-test-key'), patch.object(settings, 'qwen_base_url', 'https://example.test/v1'), patch.object(settings, 'proxy_enabled', False), patch.object(settings, 'qwen_model', 'qwen3.8-omni-flash'):
            evaluator = AIEvaluator()
        fake = FakeOpener(json.dumps({**grade, 'major_omissions': True}))
        evaluator.client.opener = fake
        args = (b'wave-sample', 'audio/wav', 'Начало текста. Далее идёт остальной текст.')

        rejected = asyncio.run(evaluator.evaluate_reading(*args, practice=True))
        self.assertIn('major_omissions', json.loads(fake.sent.data)['messages'][1]['content'][0]['text'])
        self.assertEqual(rejected['score'], 0)
        self.assertTrue(all(item['score'] == 0 for item in rejected['criteria'].values()))
        self.assertIn('пропустили значительную часть', rejected['feedback'])

        exam = asyncio.run(evaluator.evaluate_reading(*args))
        self.assertNotIn('major_omissions', json.loads(fake.sent.data)['messages'][1]['content'][0]['text'])
        self.assertEqual(exam['score'], 2)

        fake.text = json.dumps({**grade, 'major_omissions': False})
        self.assertEqual(asyncio.run(evaluator.evaluate_reading(*args, practice=True))['score'], 2)
        fake.text = json.dumps(grade)
        with self.assertRaisesRegex(AIConnectionError, 'полностью ли прочитан текст'):
            asyncio.run(evaluator.evaluate_reading(*args, practice=True))

    def test_aitunnel_sends_raw_audio_and_validates_grading(self):
        grade = {'score': 2, 'max_score': 3, 'transcript': 'Проверка.', 'feedback': 'Хорошо.',
                 'spoken_word_count': 1, 'criteria': {
                     code: {'score': 1, 'max_score': 1, 'comment': 'Выполнено.'}
                     for code in ('Ч1', 'Ч2', 'Ч3')
                 }}
        reply = {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(grade)}}]}
        with patch.object(settings, 'ai_provider', 'aitunnel'), patch.object(settings, 'aitunnel_api_key', 'fake-tunnel-key'):
            evaluator = AIEvaluator()
        opener = MagicMock()
        opener.open.return_value = io.BytesIO(json.dumps(reply).encode())
        evaluator.client.opener = opener
        result = asyncio.run(evaluator.evaluate_reading(b'wave-sample', 'audio/wav', 'Проверка.'))
        self.assertEqual(result['score'], 3)
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, 'https://api.aitunnel.ru/v1/chat/completions')
        self.assertEqual(req.get_header('Authorization'), 'Bearer fake-tunnel-key')
        body = json.loads(req.data)
        self.assertEqual(body['model'], 'qwen3.8-omni-flash')
        self.assertEqual(body['messages'][1]['content'][1]['input_audio'], {
            'data': base64.b64encode(b'wave-sample').decode(), 'format': 'wav',
        })
        self.assertFalse(body['stream'])
        opener.open.side_effect = HTTPError(req.full_url, 402, 'Payment Required', {}, io.BytesIO(
            b'{"error":{"type":"budget_exceeded","message":"private response"}}'
        ))
        with self.assertRaisesRegex(AIConnectionError, 'бюджет ключа AITUNNEL'):
            asyncio.run(evaluator.evaluate_reading(b'wave-sample', 'audio/wav', 'Проверка.'))

    def test_full_audio_payload_and_shared_criteria_validation(self):
        result = {'score': 3, 'max_score': 3, 'transcript': 'Тестовая речь.', 'feedback': 'Замечаний нет.',
                  'spoken_word_count': 2, 'criteria': {c: {'score': 1, 'max_score': 1, 'comment': 'Выполнено.'} for c in ('Ч1', 'Ч2', 'Ч3')}}
        with patch.object(settings, 'ai_provider', 'qwen'), patch.object(settings, 'qwen_api_key', 'fake-test-key'), patch.object(settings, 'qwen_base_url', 'https://example.test/compatible-mode/v1'), patch.object(settings, 'proxy_enabled', False), patch.object(settings, 'qwen_model', 'qwen3.8-omni-flash'):
            evaluator = AIEvaluator()
        fake = FakeOpener(json.dumps(result, ensure_ascii=False))
        evaluator.client.opener = fake
        value = asyncio.run(evaluator.evaluate_reading(b'wave-sample', 'audio/wav', 'Тестовая речь.'))
        self.assertEqual(value['score'], 3)
        body = json.loads(fake.sent.data)
        self.assertEqual(body['model'], 'qwen3.8-omni-flash')
        self.assertEqual(body['reasoning_effort'], 'none')
        self.assertEqual(body['modalities'], ['text'])
        audio = body['messages'][1]['content'][1]['input_audio']
        self.assertEqual(base64.b64decode(audio['data'].split(',', 1)[1]), b'wave-sample')
        self.assertEqual(audio['format'], 'wav')
        self.assertTrue(body['stream'])
        self.assertEqual(fake.sent.full_url, 'https://example.test/compatible-mode/v1/chat/completions')
        norms = {'score': 6, 'max_score': 6, 'feedback': 'Замечаний нет.',
                 'criteria': {c: {'score': 2, 'max_score': 2, 'comment': 'Выполнено.'} for c in ('Р1', 'Р2', 'Р3')}}
        fake.text = json.dumps(norms)
        value = asyncio.run(evaluator.evaluate_speech_norms([{'task': 'reading', 'text': 'Речь'}], audio_bytes=b'full-exam', audio_mime='audio/wav'))
        self.assertEqual(value['score'], 6)
        sent_audio = json.loads(fake.sent.data)['messages'][1]['content'][1]['input_audio']['data']
        self.assertEqual(base64.b64decode(sent_audio.split(',', 1)[1]), b'full-exam')
        # Неверная оценка провайдера не проходит общую проверку и не становится результатом.
        result['criteria']['Ч1']['score'] = 0
        fake.text = json.dumps(result)
        with self.assertRaises(AIConnectionError):
            asyncio.run(evaluator.evaluate_reading(b'wave-sample', 'audio/wav', 'Текст'))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg is required')
    def test_realtime_audio_and_account_denial(self):
        client = QwenClient('fake-key', 'https://example.test/compatible-mode/v1', REALTIME_MODEL)
        audio = io.BytesIO()
        pcm = bytes(32000)
        with wave.open(audio, 'wb') as wav:
            wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            wav.writeframes(pcm)
        args = dict(system_prompt='Критерии', user_prompt='Текст задания',
                    audio_bytes=audio.getvalue(), audio_mime='audio/wav', temperature=0.2)
        ws = MagicMock()
        events = [
            {'type': 'session.created'}, {'type': 'session.updated'},
            {'type': 'input_audio_buffer.committed'},
            {'type': 'response.text.delta', 'delta': '{"score":'},
            {'type': 'response.text.delta', 'delta': '1}'},
            {'type': 'response.done', 'response': {'status': 'completed'}},
        ]
        with patch('backend.app.services.qwen_client.connect') as connect:
            connect.return_value.__enter__.return_value = ws
            ws.recv.side_effect = map(json.dumps, events)
            self.assertEqual(client.generate_content(**args).text, '{"score":1}')
            sent = [json.loads(call.args[0]) for call in ws.send.call_args_list]
            self.assertEqual([event['type'] for event in sent], [
                'session.update', 'input_audio_buffer.append', 'input_audio_buffer.commit', 'response.create',
            ])
            self.assertEqual(base64.b64decode(sent[1]['audio']), pcm)
            ws.recv.side_effect = [json.dumps(events[0]), '{"code":"AccessDenied.Unpurchased"}']
            with self.assertRaisesRegex(QwenAPIError, 'AccessDenied.Unpurchased'):
                client.generate_content(**args)

    def test_stream_rejects_truncated_filtered_or_invalid_response(self):
        for response in (io.BytesIO(b'data: {"choices": [{"delta": {"content": "partial"}}]}\n'),
                         stream('{}', finish='length'), io.BytesIO(b'data: not-json\n'),
                         io.BytesIO(b'data: {"error":{"message":"redacted"}}\n')):
            with self.subTest(), self.assertRaises(QwenAPIError):
                QwenClient.read_stream(response)
        self.assertEqual(QwenClient.read_stream(stream('{"score": 1}')).text, '{"score": 1}')

    def test_settings_validation_and_safe_auth_error(self):
        for url in ('http://example.test', 'https://{WorkspaceId}.test', 'https://user:pass@example.test', ''):
            with self.subTest(url=url), self.assertRaises(ValueError):
                QwenClient('test-key', url, 'qwen3.8-omni-flash')
        with self.assertRaises(ValueError):
            QwenClient('test-key', 'https://example.test', 'qwen3.8-omni-flash', 'socks5://localhost:1')
        client = QwenClient('test-key', 'https://example.test/v1', 'qwen3.8-omni-flash')
        with patch.object(client.opener, 'open', side_effect=HTTPError('redacted', 401, 'sensitive-body', {}, None)):
            with self.assertRaises(QwenAPIError) as caught:
                client.generate_content(system_prompt='system', user_prompt='prompt', audio_bytes=b'audio', audio_mime='audio/wav', temperature=.1)
        self.assertEqual(caught.exception.code, 401)
        self.assertNotIn('sensitive-body', str(caught.exception))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_real_browser_audio_conversion_and_size_fallback(self):
        buffer = io.BytesIO()
        with wave.open(buffer, 'wb') as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b''.join(struct.pack('<h', int(10000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(16000)))
        browser_audio = subprocess.run([shutil.which('ffmpeg'), '-loglevel', 'error', '-i', 'pipe:0', '-c:a', 'libopus', '-f', 'webm', 'pipe:1'], input=buffer.getvalue(), capture_output=True, check=True).stdout
        encoded, fmt = QwenClient.encode_audio(browser_audio, 'audio/webm;codecs=opus')
        self.assertEqual(fmt, 'mp3')
        self.assertGreater(len(base64.b64decode(encoded)), 1000)
        with self.assertRaises(ValueError):
            QwenClient.encode_audio(b'invalid audio', 'audio/webm')
        [part] = QwenClient.aitunnel_audio_parts(browser_audio, 'audio/webm;codecs=opus')
        self.assertEqual(part['format'], 'wav')
        with wave.open(io.BytesIO(base64.b64decode(part['data'])), 'rb') as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, 16000))
            self.assertAlmostEqual(wav.getnframes() / wav.getframerate(), 1, places=1)
        # Превышение лимита не должно уходить в HTTP API.
        with patch('backend.app.services.qwen_client.MAX_BASE64_BYTES', 1):
            with self.assertRaisesRegex(ValueError, 'слишком велика'):
                QwenClient.encode_audio(buffer.getvalue(), 'audio/wav')

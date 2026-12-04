"""Интеграционные проверки на отдельном сервере и временной SQLite-базе."""
import concurrent.futures
from contextlib import closing
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
SECRET = 'school-registration-check-secret-long-enough'
SCHOOLS = [
    {'id': 'alpha', 'name': 'Школа Альфа', 'city': 'Москва', 'teacher_code': 'alpha-teachers-secret'},
    {'id': 'beta', 'name': 'Школа Бета', 'city': 'Казань', 'teacher_code': 'beta-teachers-secret'},
]


class SchoolRegistrationChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='rus-school-checks-')
        cls.directory = Path(cls.temp.name)
        cls.database = cls.directory / 'checks.db'
        cls.recordings = cls.directory / 'recordings'
        cls.recordings.mkdir()
        with closing(sqlite3.connect(cls.database)) as db, db:
            db.executescript('''
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY, username VARCHAR(64) UNIQUE NOT NULL,
                    password_hash VARCHAR(128) NOT NULL, full_name VARCHAR(128) NOT NULL,
                    role VARCHAR(20) NOT NULL, class_name VARCHAR(20), created_at DATETIME
                );
                CREATE TABLE exam_sessions (
                    id VARCHAR(36) PRIMARY KEY, student_id INTEGER NOT NULL,
                    variant_id INTEGER NOT NULL, regulation VARCHAR(20) NOT NULL,
                    status VARCHAR(20), started_at DATETIME, completed_at DATETIME,
                    total_score INTEGER, max_score INTEGER, is_passed BOOLEAN,
                    scores_json TEXT, feedback_json TEXT, teacher_comment TEXT,
                    teacher_overridden BOOLEAN
                );
                INSERT INTO users VALUES (1, 'old-student', 'unused', 'Прежний ученик', 'student', '9-Я', NULL);
                INSERT INTO exam_sessions VALUES (
                    'legacy-session', 1, 1, '2027', 'completed', NULL, NULL,
                    12, 17, 1, '{}', '{}', NULL, 0
                );
                INSERT INTO users VALUES (4, 'old-quick', '!student-no-password', 'Старый ученик', 'student', '9-Я', NULL);
                INSERT INTO exam_sessions VALUES (
                    'legacy-quick-session', 4, 1, '2027', 'completed', NULL, NULL,
                    12, 17, 1, '{}', '{}', NULL, 0
                );
            ''')
            for user_id, username, password in [(2, 'legacy_teacher', 'previous-password'), (3, 'teacher', 'teacher123')]:
                old_hash = hashlib.sha256(f'{SECRET}:{password}'.encode()).hexdigest()
                db.execute('INSERT INTO users VALUES (?, ?, ?, ?, ?, NULL, NULL)',
                           (user_id, username, old_hash, 'Прежний преподаватель', 'teacher'))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            cls.port = sock.getsockname()[1]
        cls.url = f'http://127.0.0.1:{cls.port}'
        cls.log = (cls.directory / 'server.log').open('w+')
        cls.start_server()

    @classmethod
    def start_server(cls):
        env = os.environ.copy()
        env.update(CHECK_DATABASE_URL=f'sqlite+aiosqlite:///{cls.database}',
                   CHECK_RECORDINGS=str(cls.recordings), CHECK_SCHOOLS=json.dumps(SCHOOLS),
                   CHECK_SECRET=SECRET, CHECK_PORT=str(cls.port))
        script = '''
import json, os
from pathlib import Path
from backend.app.core.config import settings, SchoolRegistration
settings.database_url = os.environ['CHECK_DATABASE_URL']
settings.recordings_dir = Path(os.environ['CHECK_RECORDINGS'])
settings.schools = [SchoolRegistration(**school) for school in json.loads(os.environ['CHECK_SCHOOLS'])]
settings.legacy_school_id = 'alpha'
settings.jwt_secret_key = os.environ['CHECK_SECRET']
settings.cookie_secure = False
import uvicorn
uvicorn.run('backend.app.main:app', host='127.0.0.1', port=int(os.environ['CHECK_PORT']), log_level='warning')
'''
        cls.server = subprocess.Popen([sys.executable, '-c', script], cwd=ROOT, env=env, stdout=cls.log, stderr=cls.log)
        for _ in range(150):
            if cls.server.poll() is not None:
                cls.log.flush()
                raise RuntimeError((cls.directory / 'server.log').read_text())
            try:
                with urllib.request.urlopen(f'{cls.url}/api/auth/schools', timeout=1):
                    return
            except (OSError, urllib.error.URLError):
                time.sleep(.1)
        raise RuntimeError('Сервер проверки не запустился')

    @classmethod
    def stop_server(cls):
        cls.server.terminate()
        try:
            cls.server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.server.kill()
            cls.server.wait()

    @classmethod
    def tearDownClass(cls):
        cls.stop_server()
        cls.log.close()
        cls.temp.cleanup()

    def client(self):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, client, path, data=None, expected=200, headers=None, raw=False):
        request = urllib.request.Request(self.url + path, data=json.dumps(data).encode() if data is not None else None,
                                         headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            response = client.open(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            self.assertEqual(response.code, expected, body[:500])
            return (body if raw else json.loads(body)), response.headers

    def teacher(self, school='alpha', username=None, password='valid-password', **changes):
        client = self.client()
        data = dict(full_name='Иванов Иван Иванович', username=username or f't_{uuid.uuid4().hex}',
                    invitation_code=next(s['teacher_code'] for s in SCHOOLS if s['id'] == school),
                    school_id=school, password=password, password_confirmation=password)
        data.update(changes)
        result, headers = self.request(client, '/api/auth/register-teacher', data, expected=201)
        return client, result, headers

    def student(self, school='alpha', name='Петров Иван', class_name='9-А', username=None):
        client = self.client()
        city = next(s['city'] for s in SCHOOLS if s['id'] == school)
        result, _ = self.request(client, '/api/auth/register-student', dict(
            full_name=name, class_name=class_name, school_id=school, city=city,
            username=username or f's_{uuid.uuid4().hex}', password='valid-student-password',
        ), expected=201)
        return client, result

    def exam(self, client):
        result, _ = self.request(client, '/api/exam/start', {'variant_id': 1})
        return result['session_id']

    def test_public_schools_and_invitation(self):
        client = self.client()
        result, _ = self.request(client, '/api/auth/schools')
        self.assertEqual(result['schools'], [{k: s[k] for k in ('id', 'name', 'city')} for s in SCHOOLS])
        self.assertNotIn('teacher_code', json.dumps(result))
        result, _ = self.request(client, '/api/auth/resolve-school', {'invitation_code': 'alpha-teachers-secret'})
        self.assertEqual(result['id'], 'alpha')
        self.request(client, '/api/auth/resolve-school', {'invitation_code': 'wrong-code'}, expected=422)

    def test_registration_validation_and_reusable_code(self):
        data = dict(full_name='Иванов Иван', username='validation_teacher', school_id='alpha',
                    invitation_code='alpha-teachers-secret', password='valid-password', password_confirmation='valid-password')
        for changes in [dict(invitation_code='wrong-code'), dict(school_id='beta'),
                        dict(password_confirmation='other-password'), dict(password='short', password_confirmation='short'),
                        dict(full_name='  '), dict(username='bad login')]:
            self.request(self.client(), '/api/auth/register-teacher', {**data, **changes}, expected=422)
        first, result, headers = self.teacher(username='CaseTeacher')
        self.assertEqual(result['user']['username'], 'caseteacher')
        self.assertEqual(result['user']['role'], 'teacher')
        self.assertEqual(result['user']['school_name'], 'Школа Альфа')
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.request(self.client(), '/api/auth/register-teacher', {**data, 'username': 'CASETEACHER'}, expected=409)
        self.teacher(username='another_teacher_same_code')
        me, _ = self.request(first, '/api/auth/me')
        self.assertTrue(me['authenticated'])
        self.assertEqual(me['user']['school_id'], 'alpha')

    def test_simultaneous_duplicate_registration(self):
        username = f'parallel_{uuid.uuid4().hex}'
        data = dict(full_name='Тестовый учитель', username=username, school_id='alpha',
                    invitation_code='alpha-teachers-secret', password='valid-password', password_confirmation='valid-password')
        def register():
            req = urllib.request.Request(self.url + '/api/auth/register-teacher', data=json.dumps(data).encode(),
                                         headers={'Content-Type': 'application/json'})
            try:
                with self.client().open(req, timeout=15) as response:
                    return response.code
            except urllib.error.HTTPError as response:
                with response:
                    return response.code
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda _: register(), range(2)))
        self.assertEqual(sorted(codes), [201, 409])

    def test_login_logout_and_password_spaces(self):
        client, _, _ = self.teacher(username='space_teacher', password=' password with spaces ')
        self.request(client, '/api/auth/logout', {})
        me, _ = self.request(client, '/api/auth/me')
        self.assertFalse(me['authenticated'])
        self.request(client, '/api/teacher/classes', expected=401)
        self.request(client, '/api/auth/login', {'username': 'SPACE_TEACHER', 'password': 'password with spaces'}, expected=401)
        self.request(client, '/api/auth/login', {'username': 'SPACE_TEACHER', 'password': ' password with spaces '})
        with closing(sqlite3.connect(self.database)) as db, db:
            stored = db.execute("SELECT password_hash FROM users WHERE username='space_teacher'").fetchone()[0]
            self.assertTrue(stored.startswith('pbkdf2_sha256$'))
        self.request(self.client(), '/api/auth/login', {'username': 'teacher', 'password': 'teacher123'}, expected=401)

    def test_student_login_and_city_school_match(self):
        client, alpha = self.student(name='Одинаковое Имя', class_name=' 9 а ', username='StudentAlpha')
        _, beta = self.student(school='beta', name='Одинаковое Имя')
        _, again = self.student(name='Одинаковое Имя')
        self.assertNotEqual(alpha['user']['id'], beta['user']['id'])
        self.assertNotEqual(alpha['user']['id'], again['user']['id'])
        self.assertEqual(alpha['user']['city'], 'Москва')
        self.assertEqual(alpha['user']['class_name'], '9-А')
        self.request(client, '/api/auth/logout', {})
        self.request(client, '/api/auth/login-student', {'username': 'STUDENTALPHA', 'password': 'wrong'}, expected=401)
        result, _ = self.request(client, '/api/auth/login-student', {'username': 'STUDENTALPHA', 'password': 'valid-student-password'})
        self.assertEqual(result['user']['id'], alpha['user']['id'])
        self.request(client, '/api/auth/login', {'username': 'STUDENTALPHA', 'password': 'valid-student-password'}, expected=401)
        self.request(client, '/api/auth/register-student', dict(
            full_name='Иванов Иван', class_name='9-А', school_id='alpha', city='Казань',
            username='wrong_city', password='valid-student-password',
        ), expected=422)
        self.request(client, '/api/auth/quick-student', {}, expected=404)

    def test_guest_exam_access_and_journal(self):
        guest, other_guest = self.client(), self.client()
        session_id = self.exam(guest)
        self.exam(other_guest)
        self.multipart(guest, f'/api/exam/{session_id}/recording', {}, expected=200)
        self.request(guest, f'/api/exam/{session_id}/finalize', {})
        result, _ = self.request(guest, f'/api/exam/{session_id}')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['student_name'], 'Гость')
        auth, _ = self.request(guest, '/api/auth/me')
        self.assertFalse(auth['authenticated'])
        self.request(other_guest, f'/api/exam/{session_id}', expected=404)
        self.request(guest, result['full_recording_url'], raw=True)
        self.request(other_guest, result['full_recording_url'], expected=404)
        self.request(self.client(), f'/api/exam/{session_id}', expected=401)
        teacher, _, _ = self.teacher()
        journal, _ = self.request(teacher, '/api/teacher/sessions')
        self.assertNotIn(session_id, [item['session_id'] for item in journal['sessions']])
        self.request(teacher, f'/api/exam/{session_id}', expected=404)

    def test_school_isolation_filters_scores_and_recordings(self):
        teacher_a, _, _ = self.teacher()
        teacher_b, _, _ = self.teacher(school='beta')
        student_a, a = self.student(name='Ученик Альфа', class_name='9-API')
        student_b, _ = self.student(school='beta', name='Ученик Бета', class_name='9-API')
        student_other, _ = self.student(name='Другой ученик', class_name='8-API')
        session_a, session_b = self.exam(student_a), self.exam(student_b)
        other_session = self.exam(student_other)
        self.request(student_a, f'/api/exam/{session_a}/finalize', {})
        classes, _ = self.request(teacher_a, '/api/teacher/classes')
        cls = next(c for c in classes['classes'] if c['class_name'] == '9-API')
        self.assertEqual(cls['students_count'], 1)
        self.assertEqual(cls['total_exams'], 1)
        journal, _ = self.request(teacher_a, '/api/teacher/sessions?class_name=9-API&status=completed')
        self.assertEqual([s['session_id'] for s in journal['sessions']], [session_a])
        own, _ = self.request(teacher_a, '/api/teacher/sessions')
        self.assertIn(other_session, [s['session_id'] for s in own['sessions']])
        self.assertNotIn(session_b, [s['session_id'] for s in own['sessions']])
        self.request(teacher_a, f'/api/teacher/session/{session_a}')
        self.request(teacher_a, f'/api/teacher/session/{session_b}', expected=404)
        self.request(teacher_b, f'/api/teacher/session/{session_a}/override', {'total_score': 17}, expected=404)
        self.request(teacher_a, f'/api/teacher/session/{session_a}/override', {'total_score': 13, 'teacher_comment': '<textarea>Комментарий</textarea>'})
        self.request(teacher_a, f'/api/exam/{session_b}', expected=404)
        self.request(student_b, f'/api/exam/{session_a}', expected=404)
        self.request(self.client(), f'/api/exam/{session_a}', expected=401)
        self.request(teacher_a, f'/api/exam/{session_b}/finalize', {}, expected=404)
        self.request(student_other, f'/api/exam/{session_a}/finalize', {}, expected=404)
        self.request(student_a, '/api/teacher/classes', expected=403)
        folder = self.recordings / session_a
        folder.mkdir()
        (folder / 'sample.webm').write_bytes(b'private-audio-data')
        self.request(teacher_a, f'/recordings/{session_a}/sample.webm', raw=True)
        self.request(student_a, f'/recordings/{session_a}/sample.webm', headers={'Range': 'bytes=0-2'}, expected=206, raw=True)
        self.request(teacher_b, f'/recordings/{session_a}/sample.webm', expected=404)
        self.request(student_other, f'/recordings/{session_a}/sample.webm', expected=404)
        self.request(self.client(), f'/recordings/{session_a}/sample.webm', expected=401)
        for task, fields in [('reading', {'task_id': '1'}), ('dialogue-step', {'variant_id': '1', 'question_index': '1', 'question_text': 'text'}),
                             ('monologue', {'theme_id': '1', 'theme_title': 'text'})]:
            self.multipart(student_b, f'/api/evaluate/{task}', {'session_id': session_a, **fields}, expected=404)
        self.multipart(student_b, f'/api/exam/{session_a}/recording', {}, expected=404)

    def multipart(self, client, path, fields, expected):
        boundary = 'school-check-boundary'
        body = b''
        for name, value in fields.items():
            body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="sample.webm"\r\nContent-Type: audio/webm\r\n\r\n'.encode()
        body += b'audio\r\n' + f'--{boundary}--\r\n'.encode()
        request = urllib.request.Request(self.url + path, body, {'Content-Type': f'multipart/form-data; boundary={boundary}'})
        try:
            response = client.open(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.code, expected, response.read()[:500])

    def test_migration_preserves_data_and_upgrades_old_passwords(self):
        client = self.client()
        self.request(client, '/api/auth/login', {'username': 'legacy_teacher', 'password': 'previous-password'})
        legacy, _ = self.request(client, '/api/teacher/session/legacy-session')
        self.assertEqual(legacy['total_score'], 12)
        with closing(sqlite3.connect(self.database)) as db, db:
            self.assertEqual(db.execute("SELECT school_id FROM users WHERE id=1").fetchone()[0], 'alpha')
            self.assertIsNone(db.execute("SELECT school_id FROM users WHERE username='teacher'").fetchone()[0])
            self.assertTrue(db.execute("SELECT password_hash FROM users WHERE username='legacy_teacher'").fetchone()[0].startswith('pbkdf2_sha256$'))
            self.assertEqual(db.execute("SELECT role FROM users WHERE id=4").fetchone()[0], 'legacy_student')
            self.assertEqual(db.execute("SELECT total_score FROM exam_sessions WHERE id='legacy-quick-session'").fetchone()[0], 12)
        self.request(client, '/api/teacher/session/legacy-quick-session', expected=404)
        self.stop_server()
        self.start_server()
        legacy, _ = self.request(client, '/api/teacher/session/legacy-session')
        self.assertEqual(legacy['total_score'], 12)


if __name__ == '__main__':
    unittest.main()

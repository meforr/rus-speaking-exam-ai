"""Проверки очистки БД и аудио на границе 14 дней в отдельном хранилище."""
import datetime
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.core.database import Base, DialogueAnswer, ExamSession, School, TaskAttempt, User
from backend.app.services.retention import cleanup_expired_data


class RetentionChecks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='rus-retention-')
        self.base = Path(self.temp.name) / 'recordings'
        self.base.mkdir()
        self.now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.execute(text('PRAGMA foreign_keys=ON'))
            await connection.run_sync(Base.metadata.create_all)
        async with self.sessions() as db:
            db.add(School(id='school', name='Проверочная школа'))
            await db.flush()
            student = User(username='student', full_name='Ученик', password_hash='unused', role='student', school_id='school', class_name='9-А')
            db.add(student)
            await db.commit()
            self.student_id = student.id

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.temp.cleanup()

    def audio(self, folder_name, days):
        folder = self.base / folder_name
        folder.mkdir(exist_ok=True)
        file = folder / 'answer.webm'
        file.write_bytes(b'private-test-audio')
        timestamp = (self.now - datetime.timedelta(days=days)).replace(tzinfo=datetime.timezone.utc).timestamp()
        os.utime(file, (timestamp, timestamp))
        os.utime(folder, (timestamp, timestamp))
        return folder

    async def work(self, age, *, completed=True, last_attempt_age=None):
        session_id = str(uuid.uuid4())
        async with self.sessions() as db:
            work = ExamSession(id=session_id, student_id=self.student_id, started_at=self.now - datetime.timedelta(days=age+1),
                               completed_at=self.now - datetime.timedelta(days=age) if completed else None,
                               status='completed' if completed else 'in_progress')
            db.add(work)
            await db.flush()
            attempt = TaskAttempt(session_id=session_id, task_type='dialogue', audio_path=f'{session_id}/answer.webm',
                                  created_at=self.now - datetime.timedelta(days=last_attempt_age if last_attempt_age is not None else age))
            db.add(attempt)
            await db.flush()
            db.add(DialogueAnswer(attempt_id=attempt.id, question_index=1, question_text='Вопрос', audio_path=attempt.audio_path))
            await db.commit()
        self.audio(session_id, last_attempt_age if last_attempt_age is not None else age)
        return session_id

    async def cleanup(self):
        return await cleanup_expired_data(session_factory=self.sessions, recordings_dir=self.base, now=self.now)

    async def test_expiration_boundary_cascade_and_live_accounts(self):
        old = await self.work(15)
        boundary = await self.work(14)
        recent = await self.work(13)
        async with self.sessions() as db:
            legacy = await db.get(ExamSession, old)
            legacy.started_at = None
            await db.commit()
        result = await self.cleanup()
        self.assertEqual(result['sessions'], 2)
        self.assertFalse((self.base / old).exists())
        self.assertFalse((self.base / boundary).exists())
        self.assertTrue((self.base / recent).exists())
        async with self.sessions() as db:
            self.assertEqual(list(await db.scalars(select(ExamSession.id))), [recent])
            self.assertEqual(len(list(await db.scalars(select(TaskAttempt.id)))), 1)
            self.assertEqual(len(list(await db.scalars(select(DialogueAnswer.id)))), 1)
            self.assertIsNotNone(await db.get(User, self.student_id))
        self.assertEqual(await self.cleanup(), {'sessions': 0, 'folders': 0})

    async def test_incomplete_activity_practice_and_orphan_audio(self):
        inactive = await self.work(20, completed=False, last_attempt_age=15)
        active = await self.work(20, completed=False, last_attempt_age=2)
        recent_audio = await self.work(20, completed=False, last_attempt_age=19)
        self.audio(recent_audio, 1)
        old_practice = self.audio('practice_' + uuid.uuid4().hex, 15)
        new_practice = self.audio('practice_' + uuid.uuid4().hex, 1)
        orphan = self.audio(str(uuid.uuid4()), 15)
        untouched = self.audio('do-not-delete-this-folder', 60)
        result = await self.cleanup()
        self.assertEqual(result, {'sessions': 1, 'folders': 2})
        self.assertFalse((self.base / inactive).exists())
        self.assertTrue((self.base / active).exists())
        self.assertTrue((self.base / recent_audio).exists())
        self.assertFalse(old_practice.exists())
        self.assertFalse(orphan.exists())
        self.assertTrue(new_practice.exists())
        self.assertTrue(untouched.exists())

    async def test_failed_file_deletion_keeps_database_for_retry_and_skips_symlinks(self):
        expired = await self.work(15)
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        (outside / 'keep.txt').write_text('keep')
        symlink = self.base / ('practice_' + uuid.uuid4().hex)
        symlink.symlink_to(outside, target_is_directory=True)
        with patch('backend.app.services.retention.remove_recordings', side_effect=PermissionError('test read-only folder')):
            with self.assertLogs('retention', level='ERROR'):
                result = await self.cleanup()
        self.assertEqual(result['sessions'], 0)
        async with self.sessions() as db:
            self.assertIsNotNone(await db.get(ExamSession, expired))
        self.assertTrue((self.base / expired).exists())
        await self.cleanup()
        self.assertTrue(symlink.is_symlink())
        self.assertTrue((outside / 'keep.txt').exists())

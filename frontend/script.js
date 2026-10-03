/**
 * ИНТЕЛЛЕКТУАЛЬНЫЙ ВЕБ-ТРЕНАЖЕР УСТНОГО СОБЕСЕДОВАНИЯ (ФИПИ 2027)
 * Клиентская логика: Экзаменационный трек 2027 (17 баллов),
 * Web Speech TTS, MediaRecorder, школьная аутентификация и панель учителя.
 */

const API_BASE = '/api';

// Состояние приложения
const state = {
    user: null,
    currentSessionId: null,
    variantId: 1,
    readingTask: null,
    dialogueTask: null,
    dialogueQuestions: [],
    currentDialogueIndex: 0,
    monologueOptions: [],
    selectedMonologue: null,

    // Аудиозапись
    mediaRecorder: null,
    audioChunks: [],
    recordingTimerInterval: null,
    recordingSeconds: 0,
    currentRecordedBlob: null,

    // Обратный отсчёт
    countdownInterval: null,

    // Хранилище аудио текущего экзамена для плеера ведомости
    examRecordings: {
        reading: null,
        dialogue: [],
        monologue: null,
    }
};

// ================= ИНИЦИАЛИЗАЦИЯ =================
window.addEventListener('DOMContentLoaded', async () => {
    initNavigation();
    initAuthModal();
    initMicTest();
    initExamHandlers();
    initPracticeHandlers();
    initTeacherHandlers();

    await checkAuth();
    await checkAiHealth();
});

// ================= НАВИГАЦИЯ МЕЖДУ РАЗДЕЛАМИ =================
function initNavigation() {
    const navButtons = document.querySelectorAll('.nav-btn');
    navButtons.forEach(btn => {
        btn.addEventListener('click', () => {
            const targetView = btn.dataset.view;
            switchView(targetView);
        });
    });
}

function switchView(viewName) {
    if (viewName === 'teacher') {
        if (!state.user || state.user.role !== 'teacher') {
            const modal = document.getElementById('auth-modal');
            modal.classList.remove('hidden');
            const teacherTabBtn = document.querySelector('.auth-tab-btn[data-auth-tab="teacher"]');
            if (teacherTabBtn) teacherTabBtn.click();
            return;
        }
    }

    document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
    const activeBtn = document.querySelector(`.nav-btn[data-view="${viewName}"]`);
    if (activeBtn) activeBtn.classList.add('active');

    document.querySelectorAll('.app-view').forEach(v => v.classList.remove('active'));
    const target = document.getElementById(`view-${viewName}`);
    if (target) {
        target.classList.add('active');
        if (viewName === 'teacher') {
            loadTeacherDashboard();
        } else if (viewName === 'practice') {
            loadPracticeTask('reading');
        }
    }
}

function switchExamStep(stepName) {
    document.querySelectorAll('.exam-step').forEach(s => s.classList.remove('active'));
    const stepEl = document.getElementById(`exam-step-${stepName}`);
    if (stepEl) {
        stepEl.classList.add('active');
        window.scrollTo({ top: 0, behavior: 'smooth' });
    }
}

// ================= СТАТУС AI И АВТОРИЗАЦИЯ =================
async function checkAiHealth() {
    const indicator = document.getElementById('ai-status-indicator');
    try {
        const res = await fetch(`${API_BASE}/health`);
        const data = await res.json();
        if (data.ai_available) {
            indicator.innerHTML = '<span class="status-dot online"></span><span class="status-label">AI: Онлайн (США)</span>';
        } else {
            indicator.innerHTML = '<span class="status-dot" style="background:#eab308"></span><span class="status-label">AI: Ограничен</span>';
        }
    } catch {
        indicator.innerHTML = '<span class="status-dot" style="background:#ef4444"></span><span class="status-label">AI: Офлайн</span>';
    }
}

async function checkAuth() {
    try {
        const res = await fetch(`${API_BASE}/auth/me`);
        const data = await res.json();
        if (data.authenticated && data.user) {
            setUser(data.user);
        } else {
            // Проверяем сохраненное имя в localStorage
            const savedStudent = localStorage.getItem('school_student_info');
            if (savedStudent) {
                try {
                    const parsed = JSON.parse(savedStudent);
                    await quickStudentLogin(parsed.full_name, parsed.class_name);
                } catch {
                    setUser(null);
                }
            } else {
                setUser(null);
            }
        }
    } catch (e) {
        console.error('Ошибка проверки профиля:', e);
        setUser(null);
    }
}

function setUser(user) {
    state.user = user;
    const nameEl = document.getElementById('header-user-name');
    const teacherNav = document.getElementById('nav-teacher-btn');

    if (user) {
        if (user.role === 'teacher') {
            nameEl.textContent = 'Преподаватель';
            teacherNav.classList.remove('hidden');
        } else {
            nameEl.textContent = `${user.full_name} (${user.class_name || '9 кл'})`;
            teacherNav.classList.add('hidden');
        }
    } else {
        nameEl.textContent = 'Войти (Ученик)';
        teacherNav.classList.add('hidden');
    }
}

// ================= МОДАЛЬНОЕ ОКНО АВТОРИЗАЦИИ =================
function initAuthModal() {
    const modal = document.getElementById('auth-modal');
    const btnOpen = document.getElementById('user-profile-btn');
    const btnClose = document.getElementById('btn-close-auth');

    btnOpen.addEventListener('click', () => modal.classList.remove('hidden'));
    btnClose.addEventListener('click', () => modal.classList.remove('hidden'));
    modal.addEventListener('click', (e) => {
        if (e.target === modal) modal.classList.add('hidden');
    });

    // Переключение вкладок авторизации
    const authTabButtons = document.querySelectorAll('.auth-tab-btn');
    authTabButtons.forEach(btn => {
        btn.addEventListener('click', () => {
            authTabButtons.forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            const tab = btn.dataset.authTab;
            document.querySelectorAll('.auth-form').forEach(f => f.classList.remove('active'));
            document.getElementById(`${tab}-login-form`).classList.add('active');
        });
    });

    // Форма ученика
    document.getElementById('student-login-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        const fullName = document.getElementById('student-name-input').value.trim();
        const className = document.getElementById('student-class-input').value.trim();
        if (fullName && className) {
            await quickStudentLogin(fullName, className);
            modal.classList.add('hidden');
        }
    });

    // Форма учителя
    document.getElementById('teacher-login-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        const username = document.getElementById('teacher-login-input').value.trim();
        const password = document.getElementById('teacher-pass-input').value.trim();
        try {
            const res = await fetch(`${API_BASE}/auth/login`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ username, password })
            });
            const data = await res.json();
            if (res.ok) {
                setUser(data.user);
                modal.classList.add('hidden');
                switchView('teacher');
            } else {
                alert(data.detail || 'Ошибка авторизации учителя');
            }
        } catch (err) {
            alert('Сетевая ошибка при входе: ' + err);
        }
    });
}

async function quickStudentLogin(fullName, className) {
    try {
        const res = await fetch(`${API_BASE}/auth/quick-student`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ full_name: fullName, class_name: className })
        });
        const data = await res.json();
        if (res.ok) {
            setUser(data.user);
            localStorage.setItem('school_student_info', JSON.stringify({ full_name: fullName, class_name: className }));
        }
    } catch (e) {
        console.error('Ошибка входа ученика:', e);
    }
}

// ================= ТЕСТ МИКРОФОНА =================
function initMicTest() {
    const btnTest = document.getElementById('btn-test-mic');
    const statusText = document.getElementById('mic-status-text');
    const meterBar = document.getElementById('mic-meter-bar');

    btnTest.addEventListener('click', async () => {
        try {
            btnTest.disabled = true;
            statusText.textContent = 'Слушаю... Скажите что-нибудь';
            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
            const source = audioCtx.createMediaStreamSource(stream);
            const analyser = audioCtx.createAnalyser();
            analyser.fftSize = 256;
            source.connect(analyser);

            const dataArray = new Uint8Array(analyser.frequencyBinCount);
            let active = true;

            const updateMeter = () => {
                if (!active) return;
                analyser.getByteFrequencyData(dataArray);
                let sum = 0;
                for (let i = 0; i < dataArray.length; i++) sum += dataArray[i];
                let avg = sum / dataArray.length;
                let pct = Math.min(100, Math.round((avg / 128) * 100 * 1.5));
                meterBar.style.width = pct + '%';
                requestAnimationFrame(updateMeter);
            };
            updateMeter();

            setTimeout(() => {
                active = false;
                stream.getTracks().forEach(t => t.stop());
                audioCtx.close();
                meterBar.style.width = '0%';
                statusText.textContent = '✓ Микрофон работает отлично!';
                btnTest.disabled = false;
            }, 3000);

        } catch (err) {
            statusText.textContent = '❌ Доступ к микрофону заблокирован: ' + err.message;
            btnTest.disabled = false;
        }
    });
}

// ================= ЭКЗАМЕНАЦИОННЫЙ ТРЕК 2027 =================
function initExamHandlers() {
    // 1. Старт экзамена
    document.getElementById('btn-start-exam').addEventListener('click', async () => {
        const variantId = parseInt(document.getElementById('variant-select').value, 10) || 1;
        state.variantId = variantId;

        // Если ученик еще не авторизовался, запросим имя
        if (!state.user) {
            document.getElementById('auth-modal').classList.remove('hidden');
            return;
        }

        try {
            const res = await fetch(`${API_BASE}/exam/start`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ variant_id: variantId })
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Ошибка создания экзаменационной сессии');

            state.currentSessionId = data.session_id;
            state.readingTask = data.reading_task;
            state.dialogueTask = data.dialogue_task;
            state.dialogueQuestions = data.dialogue_task.questions || [];
            state.currentDialogueIndex = 0;
            state.monologueOptions = data.monologue_options || [];

            // Сброс сохраненных аудио
            state.examRecordings = { reading: null, dialogue: [], monologue: null };

            startPreparationPart1();
        } catch (err) {
            alert('Не удалось начать экзамен: ' + err.message);
        }
    });

    // 2. Досрочный переход из подготовки 1
    document.getElementById('btn-prep1-ready').addEventListener('click', () => {
        clearInterval(state.countdownInterval);
        startReadingTask();
    });

    // 3. Запись чтения (Задание 1)
    const btnReadingRecord = document.getElementById('btn-reading-record');
    const btnReadingStop = document.getElementById('btn-reading-stop');

    btnReadingRecord.addEventListener('click', async () => {
        await startAudioRecording(
            document.getElementById('reading-record-timer'),
            () => {}
        );
        btnReadingRecord.classList.add('hidden');
        btnReadingStop.classList.remove('hidden');
        document.getElementById('reading-recorder-hint').textContent = 'Идёт запись чтения... Читайте текст вслух.';
    });

    btnReadingStop.addEventListener('click', async () => {
        btnReadingStop.disabled = true;
        btnReadingStop.textContent = 'Обработка...';
        const blob = await stopAudioRecording();
        state.examRecordings.reading = blob;

        // Отправка задания 1 на проверку
        await submitReadingTask(blob);
    });

    // 4. Озвучивание вопроса диалога через TTS
    document.getElementById('btn-play-tts').addEventListener('click', () => {
        const q = state.dialogueQuestions[state.currentDialogueIndex];
        if (q) speakText(q.text);
    });

    // 5. Запись ответа диалога
    const btnDialogueRecord = document.getElementById('btn-dialogue-record');
    const btnDialogueStop = document.getElementById('btn-dialogue-stop');

    btnDialogueRecord.addEventListener('click', async () => {
        await startAudioRecording(
            document.getElementById('dialogue-record-timer'),
            () => {}
        );
        btnDialogueRecord.classList.add('hidden');
        btnDialogueStop.classList.remove('hidden');
        document.getElementById('dialogue-recorder-hint').textContent = 'Идёт запись Вашего ответа...';
    });

    btnDialogueStop.addEventListener('click', async () => {
        btnDialogueStop.disabled = true;
        btnDialogueStop.textContent = 'Отправка ответа...';
        const blob = await stopAudioRecording();
        state.examRecordings.dialogue.push(blob);

        await submitDialogueStep(blob);
    });

    // 6. Досрочный переход из подготовки 2 (Монолог)
    document.getElementById('btn-prep2-ready').addEventListener('click', () => {
        clearInterval(state.countdownInterval);
        startMonologueTask();
    });

    // 7. Запись монолога (Задание 3)
    const btnMonoRecord = document.getElementById('btn-mono-record');
    const btnMonoStop = document.getElementById('btn-mono-stop');

    btnMonoRecord.addEventListener('click', async () => {
        await startAudioRecording(
            document.getElementById('mono-record-timer'),
            () => {}
        );
        btnMonoRecord.classList.add('hidden');
        btnMonoStop.classList.remove('hidden');
        document.getElementById('mono-recorder-hint').textContent = 'Идёт запись монолога... Говорите связно (не менее 10 фраз).';
    });

    btnMonoStop.addEventListener('click', async () => {
        btnMonoStop.disabled = true;
        btnMonoStop.textContent = 'Завершение...';
        const blob = await stopAudioRecording();
        state.examRecordings.monologue = blob;

        await submitMonologueTask(blob);
    });

    // 8. Кнопка печати ведомости
    document.getElementById('btn-print-protocol').addEventListener('click', () => {
        window.print();
    });

    // 9. Кнопка нового экзамена
    document.getElementById('btn-new-exam').addEventListener('click', () => {
        switchExamStep('setup');
    });
}

// ================= ЭТАПЫ ЭКЗАМЕНА =================

// Подготовка 1 (5 минут)
function startPreparationPart1() {
    switchExamStep('prep1');
    document.getElementById('prep1-text-title').textContent = `Вариант ${state.variantId}: Текст для чтения`;
    document.getElementById('prep1-text-body').textContent = state.readingTask.content || '';

    // Таймер обратного отсчета 5 минут (300 сек)
    startCountdown(300, document.getElementById('prep1-timer'), () => {
        startReadingTask();
    });
}

// Задание 1: Чтение
function startReadingTask() {
    switchExamStep('reading');
    document.getElementById('reading-task-content').textContent = state.readingTask.content || '';
    document.getElementById('btn-reading-record').classList.remove('hidden');
    document.getElementById('btn-reading-stop').classList.add('hidden');
    document.getElementById('btn-reading-stop').disabled = false;
    document.getElementById('btn-reading-stop').textContent = 'Завершить чтение';
    document.getElementById('reading-record-timer').textContent = '00:00';
}

async function submitReadingTask(blob) {
    const formData = new FormData();
    formData.append('task_id', state.variantId);
    formData.append('session_id', state.currentSessionId);
    formData.append('audio', blob, 'reading.webm');

    try {
        const res = await fetch(`${API_BASE}/evaluate/reading`, {
            method: 'POST',
            body: formData,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Сбой при проверке чтения');

        // Переходим к Заданию 2
        startDialogueTask();
    } catch (err) {
        alert('Внимание: ' + err.message + '\nПереходим к следующему этапу экзамена.');
        startDialogueTask();
    }
}

// Задание 2: Беседа по тексту
function startDialogueTask() {
    state.currentDialogueIndex = 0;
    renderCurrentDialogueQuestion();
    switchExamStep('dialogue');
}

function renderCurrentDialogueQuestion() {
    const totalQ = state.dialogueQuestions.length || 5;
    const currentQ = state.dialogueQuestions[state.currentDialogueIndex];

    document.getElementById('dialogue-q-number').textContent = `Вопрос ${state.currentDialogueIndex + 1} из ${totalQ}`;
    document.getElementById('dialogue-q-text').textContent = currentQ ? currentQ.text : 'Вопрос экзаменатора';

    const pct = Math.round(((state.currentDialogueIndex + 1) / totalQ) * 100);
    document.getElementById('dialogue-progress-fill').style.width = pct + '%';

    // Сброс кнопок записи вопроса
    const btnRec = document.getElementById('btn-dialogue-record');
    const btnStop = document.getElementById('btn-dialogue-stop');
    btnRec.classList.remove('hidden');
    btnStop.classList.add('hidden');
    btnStop.disabled = false;
    btnStop.textContent = 'Ответ готов (Далее)';
    document.getElementById('dialogue-record-timer').textContent = '00:00';
    document.getElementById('dialogue-recorder-hint').textContent = 'Прослушайте или прочитайте вопрос, нажмите «Ответить» и выскажите свою мысль';

    // Автоматическая озвучка вопроса
    if (currentQ) {
        speakText(currentQ.text);
    }
}

async function submitDialogueStep(blob) {
    const currentQ = state.dialogueQuestions[state.currentDialogueIndex];
    const formData = new FormData();
    formData.append('variant_id', state.variantId);
    formData.append('question_index', state.currentDialogueIndex + 1);
    formData.append('question_text', currentQ ? currentQ.text : '');
    formData.append('session_id', state.currentSessionId);
    formData.append('audio', blob, `dialogue_q${state.currentDialogueIndex + 1}.webm`);

    try {
        const res = await fetch(`${API_BASE}/evaluate/dialogue-step`, {
            method: 'POST',
            body: formData,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Сбой проверки вопроса');
    } catch (e) {
        console.warn('Ошибка проверки вопроса:', e.message);
    }

    state.currentDialogueIndex++;
    if (state.currentDialogueIndex < state.dialogueQuestions.length) {
        renderCurrentDialogueQuestion();
    } else {
        // Все 5 вопросов завершены -> Подготовка к Части 2
        startPreparationPart2();
    }
}

// Подготовка к Части 2 (1 минута)
function startPreparationPart2() {
    switchExamStep('prep2');
    renderMonologueThemeSelector();

    // Таймер обратного отсчета 1 минута (60 сек)
    startCountdown(60, document.getElementById('prep2-timer'), () => {
        startMonologueTask();
    });
}

function renderMonologueThemeSelector() {
    const grid = document.getElementById('theme-selector-grid');
    grid.innerHTML = '';

    state.monologueOptions.forEach((opt, idx) => {
        const card = document.createElement('div');
        card.className = `theme-card ${idx === 0 ? 'selected' : ''}`;
        card.dataset.themeId = opt.id;

        card.innerHTML = `
            <div class="theme-badge">${opt.theme_type === 'photo' ? '📷 Фотография' : (opt.theme_type === 'narration' ? '📖 Повествование' : '🤔 Рассуждение')}</div>
            <div class="theme-title">${opt.title || 'Тема ' + opt.id}</div>
            <div class="theme-plan">${opt.content || ''}</div>
        `;

        card.addEventListener('click', () => {
            document.querySelectorAll('.theme-card').forEach(c => c.classList.remove('selected'));
            card.classList.add('selected');
            state.selectedMonologue = opt;
        });

        grid.appendChild(card);
    });

    state.selectedMonologue = state.monologueOptions[0] || null;
}

// Задание 3: Монолог
function startMonologueTask() {
    switchExamStep('monologue');
    const mono = state.selectedMonologue || state.monologueOptions[0];

    document.getElementById('active-mono-title').textContent = mono ? mono.title : 'Задание 3: Монолог';
    document.getElementById('mono-task-text').textContent = mono ? mono.content : '';

    const photoWrap = document.getElementById('mono-photo-container');
    if (mono && mono.theme_type === 'photo') {
        photoWrap.classList.remove('hidden');
    } else {
        photoWrap.classList.add('hidden');
    }

    const btnRec = document.getElementById('btn-mono-record');
    const btnStop = document.getElementById('btn-mono-stop');
    btnRec.classList.remove('hidden');
    btnStop.classList.add('hidden');
    btnStop.disabled = false;
    btnStop.textContent = 'Завершить экзамен';
    document.getElementById('mono-record-timer').textContent = '00:00';
    document.getElementById('mono-recorder-hint').textContent = 'Нажмите «Начать монолог» и связно раскройте все пункты плана (не менее 10 фраз)';
}

async function submitMonologueTask(blob) {
    switchExamStep('analyzing');
    const mono = state.selectedMonologue || state.monologueOptions[0];

    const formData = new FormData();
    formData.append('theme_id', mono ? mono.id : 1);
    formData.append('theme_title', mono ? mono.title : 'Монолог');
    formData.append('theme_type', mono ? (mono.theme_type || 'photo') : 'photo');
    formData.append('session_id', state.currentSessionId);
    formData.append('audio', blob, 'monologue.webm');

    try {
        // Оценка монолога
        const res = await fetch(`${API_BASE}/evaluate/monologue`, {
            method: 'POST',
            body: formData,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Сбой проверки монолога');
    } catch (e) {
        console.warn('Ошибка проверки монолога:', e.message);
    }

    // Финализация экзамена и расчет баллов Р1-Р3
    try {
        const finalRes = await fetch(`${API_BASE}/exam/${state.currentSessionId}/finalize`, {
            method: 'POST',
        });
        const finalData = await finalRes.json();
        if (!finalRes.ok) throw new Error(finalData.detail || 'Сбой финализации протокола');

        // Загрузка полного протокола
        await loadExamProtocol(state.currentSessionId);
    } catch (err) {
        alert('Ошибка при составлении ведомости: ' + err.message);
        await loadExamProtocol(state.currentSessionId);
    }
}

// Загрузка и рендеринг протокола экзамена
async function loadExamProtocol(sessionId) {
    try {
        const res = await fetch(`${API_BASE}/exam/${sessionId}`);
        const session = await res.json();
        if (!res.ok) throw new Error(session.detail);

        renderProtocol(session);
        switchExamStep('results');
    } catch (err) {
        alert('Не удалось загрузить результаты: ' + err.message);
        switchExamStep('setup');
    }
}

function renderProtocol(s) {
    document.getElementById('res-student-name').textContent = s.student_name || 'Ученик';
    document.getElementById('res-student-class').textContent = s.class_name || '9 класс';
    document.getElementById('res-variant-num').textContent = s.variant_id || 1;
    document.getElementById('res-exam-date').textContent = s.completed_at ? new Date(s.completed_at).toLocaleString('ru-RU') : new Date().toLocaleString('ru-RU');

    document.getElementById('res-total-score').textContent = s.total_score;
    const verdictBadge = document.getElementById('res-verdict-badge');
    if (s.is_passed) {
        verdictBadge.textContent = 'ЗАЧЁТ';
        verdictBadge.className = 'verdict-label';
    } else {
        verdictBadge.textContent = 'НЕЗАЧЁТ';
        verdictBadge.className = 'verdict-label failed';
    }

    // Таблица ФИПИ 2027
    const tbody = document.getElementById('fipi-table-body');
    tbody.innerHTML = '';

    const breakdown = s.scores_breakdown || {};
    const rScore = breakdown.reading ? breakdown.reading.score : 0;
    const dScore = breakdown.dialogue ? breakdown.dialogue.score : 0;
    const mScore = breakdown.monologue ? breakdown.monologue.score : 0;
    const spScore = breakdown.speech_norms ? breakdown.speech_norms.score : 0;

    tbody.innerHTML = `
        <tr class="group-row"><td colspan="4">ЧАСТЬ 1: ЧТЕНИЕ И БЕСЕДА ПО ТЕКСТУ</td></tr>
        <tr>
            <td><strong>Задание 1</strong></td>
            <td>Выразительное чтение текста вслух (Ч1 Интонация, Ч2 Темп, Ч3 Искажения)</td>
            <td>3</td>
            <td><strong>${rScore}</strong></td>
        </tr>
        <tr>
            <td><strong>Задание 2</strong></td>
            <td>Беседа по тексту с экзаменатором (Д1–Д5 по 1 баллу за развернутый ответ)</td>
            <td>5</td>
            <td><strong>${dScore}</strong></td>
        </tr>
        <tr class="group-row"><td colspan="4">ЧАСТЬ 2: МОНОЛОГИЧЕСКОЕ ВЫСКАЗЫВАНИЕ</td></tr>
        <tr>
            <td><strong>Задание 3</strong></td>
            <td>Монолог по выбору: не менее 10 фраз (М1 Коммуникация 2б, М2 Логика 1б)</td>
            <td>3</td>
            <td><strong>${mScore}</strong></td>
        </tr>
        <tr class="group-row"><td colspan="4">ОЦЕНКА ГРАМОТНОСТИ РЕЧИ (Р) ЗА ВЕСЬ ЭКЗАМЕН</td></tr>
        <tr>
            <td><strong>Р1–Р3</strong></td>
            <td>Орфоэпические (Р1 - 2б), грамматические (Р2 - 2б), речевые нормы (Р3 - 2б)</td>
            <td>6</td>
            <td><strong>${spScore}</strong></td>
        </tr>
        <tr class="total-row">
            <td colspan="2"><strong>ИТОГОВЫЙ БАЛЛ ЗА ЭКЗАМЕН (Зачёт от 10 баллов)</strong></td>
            <td><strong>17</strong></td>
            <td><strong>${s.total_score} (${s.is_passed ? 'ЗАЧЕТ' : 'НЕЗАЧЕТ'})</strong></td>
        </tr>
    `;

    // DSP метрики (берем из попытки чтения)
    let readingDsp = null;
    if (s.attempts) {
        const rAtt = s.attempts.find(a => a.task_type === 'reading');
        if (rAtt && rAtt.dsp) readingDsp = rAtt.dsp;
    }

    if (readingDsp) {
        document.getElementById('dsp-wpm').textContent = `${readingDsp.wpm} сл/мин`;
        document.getElementById('dsp-wpm-status').textContent = `Статус: ${readingDsp.tempo_status}`;
        document.getElementById('dsp-pauses').textContent = `${readingDsp.justified_pauses_pct}%`;
        document.getElementById('dsp-speech-time').textContent = `${readingDsp.speech_duration_sec} сек`;
    }

    // Аудиоплееры
    const audioList = document.getElementById('res-audio-list');
    audioList.innerHTML = '';
    if (s.attempts && s.attempts.length > 0) {
        s.attempts.forEach(att => {
            if (att.audio_url) {
                const item = document.createElement('div');
                item.className = 'audio-item';
                const label = att.task_type === 'reading' ? 'Чтение текста' : (att.task_type === 'monologue' ? 'Монолог' : 'Беседа');
                item.innerHTML = `
                    <strong>${label} (${att.score}/${att.max_score} б.):</strong>
                    <audio controls src="${att.audio_url}" preload="metadata"></audio>
                `;
                audioList.appendChild(item);
            }
        });
    }

    // Отзыв
    const feedbackBox = document.getElementById('res-general-feedback');
    let fbText = '';
    if (s.feedback && s.feedback.feedback) {
        fbText = s.feedback.feedback;
    } else {
        fbText = `Экзамен завершён. Набрано ${s.total_score} из 17 баллов. ` +
                 (s.is_passed ? 'Поздравляем! Требования ФИПИ выполнены, получен зачёт.' : 'Порог зачёта (10 баллов) не преодолён. Рекомендуется повторить ударения и развить связность монологической речи.');
    }
    feedbackBox.textContent = fbText;
}

// ================= ТРЕНИРОВКА ОТДЕЛЬНЫХ ЗАДАНИЙ =================
function initPracticeHandlers() {
    const tabs = document.querySelectorAll('.task-tab-btn');
    tabs.forEach(t => {
        t.addEventListener('click', () => {
            tabs.forEach(b => b.classList.remove('active'));
            t.classList.add('active');
            loadPracticeTask(t.dataset.practiceType);
        });
    });

    const btnRec = document.getElementById('btn-practice-record');
    const btnStop = document.getElementById('btn-practice-stop');

    btnRec.addEventListener('click', async () => {
        await startAudioRecording(document.getElementById('practice-timer'), () => {});
        btnRec.classList.add('hidden');
        btnStop.classList.remove('hidden');
    });

    btnStop.addEventListener('click', async () => {
        btnStop.disabled = true;
        btnStop.textContent = 'Анализ ИИ...';
        const blob = await stopAudioRecording();

        const activeType = document.querySelector('.task-tab-btn.active').dataset.practiceType;
        await submitPracticeTask(activeType, blob);

        btnStop.disabled = false;
        btnStop.textContent = '⏹ Завершить и отправить';
        btnStop.classList.add('hidden');
        btnRec.classList.remove('hidden');
    });
}

let activePracticeTask = null;

async function loadPracticeTask(type) {
    const titleEl = document.getElementById('practice-title');
    const contentEl = document.getElementById('practice-content');
    titleEl.textContent = 'Загрузка...';
    contentEl.textContent = '';
    document.getElementById('practice-result').classList.add('hidden');

    try {
        const res = await fetch(`${API_BASE}/task/${type}`);
        const data = await res.json();
        activePracticeTask = data;

        titleEl.textContent = data.title || (type === 'reading' ? 'Чтение текста' : (type === 'dialogue' ? 'Беседа' : 'Монолог'));
        contentEl.textContent = data.content || (data.questions ? data.questions.map(q => `${q.index}. ${q.text}`).join('\n') : '');
    } catch (e) {
        titleEl.textContent = 'Ошибка загрузки';
        contentEl.textContent = e.message;
    }
}

async function submitPracticeTask(type, blob) {
    const resBox = document.getElementById('practice-result');
    const resContent = document.getElementById('practice-result-content');
    resBox.classList.remove('hidden');
    resContent.innerHTML = '<em>Идёт анализ ответа Google Gemini...</em>';

    const formData = new FormData();
    formData.append('audio', blob, 'practice.webm');

    let endpoint = `${API_BASE}/evaluate/reading`;
    if (type === 'reading') {
        endpoint = `${API_BASE}/evaluate/reading`;
        formData.append('task_id', activePracticeTask ? activePracticeTask.task_id : 1);
    } else if (type === 'dialogue') {
        endpoint = `${API_BASE}/evaluate/dialogue-step`;
        formData.append('variant_id', 1);
        formData.append('question_index', 1);
        formData.append('question_text', activePracticeTask ? activePracticeTask.content : 'Вопрос');
    } else {
        endpoint = `${API_BASE}/evaluate/monologue`;
        formData.append('theme_id', activePracticeTask ? activePracticeTask.task_id : 1);
        formData.append('theme_title', activePracticeTask ? activePracticeTask.title : 'Монолог');
        formData.append('theme_type', 'photo');
    }

    try {
        const res = await fetch(endpoint, { method: 'POST', body: formData });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Ошибка анализа');

        let criteriaHtml = '';
        if (data.criteria) {
            criteriaHtml = Object.entries(data.criteria).map(([k, v]) => `<div><strong>${k}:</strong> ${typeof v === 'object' ? v.comment || v.score : v}</div>`).join('');
        }

        resContent.innerHTML = `
            <div style="font-size: 18px; font-weight: 700; color: #2563eb; margin-bottom: 8px;">
                Балл: ${data.score} из ${data.max_score}
            </div>
            <div class="mb-3"><strong>Расшифровка речи:</strong> <em>«${data.transcript || '—'}»</em></div>
            <div class="mb-3">${criteriaHtml}</div>
            <div class="feedback-card">${data.feedback || ''}</div>
        `;
    } catch (err) {
        resContent.innerHTML = `<div style="color: #dc2626;"><strong>Ошибка:</strong> ${err.message}</div>`;
    }
}

// ================= ПАНЕЛЬ УЧИТЕЛЯ =================
function initTeacherHandlers() {
    document.getElementById('btn-refresh-teacher').addEventListener('click', loadTeacherDashboard);
    document.getElementById('filter-class').addEventListener('change', loadTeacherSessions);
    document.getElementById('filter-status').addEventListener('change', loadTeacherSessions);

    document.getElementById('btn-close-review').addEventListener('click', () => {
        document.getElementById('teacher-review-modal').classList.add('hidden');
    });
}

async function loadTeacherDashboard() {
    await loadTeacherClasses();
    await loadTeacherSessions();
}

async function loadTeacherClasses() {
    try {
        const res = await fetch(`${API_BASE}/teacher/classes`);
        const data = await res.json();
        if (!res.ok) return;

        const grid = document.getElementById('teacher-classes-grid');
        const filterSelect = document.getElementById('filter-class');

        grid.innerHTML = '';
        filterSelect.innerHTML = '<option value="">Все классы</option>';

        (data.classes || []).forEach(c => {
            const card = document.createElement('div');
            card.className = 'class-card';
            card.innerHTML = `
                <h4>${c.class_name}</h4>
                <div>Учеников: <strong>${c.students_count}</strong></div>
                <div>Сдано экзаменов: <strong>${c.total_exams}</strong></div>
                <div>Зачёт: <strong>${c.pass_rate_pct}%</strong></div>
            `;
            grid.appendChild(card);

            const opt = document.createElement('option');
            opt.value = c.class_name;
            opt.textContent = c.class_name;
            filterSelect.appendChild(opt);
        });
    } catch (e) {
        console.error('Ошибка загрузки статистики классов:', e);
    }
}

async function loadTeacherSessions() {
    const classFilter = document.getElementById('filter-class').value;
    const statusFilter = document.getElementById('filter-status').value;
    const tbody = document.getElementById('teacher-sessions-table');

    let url = `${API_BASE}/teacher/sessions?`;
    if (classFilter) url += `class_name=${encodeURIComponent(classFilter)}&`;
    if (statusFilter) url += `status=${encodeURIComponent(statusFilter)}&`;

    try {
        const res = await fetch(url);
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail);

        tbody.innerHTML = '';
        if (!data.sessions || data.sessions.length === 0) {
            tbody.innerHTML = '<tr><td colspan="7" class="text-center py-4">Сданных работ пока нет</td></tr>';
            return;
        }

        data.sessions.forEach(s => {
            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td>${s.started_at}</td>
                <td><strong>${s.student_name}</strong></td>
                <td>${s.class_name}</td>
                <td>Вариант ${s.variant_id}</td>
                <td><strong>${s.total_score}/17</strong></td>
                <td><span class="verdict-label ${s.is_passed ? '' : 'failed'}" style="font-size: 11px; padding: 2px 6px;">${s.is_passed ? 'ЗАЧЕТ' : 'НЕЗАЧЕТ'}</span></td>
                <td><button class="btn btn-secondary btn-sm" onclick="openTeacherReview('${s.session_id}')">Проверить</button></td>
            `;
            tbody.appendChild(tr);
        });
    } catch (e) {
        tbody.innerHTML = `<tr><td colspan="7" class="text-center py-4 text-danger">${e.message}</td></tr>`;
    }
}

window.openTeacherReview = async function(sessionId) {
    const modal = document.getElementById('teacher-review-modal');
    const body = document.getElementById('review-modal-body');
    modal.classList.remove('hidden');
    body.innerHTML = 'Загрузка протокола...';

    try {
        const res = await fetch(`${API_BASE}/teacher/session/${sessionId}`);
        const s = await res.json();
        if (!res.ok) throw new Error(s.detail);

        let attemptsHtml = '';
        (s.attempts || []).forEach(a => {
            const audioTag = a.audio_url ? `<audio controls src="${a.audio_url}" style="width: 100%; margin-top: 6px;"></audio>` : '<em>Нет аудиозаписи</em>';
            attemptsHtml += `
                <div class="feedback-card mb-3">
                    <strong>${a.task_type.toUpperCase()}: ${a.score}/${a.max_score} баллов</strong>
                    <div><em>Расшифровка:</em> ${a.transcript || '—'}</div>
                    ${audioTag}
                </div>
            `;
        });

        body.innerHTML = `
            <div class="mb-3">
                <h4>${s.student_name} (${s.class_name}) • Вариант ${s.variant_id}</h4>
                <div>Дата: ${s.started_at} • Текущий балл: <strong>${s.total_score}/17</strong> (${s.is_passed ? 'ЗАЧЕТ' : 'НЕЗАЧЕТ'})</div>
            </div>

            <div class="mb-3">
                <h5>Аудиозаписи и ответы:</h5>
                ${attemptsHtml}
            </div>

            <div class="setup-controls mt-4">
                <h5>Ручная корректировка оценки учителем:</h5>
                <div class="form-group">
                    <label>Итоговый балл (0–17):</label>
                    <input type="number" id="override-score-input" class="form-input" min="0" max="17" value="${s.total_score}">
                </div>
                <div class="form-group">
                    <label>Комментарий преподавателя:</label>
                    <textarea id="override-comment-input" class="form-input" rows="2">${s.teacher_comment || ''}</textarea>
                </div>
                <button class="btn btn-primary" onclick="submitScoreOverride('${sessionId}')">Сохранить новую оценку</button>
            </div>
        `;
    } catch (e) {
        body.innerHTML = `<div class="text-danger">Ошибка: ${e.message}</div>`;
    }
};

window.submitScoreOverride = async function(sessionId) {
    const score = parseInt(document.getElementById('override-score-input').value, 10);
    const comment = document.getElementById('override-comment-input').value.trim();

    try {
        const res = await fetch(`${API_BASE}/teacher/session/${sessionId}/override`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ total_score: score, teacher_comment: comment })
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail);

        alert(data.message || 'Оценка сохранена');
        document.getElementById('teacher-review-modal').classList.add('hidden');
        loadTeacherSessions();
    } catch (e) {
        alert('Ошибка при сохранении: ' + e.message);
    }
};

// ================= ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ (AUDIO, TIMER, TTS) =================

// Голосовой синтез Web Speech API
function speakText(text) {
    if (!('speechSynthesis' in window)) return;
    window.speechSynthesis.cancel();

    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = 'ru-RU';
    utterance.rate = 0.95; // Естественный спокойный темп

    // Подбираем русский голос, если доступен
    const voices = window.speechSynthesis.getVoices();
    const ruVoice = voices.find(v => v.lang.startsWith('ru'));
    if (ruVoice) utterance.voice = ruVoice;

    window.speechSynthesis.speak(utterance);
}

// Запись аудио
async function startAudioRecording(timerDisplayEl, onDataAvailable) {
    state.audioChunks = [];
    state.recordingSeconds = 0;

    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });

    // Проверяем поддерживаемый MIME
    let mimeType = 'audio/webm;codecs=opus';
    if (!MediaRecorder.isTypeSupported(mimeType)) {
        mimeType = 'audio/webm';
        if (!MediaRecorder.isTypeSupported(mimeType)) mimeType = '';
    }

    state.mediaRecorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);

    state.mediaRecorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) state.audioChunks.push(e.data);
    };

    state.mediaRecorder.start(250); // Чанки каждые 250 мс

    // Запуск таймера
    clearInterval(state.recordingTimerInterval);
    state.recordingTimerInterval = setInterval(() => {
        state.recordingSeconds++;
        const m = String(Math.floor(state.recordingSeconds / 60)).padStart(2, '0');
        const s = String(state.recordingSeconds % 60).padStart(2, '0');
        if (timerDisplayEl) timerDisplayEl.textContent = `${m}:${s}`;
    }, 1000);
}

function stopAudioRecording() {
    return new Promise((resolve) => {
        clearInterval(state.recordingTimerInterval);
        if (!state.mediaRecorder) {
            resolve(new Blob());
            return;
        }

        state.mediaRecorder.onstop = () => {
            const blob = new Blob(state.audioChunks, { type: state.mediaRecorder.mimeType || 'audio/webm' });
            // Останавливаем микрофон
            state.mediaRecorder.stream.getTracks().forEach(t => t.stop());
            resolve(blob);
        };

        if (state.mediaRecorder.state !== 'inactive') {
            state.mediaRecorder.stop();
        }
    });
}

// Таймер обратного отсчета
function startCountdown(totalSeconds, displayEl, onComplete) {
    clearInterval(state.countdownInterval);
    let remaining = totalSeconds;

    const updateDisplay = () => {
        const m = String(Math.floor(remaining / 60)).padStart(2, '0');
        const s = String(remaining % 60).padStart(2, '0');
        if (displayEl) displayEl.textContent = `${m}:${s}`;
    };

    updateDisplay();

    state.countdownInterval = setInterval(() => {
        remaining--;
        if (remaining <= 0) {
            clearInterval(state.countdownInterval);
            updateDisplay();
            if (onComplete) onComplete();
        } else {
            updateDisplay();
        }
    }, 1000);
}

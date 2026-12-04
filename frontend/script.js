/**
 * ТРЕНАЖЁР УСТНОГО СОБЕСЕДОВАНИЯ
 * Клиентская логика: Экзаменационный трек 2027 (17 баллов),
 * Web Speech TTS, MediaRecorder, школьная аутентификация и панель учителя.
 */

const API_BASE = '/api';
const REGULATION = Object.freeze({textPreparation: 300, monologuePreparation: 120, readingAnswer: 120, dialogueAnswer: 240, monologueAnswer: 180, silence: 20});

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
    const authReady = checkAuth();
    initExamHandlers(authReady);
    initPracticeHandlers();
    initTeacherHandlers();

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
            loadPracticeTask(document.querySelector('.task-tab-btn.active').dataset.practiceType);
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

// ================= АВТОРИЗАЦИЯ =================
async function checkAuth() {
    try { localStorage.removeItem('school_student_info'); } catch {}
    try {
        const res = await fetch(`${API_BASE}/auth/me`);
        if (!res.ok) throw new Error('Не удалось проверить вход');
        const data = await res.json();
        setUser(data.authenticated ? data.user : null);
    } catch { setUser(null); }
}

function setUser(user) {
    if (state.user?.id !== user?.id) {
        state.currentSessionId = null;
        document.getElementById('teacher-classes-grid').replaceChildren();
        document.getElementById('teacher-sessions-table').replaceChildren();
        document.getElementById('filter-class').replaceChildren(new Option('Все классы', ''));
        document.getElementById('filter-status').value = '';
        document.getElementById('teacher-review-modal').classList.add('hidden');
        switchExamStep('setup');
    }
    state.user = user;
    document.getElementById('header-user-name').textContent = user
        ? (user.role === 'teacher' ? user.full_name : `${user.full_name} (${user.class_name})`)
        : 'Войти';
    document.getElementById('nav-teacher-btn').classList.toggle('hidden', Boolean(user && user.role !== 'teacher'));
    document.getElementById('auth-current-user').classList.toggle('hidden', !user);
    document.getElementById('auth-current-user-name').textContent = user
        ? `${user.full_name} · ${user.school_name || 'Школа не назначена'}` : '';
    document.getElementById('exam-account-note').textContent = user?.role === 'student'
        ? `Результат пробного экзамена будет виден учителям вашей школы в журнале класса ${user.class_name}.`
        : 'Можно пройти пробный экзамен без входа. Чтобы результат увидел учитель, войдите как ученик до начала экзамена.';
    document.getElementById('teacher-school-name').textContent = user?.school_name
        ? `${user.school_name} · Работы и записи учеников` : 'Результаты учеников вашей школы.';
}

function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
}

function clearAuthErrors(form) {
    form.querySelectorAll('.field-error').forEach(error => error.remove());
    form.querySelectorAll('[aria-invalid]').forEach(input => {
        input.removeAttribute('aria-invalid');
        const ids = (input.getAttribute('aria-describedby') || '').split(' ').filter(id => id && !id.endsWith('-error'));
        if (ids.length) input.setAttribute('aria-describedby', ids.join(' '));
        else input.removeAttribute('aria-describedby');
    });
    const summary = form.querySelector('.form-error');
    summary.textContent = '';
    summary.classList.add('hidden');
}

function showAuthError(form, error) {
    clearAuthErrors(form);
    const detail = error.detail;
    let fields = detail?.fields || {};
    if (Array.isArray(detail)) {
        fields = {};
        detail.forEach(item => {
            const field = item.loc?.[1];
            if (field) fields[field] = 'Проверьте значение и требования к этому полю.';
        });
        if (detail.some(item => String(item.msg).includes('Пароли не совпадают'))) {
            fields.password_confirmation = 'Пароли не совпадают.';
        }
    }
    let firstInput;
    Object.entries(fields).forEach(([name, message]) => {
        const input = form.elements.namedItem(name);
        if (!input || input.type === 'hidden') return;
        const note = document.createElement('p');
        note.id = `${input.id}-error`;
        note.className = 'field-error';
        note.textContent = message;
        input.setAttribute('aria-invalid', 'true');
        input.setAttribute('aria-describedby', `${input.getAttribute('aria-describedby') || ''} ${note.id}`.trim());
        input.insertAdjacentElement('afterend', note);
        firstInput ||= input;
    });
    const summary = form.querySelector('.form-error');
    summary.textContent = firstInput ? 'Проверьте отмеченные поля.'
        : (typeof detail === 'string' ? detail : error.message || 'Не удалось выполнить запрос. Повторите попытку.');
    summary.classList.remove('hidden');
    firstInput?.focus();
}

async function authRequest(path, data) {
    let response;
    try {
        response = await fetch(`${API_BASE}/auth/${path}`, {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)
        });
    } catch { throw new Error('Нет связи с сервером. Проверьте подключение и повторите попытку.'); }
    let result;
    try { result = await response.json(); }
    catch { throw new Error('Сервер вернул неполный ответ. Повторите попытку.'); }
    if (!response.ok) {
        const error = new Error('Не удалось выполнить запрос. Повторите попытку.');
        error.detail = result.detail;
        throw error;
    }
    return result;
}

// ================= МОДАЛЬНОЕ ОКНО АВТОРИЗАЦИИ =================
function initAuthModal() {
    const modal = document.getElementById('auth-modal');
    const studentPanel = document.getElementById('student-auth-panel');
    const studentLogin = document.getElementById('student-login-form');
    const studentRegister = document.getElementById('student-register-form');
    const loginForm = document.getElementById('teacher-login-form');
    const registerForm = document.getElementById('teacher-register-form');
    const schoolSelect = document.getElementById('student-school-input');
    const citySelect = document.getElementById('student-city-input');
    const schoolName = document.getElementById('teacher-school-input');
    const schoolId = document.getElementById('teacher-school-id');
    const invitation = document.getElementById('teacher-invitation-input');
    const schoolStatus = document.getElementById('teacher-school-status');
    const password = document.getElementById('teacher-new-pass-input');
    const confirmation = document.getElementById('teacher-confirm-pass-input');
    let previousFocus;
    let resolvedCode = '';
    let schools = [];

    const open = () => {
        previousFocus = document.activeElement;
        modal.classList.remove('hidden');
        modal.querySelector('.modal-close').focus();
    };
    const close = () => {
        modal.classList.add('hidden');
        previousFocus?.focus();
    };
    document.getElementById('user-profile-btn').addEventListener('click', open);
    document.getElementById('btn-close-auth').addEventListener('click', close);
    modal.addEventListener('click', event => { if (event.target === modal) close(); });
    modal.addEventListener('keydown', event => {
        if (event.key === 'Escape') { event.preventDefault(); close(); }
        if (event.key !== 'Tab') return;
        const elements = [...modal.querySelectorAll('button, input, select, a[href]')]
            .filter(element => !element.disabled && element.type !== 'hidden' && element.getClientRects().length);
        const first = elements[0], last = elements.at(-1);
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    });

    document.querySelectorAll('.auth-tab-btn').forEach(button => button.addEventListener('click', () => {
        document.querySelectorAll('.auth-tab-btn').forEach(item => {
            item.classList.toggle('active', item === button);
            item.setAttribute('aria-pressed', String(item === button));
        });
        document.getElementById('auth-title').textContent = button.dataset.authTab === 'teacher' ? 'Аккаунт преподавателя' : 'Аккаунт ученика';
        studentPanel.classList.toggle('active', button.dataset.authTab === 'student');
        document.getElementById('teacher-auth-panel').classList.toggle('active', button.dataset.authTab === 'teacher');
    }));
    function bindAuthModes(role, login, register) {
        const buttons = document.querySelectorAll(`[data-${role}-mode]`);
        buttons.forEach(button => button.addEventListener('click', () => {
            const registering = button.dataset[`${role}Mode`] === 'register';
            buttons.forEach(item => {
                item.classList.toggle('active', item === button);
                item.setAttribute('aria-pressed', String(item === button));
            });
            login.classList.toggle('hidden', registering);
            register.classList.toggle('hidden', !registering);
        }));
    }
    bindAuthModes('student', studentLogin, studentRegister);
    bindAuthModes('teacher', loginForm, registerForm);

    function refreshSchoolSelect() {
        schoolSelect.replaceChildren(new Option(citySelect.value ? 'Выберите школу' : 'Сначала выберите город', ''));
        const matching = schools.filter(school => school.city === citySelect.value);
        matching.forEach(school => schoolSelect.add(new Option(school.name, school.id)));
        schoolSelect.disabled = !matching.length;
    }
    citySelect.addEventListener('change', refreshSchoolSelect);

    async function loadSchools() {
        const notice = document.getElementById('auth-schools-status');
        const retry = document.getElementById('btn-retry-schools');
        retry.classList.add('hidden');
        notice.classList.add('hidden');
        studentRegister.querySelector('[type=submit]').disabled = true;
        citySelect.disabled = true;
        schoolSelect.disabled = true;
        try {
            const response = await fetch(`${API_BASE}/auth/schools`);
            if (!response.ok) throw new Error();
            const data = await response.json();
            schools = data.schools.filter(school => school.city);
            const cities = [...new Set(schools.map(school => school.city))].sort((a, b) => a.localeCompare(b, 'ru'));
            citySelect.replaceChildren(new Option('Выберите город', ''));
            cities.forEach(city => citySelect.add(new Option(city, city)));
            citySelect.disabled = !cities.length;
            studentRegister.querySelector('[type=submit]').disabled = !cities.length;
            refreshSchoolSelect();
            if (!cities.length) {
                notice.textContent = 'Регистрация пока недоступна: ни один город не подключён.';
                notice.classList.remove('hidden');
            }
        } catch {
            schools = [];
            citySelect.replaceChildren(new Option('Список городов недоступен', ''));
            refreshSchoolSelect();
            notice.textContent = 'Не удалось загрузить школы. Проверьте подключение и повторите попытку.';
            notice.classList.remove('hidden');
            retry.classList.remove('hidden');
        }
    }
    document.getElementById('btn-retry-schools').addEventListener('click', loadSchools);
    void loadSchools();

    const checkPasswords = () => confirmation.setCustomValidity(
        confirmation.value && confirmation.value !== password.value ? 'Пароли не совпадают.' : ''
    );
    password.addEventListener('input', checkPasswords);
    confirmation.addEventListener('input', checkPasswords);
    invitation.addEventListener('input', () => {
        resolvedCode = '';
        schoolId.value = '';
        schoolName.value = '';
        schoolStatus.textContent = '';
    });
    async function resolveInvitation() {
        const code = invitation.value.trim();
        if (resolvedCode === code && schoolId.value) return true;
        if (!code) return false;
        schoolStatus.textContent = 'Проверяем код приглашения…';
        try {
            const school = await authRequest('resolve-school', {invitation_code: code});
            if (invitation.value.trim() !== code) return false;
            schoolId.value = school.id;
            schoolName.value = school.name;
            schoolStatus.textContent = 'Школа найдена.';
            resolvedCode = code;
            clearAuthErrors(registerForm);
            return true;
        } catch (error) {
            if (invitation.value.trim() !== code) return false;
            schoolStatus.textContent = '';
            schoolId.value = '';
            schoolName.value = '';
            showAuthError(registerForm, error);
            return false;
        }
    }
    invitation.addEventListener('blur', () => { if (invitation.value.trim()) void resolveInvitation(); });

    async function submitAuth(event, handler) {
        event.preventDefault();
        const form = event.currentTarget;
        const button = form.querySelector('[type=submit]');
        if (button.disabled) return;
        clearAuthErrors(form);
        const originalLabel = button.textContent;
        button.disabled = true;
        button.textContent = 'Подождите…';
        form.setAttribute('aria-busy', 'true');
        try { await handler(); }
        catch (error) { showAuthError(form, error); }
        finally {
            button.textContent = originalLabel;
            button.disabled = form === studentRegister && !schools.length;
            form.removeAttribute('aria-busy');
        }
    }
    for (const [form, endpoint] of [[studentLogin, 'login-student'], [studentRegister, 'register-student']]) {
        form.addEventListener('submit', event => submitAuth(event, async () => {
            const values = Object.fromEntries(new FormData(form));
            values.username = values.username.trim();
            const data = await authRequest(endpoint, values);
            setUser(data.user);
            form.reset();
            refreshSchoolSelect();
            close();
            switchView('exam');
        }));
    }
    loginForm.addEventListener('submit', event => submitAuth(event, async () => {
        const data = await authRequest('login', {username: loginForm.elements.username.value.trim(), password: loginForm.elements.password.value});
        setUser(data.user);
        loginForm.reset();
        close();
        switchView('teacher');
    }));
    registerForm.addEventListener('submit', event => submitAuth(event, async () => {
        if (!await resolveInvitation()) return;
        const values = Object.fromEntries(new FormData(registerForm));
        values.username = values.username.trim();
        values.full_name = values.full_name.trim();
        const data = await authRequest('register-teacher', values);
        setUser(data.user);
        registerForm.reset();
        resolvedCode = '';
        schoolName.value = '';
        schoolStatus.textContent = '';
        close();
        switchView('teacher');
    }));
    document.getElementById('btn-logout').addEventListener('click', async event => {
        event.currentTarget.disabled = true;
        try {
            await authRequest('logout', {});
            setUser(null);
            [studentLogin, studentRegister, loginForm, registerForm].forEach(form => { form.reset(); clearAuthErrors(form); });
            refreshSchoolSelect();
            resolvedCode = '';
            schoolName.value = '';
            schoolStatus.textContent = '';
            close();
            switchView('exam');
        } catch (error) {
            const forms = studentPanel.classList.contains('active') ? [studentLogin, studentRegister] : [loginForm, registerForm];
            showAuthError(forms.find(form => !form.classList.contains('hidden')), error);
        }
        finally { document.getElementById('btn-logout').disabled = false; }
    });
}

// ================= ТЕСТ МИКРОФОНА =================
function initMicTest() {
    const btnTest = document.getElementById('btn-test-mic');
    const btnListen = document.getElementById('btn-listen-mic');
    const audio = document.getElementById('mic-test-audio');
    const statusText = document.getElementById('mic-status-text');
    const meterBar = document.getElementById('mic-meter-bar');
    let recordingUrl = null;

    const resetPlayback = () => { btnListen.textContent = 'Прослушать запись'; };
    audio.addEventListener('ended', resetPlayback);
    audio.addEventListener('pause', resetPlayback);
    btnListen.addEventListener('click', async () => {
        if (!audio.paused) {
            audio.pause();
            audio.currentTime = 0;
            return;
        }
        try {
            audio.currentTime = 0;
            await audio.play();
            btnListen.textContent = 'Остановить прослушивание';
        } catch (error) {
            resetPlayback();
            statusText.textContent = 'Не удалось воспроизвести запись. Проверьте звук или запишите ещё раз.';
        }
    });

    btnTest.addEventListener('click', async () => {
        let stream;
        let audioCtx;
        let recorder;
        let timer;
        let active = false;
        try {
            btnTest.disabled = true;
            btnListen.disabled = true;
            audio.pause();
            audio.removeAttribute('src');
            audio.load();
            if (recordingUrl) URL.revokeObjectURL(recordingUrl);
            recordingUrl = null;
            statusText.textContent = 'Скажите несколько слов: идёт запись на 3 секунды…';
            stream = await navigator.mediaDevices.getUserMedia({audio: true});
            audioCtx = new (window.AudioContext || window.webkitAudioContext)();
            await audioCtx.resume();
            const source = audioCtx.createMediaStreamSource(stream);
            const analyser = audioCtx.createAnalyser();
            analyser.fftSize = 256;
            source.connect(analyser);
            recorder = audioRecorder(stream);
            const chunks = [];
            recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
            const dataArray = new Uint8Array(analyser.frequencyBinCount);
            active = true;
            let peakLevel = 0;
            let interrupted = false;
            const updateMeter = () => {
                if (!active) return;
                analyser.getByteFrequencyData(dataArray);
                const avg = dataArray.reduce((sum, value) => sum + value, 0) / dataArray.length;
                const pct = Math.min(100, Math.round((avg / 128) * 100 * 1.5));
                peakLevel = Math.max(peakLevel, pct);
                meterBar.style.width = pct + '%';
                requestAnimationFrame(updateMeter);
            };
            await new Promise((resolve, reject) => {
                recorder.onstop = resolve;
                recorder.onerror = () => reject(new Error('Ошибка записи микрофона'));
                stream.getAudioTracks().forEach(track => track.addEventListener('ended', () => {
                    if (!active) return;
                    interrupted = true;
                    if (recorder.state !== 'inactive') recorder.stop();
                }));
                recorder.start();
                updateMeter();
                timer = setTimeout(() => {
                    if (recorder.state !== 'inactive') recorder.stop();
                }, 3000);
            });
            if (interrupted) throw new Error('Микрофон отключён во время записи');
            const blob = new Blob(chunks, {type: recorder.mimeType});
            if (!blob.size) throw new Error('Запись пуста');
            recordingUrl = URL.createObjectURL(blob);
            audio.src = recordingUrl;
            btnListen.disabled = false;
            statusText.textContent = peakLevel >= 5
                ? 'Запись готова. Прослушайте её, чтобы проверить звук.'
                : 'Звук не обнаружен. Прослушайте запись и проверьте громкость микрофона.';
        } catch (err) {
            statusText.textContent = err.name === 'NotAllowedError'
                ? 'Разрешите доступ к микрофону в настройках браузера.'
                : 'Не удалось записать звук. Проверьте подключение микрофона и повторите проверку.';
        } finally {
            active = false;
            clearTimeout(timer);
            if (recorder && recorder.state !== 'inactive') recorder.stop();
            stream?.getTracks().forEach(track => track.stop());
            if (audioCtx && audioCtx.state !== 'closed') await audioCtx.close();
            meterBar.style.width = '0%';
            btnTest.disabled = false;
        }
    });
}

// ================= ПРОБНЫЙ ЭКЗАМЕН =================
let examFullRecording = null;
let examRecordingUploaded = false;
let examEvaluationJobs = [];
let examGrading = false;

function lockNavigation(locked) {
    document.querySelectorAll('.nav-btn, .task-tab-btn, #user-profile-btn').forEach(button => { button.disabled = locked; });
}

function initExamHandlers(authReady) {
    document.getElementById('btn-start-exam').addEventListener('click', async event => {
        event.currentTarget.disabled = true;
        lockNavigation(true);
        try {
            await authReady;
            await beginContinuousCapture('exam');
            const response = await fetch(`${API_BASE}/exam/start`, {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({variant_id: Number(document.getElementById('variant-select').value)})
            });
            const data = await readApiResponse(response);
            state.currentSessionId = data.session_id;
            state.variantId = data.variant_id;
            state.readingTask = data.reading_task;
            state.dialogueTask = data.dialogue_task;
            state.dialogueQuestions = data.dialogue_task.questions;
            state.monologueOptions = selectMonologueOptions(data.monologue_options);
            state.examRecordings = {reading: null, dialogue: [], monologue: null};
            examFullRecording = null;
            examRecordingUploaded = false;
            examEvaluationJobs = [];
            document.getElementById('exam-notes').value = '';
            document.getElementById('monologue-notes').value = '';
            startPreparationPart1();
        } catch (error) {
            await endContinuousCapture();
            lockNavigation(false);
            alert(getApiErrorMessage(error.message));
        } finally {
            document.getElementById('btn-start-exam').disabled = false;
        }
    });

    for (const [kind, timer, hint] of [
        ['reading', 'reading-record-timer', 'reading-recorder-hint'],
        ['dialogue', 'dialogue-record-timer', 'dialogue-recorder-hint'],
        ['mono', 'mono-record-timer', 'mono-recorder-hint']
    ]) {
        const record = document.getElementById(`btn-${kind}-record`);
        const stop = document.getElementById(`btn-${kind}-stop`);
        record.addEventListener('click', async () => {
            record.disabled = true;
            try {
                await startAudioRecording(document.getElementById(timer));
                record.classList.add('hidden');
                stop.classList.remove('hidden');
                stop.disabled = false;
                document.getElementById(hint).textContent = kind === 'reading'
                    ? 'Идёт запись чтения. После 20 секунд тишины ответ завершится автоматически.'
                    : 'Идёт запись ответа.';
            } catch (error) {
                document.getElementById(hint).textContent = 'Не удалось начать запись. Проверьте микрофон и повторите.';
                record.classList.remove('hidden');
            } finally {
                record.disabled = false;
            }
        });
    }

    document.getElementById('btn-reading-stop').addEventListener('click', async event => {
        event.currentTarget.disabled = true;
        state.examRecordings.reading = await stopAudioRecording();
        startDialogueTask();
    });
    document.getElementById('btn-dialogue-stop').addEventListener('click', async event => {
        event.currentTarget.disabled = true;
        state.examRecordings.dialogue.push(await stopAudioRecording());
        state.currentDialogueIndex++;
        if (state.currentDialogueIndex < state.dialogueQuestions.length) renderCurrentDialogueQuestion();
        else startPreparationPart2();
    });
    document.getElementById('btn-prep2-start').addEventListener('click', () => {
        if (!state.selectedMonologue) return;
        document.getElementById('theme-selector-grid').classList.add('hidden');
        document.getElementById('btn-prep2-start').classList.add('hidden');
        document.getElementById('prep2-material').classList.remove('hidden');
        showMonologueMaterial(document.getElementById('prep2-plan'), state.selectedMonologue);
        startCountdown(REGULATION.monologuePreparation, document.getElementById('prep2-timer'), startMonologueTask,
            document.getElementById('btn-prep2-answer'));
    });
    document.getElementById('btn-mono-stop').addEventListener('click', async event => {
        event.currentTarget.disabled = true;
        state.examRecordings.monologue = await stopAudioRecording();
        examFullRecording = await endContinuousCapture();
        examEvaluationJobs = [
            {task: {...state.readingTask, task_type: 'reading', task_id: state.variantId}, audio: state.examRecordings.reading},
            ...state.dialogueQuestions.map((question, index) => ({task: {task_type: 'dialogue', task_id: state.variantId}, question, audio: state.examRecordings.dialogue[index]})),
            {task: {...state.selectedMonologue, task_type: 'monologue', task_id: state.selectedMonologue.id}, audio: state.examRecordings.monologue}
        ];
        await gradeExam();
    });
    document.getElementById('btn-retry-exam').addEventListener('click', gradeExam);
    document.getElementById('btn-restart-interrupted').addEventListener('click', () => {
        lockNavigation(false);
        switchExamStep('setup');
    });
    document.getElementById('btn-download-exam').addEventListener('click', () => downloadAudio(examFullRecording, 'sobesedovanie'));
    document.getElementById('btn-print-protocol').addEventListener('click', () => window.print());
    document.getElementById('btn-new-exam').addEventListener('click', () => switchExamStep('setup'));
}

function startPreparationPart1() {
    switchExamStep('prep1');
    document.getElementById('prep1-text-title').textContent = `Вариант ${state.variantId}`;
    document.getElementById('prep1-text-body').textContent = state.readingTask.content;
    startCountdown(REGULATION.textPreparation, document.getElementById('prep1-timer'), startReadingTask,
        document.getElementById('btn-prep1-answer'));
}

async function startReadingTask() {
    const capture = continuousCapture;
    switchExamStep('reading');
    document.getElementById('btn-reading-record').classList.add('hidden');
    document.getElementById('btn-reading-stop').classList.add('hidden');
    document.getElementById('reading-task-content').textContent = state.readingTask.content;
    document.getElementById('reading-record-timer').textContent = '02:00';
    document.getElementById('btn-reading-stop').disabled = false;
    await speakText('Задание первое. Выразительно прочитайте текст вслух.');
    if (!capture || continuousCapture !== capture) return;
    document.getElementById('btn-reading-record').click();
}

function startDialogueTask() {
    // Убираем исходный текст, оставляем заметки. Вопросы показываются по очереди.
    document.getElementById('prep1-text-body').textContent = '';
    document.getElementById('reading-task-content').textContent = '';
    document.getElementById('dialogue-notes').value = document.getElementById('exam-notes').value;
    state.currentDialogueIndex = 0;
    state.dialogueStartedAt = Date.now();
    switchExamStep('dialogue');
    renderCurrentDialogueQuestion();
}

async function renderCurrentDialogueQuestion() {
    const capture = continuousCapture;
    const current = state.dialogueQuestions[state.currentDialogueIndex];
    document.getElementById('dialogue-q-number').textContent = `Вопрос ${current.index} из 5`;
    document.getElementById('dialogue-q-text').textContent = current.text;
    document.getElementById('dialogue-progress-fill').style.width = `${(state.currentDialogueIndex + 1) * 20}%`;
    document.getElementById('dialogue-record-timer').textContent = '00:00';
    document.getElementById('btn-dialogue-stop').classList.add('hidden');
    document.getElementById('btn-dialogue-record').classList.add('hidden');
    document.getElementById('dialogue-recorder-hint').textContent = 'Слушайте вопрос.';
    await speakText(current.text);
    if (!capture || continuousCapture !== capture) return;
    document.getElementById('btn-dialogue-record').click();
}

function selectMonologueOptions(options) {
    const selected = ['photo', 'narration', 'reasoning'].map(type => options.find(option => option.theme_type === type));
    if (selected.some(option => !option)) throw new Error('Для монолога нужны три темы: описание, повествование и рассуждение.');
    return selected;
}

function renderThemeChoices(container, options, choose) {
    container.replaceChildren();
    options.forEach(option => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'theme-card';
        button.setAttribute('aria-pressed', 'false');
        button.textContent = option.title;
        button.addEventListener('click', () => {
            container.querySelectorAll('button').forEach(item => {
                item.classList.remove('selected');
                item.setAttribute('aria-pressed', 'false');
            });
            button.classList.add('selected');
            button.setAttribute('aria-pressed', 'true');
            choose(option);
        });
        container.appendChild(button);
    });
}

function showMonologueMaterial(container, task) {
    container.textContent = '';
    if (task.theme_type === 'photo' && task.image_url) {
        const image = document.createElement('img');
        image.src = task.image_url;
        image.alt = 'Фотография к монологу';
        image.className = 'task-photo';
        container.appendChild(image);
    }
    const text = document.createElement('div');
    text.textContent = task.content;
    container.appendChild(text);
}

function startPreparationPart2() {
    switchExamStep('prep2');
    state.selectedMonologue = null;
    document.getElementById('prep2-timer').textContent = '02:00';
    document.getElementById('prep2-material').classList.add('hidden');
    const grid = document.getElementById('theme-selector-grid');
    grid.classList.remove('hidden');
    const start = document.getElementById('btn-prep2-start');
    start.classList.remove('hidden');
    start.disabled = true;
    renderThemeChoices(grid, state.monologueOptions, option => {
        state.selectedMonologue = option;
        start.disabled = false;
    });
}

async function startMonologueTask() {
    const capture = continuousCapture;
    switchExamStep('monologue');
    document.getElementById('btn-mono-record').classList.add('hidden');
    const mono = state.selectedMonologue;
    document.getElementById('active-mono-title').textContent = mono.title;
    document.getElementById('mono-task-text').textContent = mono.content;
    const notes = document.getElementById('monologue-notes').value;
    if (notes) document.getElementById('mono-task-text').textContent += `\n\nЗаметки:\n${notes}`;
    document.getElementById('mono-photo-container').classList.toggle('hidden', mono.theme_type !== 'photo');
    if (mono.image_url) document.getElementById('mono-task-img').src = mono.image_url;
    document.getElementById('mono-record-timer').textContent = '00:00';
    document.getElementById('btn-mono-stop').classList.add('hidden');
    await speakText('Начинайте монолог. На ответ отводится примерно три минуты.');
    if (!capture || continuousCapture !== capture) return;
    document.getElementById('btn-mono-record').click();
}

async function gradeExam() {
    if (examGrading) return;
    examGrading = true;
    switchExamStep('analyzing');
    document.getElementById('exam-analysis-title').textContent = 'Проверка ответов';
    const status = document.getElementById('exam-analysis-status');
    document.getElementById('btn-retry-exam').classList.add('hidden');
    document.getElementById('btn-restart-interrupted').classList.add('hidden');
    document.getElementById('exam-analysis-spinner').classList.remove('hidden');
    try {
        if (!examRecordingUploaded) {
            status.textContent = 'Сохраняем полную аудиозапись.';
            const form = new FormData();
            form.append('audio', examFullRecording, 'exam.webm');
            await readApiResponse(await fetch(`${API_BASE}/exam/${state.currentSessionId}/recording`, {method: 'POST', body: form}));
            examRecordingUploaded = true;
        }
        for (let index = 0; index < examEvaluationJobs.length; index++) {
            const job = examEvaluationJobs[index];
            if (job.done) continue;
            status.textContent = `Проверяем ответ ${index + 1} из ${examEvaluationJobs.length}. При перегрузке сервиса запрос повторяется автоматически.`;
            const {endpoint, formData} = createPracticeRequest(job.task, job.question, job.audio);
            formData.append('session_id', state.currentSessionId);
            await readApiResponse(await fetch(endpoint, {method: 'POST', body: formData}));
            job.done = true;
        }
        status.textContent = 'Проверяем грамотность речи по полной записи. При перегрузке сервиса запрос повторяется автоматически.';
        await readApiResponse(await fetch(`${API_BASE}/exam/${state.currentSessionId}/finalize`, {method: 'POST'}));
        await loadExamProtocol(state.currentSessionId);
        lockNavigation(false);
    } catch (error) {
        status.textContent = `Проверка не завершена: ${error.message} Запись сохранена в этой вкладке; можно скачать её и повторить проверку.`;
        document.getElementById('btn-retry-exam').classList.remove('hidden');
    } finally {
        document.getElementById('exam-analysis-spinner').classList.add('hidden');
        examGrading = false;
    }
}

async function loadExamProtocol(sessionId) {
    const session = await readApiResponse(await fetch(`${API_BASE}/exam/${sessionId}`));
    renderProtocol(session);
    switchExamStep('results');
}


function renderProtocol(s) {
    document.getElementById('res-student-name').textContent = s.student_name || 'Ученик';
    document.getElementById('res-student-class').textContent = s.class_name || '—';
    document.getElementById('res-variant-num').textContent = s.variant_id || 1;
    document.getElementById('res-exam-date').textContent = s.completed_at ? new Date(s.completed_at).toLocaleString('ru-RU') : new Date().toLocaleString('ru-RU');

    document.getElementById('res-total-score').textContent = s.total_score;
    const verdictBadge = document.getElementById('res-verdict-badge');
    if (s.is_passed) {
        verdictBadge.textContent = 'Зачёт';
        verdictBadge.className = 'verdict-label';
    } else {
        verdictBadge.textContent = 'Незачёт';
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
        <tr class="group-row"><td colspan="4">Чтение и беседа по тексту</td></tr>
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
        <tr class="group-row"><td colspan="4">Монолог</td></tr>
        <tr>
            <td><strong>Задание 3</strong></td>
            <td>Монолог по выбору: не менее 10 фраз (М1 Коммуникация 2б, М2 Логика 1б)</td>
            <td>3</td>
            <td><strong>${mScore}</strong></td>
        </tr>
        <tr class="group-row"><td colspan="4">Грамотность речи</td></tr>
        <tr>
            <td><strong>Р1–Р3</strong></td>
            <td>Орфоэпические (Р1 - 2б), грамматические (Р2 - 2б), речевые нормы (Р3 - 2б)</td>
            <td>6</td>
            <td><strong>${spScore}</strong></td>
        </tr>
        <tr class="total-row">
            <td colspan="2"><strong>Итого · зачёт от 10 баллов</strong></td>
            <td><strong>17</strong></td>
            <td><strong>${s.total_score}</strong></td>
        </tr>
    `;

    // DSP метрики (берем из попытки чтения)
    let readingDsp = null;
    if (s.attempts) {
        const rAtt = s.attempts.find(a => a.task_type === 'reading');
        if (rAtt && rAtt.dsp) readingDsp = rAtt.dsp;
    }

    document.getElementById('dsp-wpm').textContent = '—';
    document.getElementById('dsp-wpm-status').textContent = 'Нет данных';
    document.getElementById('dsp-pauses').textContent = '—';
    document.getElementById('dsp-speech-time').textContent = '—';
    if (readingDsp) {
        document.getElementById('dsp-wpm').textContent = `${readingDsp.wpm} сл/мин`;
        document.getElementById('dsp-wpm-status').textContent = readingDsp.tempo_status || 'Темп не определён';
        document.getElementById('dsp-pauses').textContent = `${readingDsp.justified_pauses_pct}%`;
        document.getElementById('dsp-speech-time').textContent = `${readingDsp.speech_duration_sec} сек`;
    }

    // Аудиоплееры
    const fullDownload = document.getElementById('btn-download-full-exam');
    fullDownload.href = s.full_recording_url || '';
    fullDownload.download = s.full_recording_url ? s.full_recording_url.split('/').pop() : '';
    fullDownload.className = s.full_recording_url ? 'btn btn-secondary' : 'btn btn-secondary hidden';
    const audioList = document.getElementById('res-audio-list');
    audioList.textContent = 'Нет сохранённых записей.';
    if (s.attempts?.some(att => att.audio_url)) audioList.textContent = '';
    if (s.full_recording_url) {
        audioList.textContent = '';
        const item = document.createElement('div');
        item.className = 'audio-item';
        const label = document.createElement('strong');
        label.textContent = 'Собеседование целиком';
        const audio = document.createElement('audio');
        audio.controls = true;
        audio.src = s.full_recording_url;
        item.append(label, audio);
        audioList.appendChild(item);
    }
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
                 (s.is_passed ? 'Достигнут порог зачёта — 10 баллов.' : 'До зачёта нужно набрать 10 баллов.');
    }
    feedbackBox.replaceChildren();
    const general = document.createElement('p');
    general.textContent = fbText;
    feedbackBox.appendChild(general);
    for (const [type, title] of [['reading', 'Чтение'], ['dialogue', 'Беседа'], ['monologue', 'Монолог']]) {
        const attempt = s.attempts?.find(item => item.task_type === type);
        appendCriteriaFeedback(feedbackBox, attempt?.criteria, title);
    }
    appendCriteriaFeedback(feedbackBox, s.feedback?.criteria, 'Грамотность речи');
}

function appendCriteriaFeedback(container, criteria, title = 'Баллы по критериям') {
    if (!criteria || typeof criteria !== 'object') return;
    const items = Object.entries(criteria).filter(([, item]) => item && Number.isInteger(item.score) && Number.isInteger(item.max_score));
    if (!items.length) return;
    const section = document.createElement('section');
    section.className = 'mb-3';
    const heading = document.createElement('h4');
    heading.textContent = title;
    section.appendChild(heading);
    items.sort(([a], [b]) => a.localeCompare(b, 'ru')).forEach(([code, item]) => {
        const row = document.createElement('p');
        row.textContent = `${code}${item.name ? ` · ${item.name}` : ''}: ${item.score} из ${item.max_score}${item.comment ? ` — ${item.comment}` : ''}`;
        section.appendChild(row);
    });
    container.appendChild(section);
}

// ================= ТРЕНИРОВКА ПО РЕГЛАМЕНТУ =================
let activePracticeTask = null;
let practiceBusy = false;
let practiceLoadId = 0;
let practiceReading = null;
let practiceQuestions = [];
let practiceCurrentIndex = 0;
let practiceRecordings = [];
let practiceResults = [];
let practiceFullRecording = null;
let practiceStopReasons = [];

function setPracticeBusy(busy) {
    practiceBusy = busy;
    lockNavigation(busy);
    document.querySelectorAll('#practice-themes button').forEach(button => { button.disabled = busy; });
}

function getPracticeQuestion() {
    return activePracticeTask?.task_type === 'dialogue' ? practiceQuestions[practiceCurrentIndex] : null;
}

function initPracticeHandlers() {
    const tabs = document.querySelectorAll('.task-tab-btn');
    tabs.forEach(tab => tab.addEventListener('click', () => {
        if (practiceBusy) return;
        tabs.forEach(button => button.classList.toggle('active', button === tab));
        loadPracticeTask(tab.dataset.practiceType);
    }));
    document.getElementById('btn-practice-record').addEventListener('click', startPracticePreparation);
    document.getElementById('btn-practice-retry').addEventListener('click', gradePractice);
    document.getElementById('btn-practice-download').addEventListener('click', () => downloadAudio(practiceFullRecording, 'trenirovka'));
    document.getElementById('btn-practice-stop').addEventListener('click', async event => {
        event.currentTarget.disabled = true;
        practiceStopReasons.push(state.recordingStopReason || 'manual');
        practiceRecordings.push(await stopAudioRecording());
        if (activePracticeTask.task_type === 'dialogue' && practiceCurrentIndex < practiceQuestions.length - 1) {
            practiceCurrentIndex++;
            await startPracticeAnswer();
        } else {
            practiceFullRecording = await endContinuousCapture();
            await gradePractice();
        }
    });
}

async function loadPracticeTask(type) {
    if (practiceBusy) return;
    const loadId = ++practiceLoadId;
    activePracticeTask = null;
    practiceReading = null;
    practiceQuestions = [];
    practiceCurrentIndex = 0;
    const title = document.getElementById('practice-title');
    const record = document.getElementById('btn-practice-record');
    const themes = document.getElementById('practice-themes');
    title.textContent = 'Загрузка задания…';
    record.disabled = true;
    record.textContent = 'Начать подготовку';
    record.classList.remove('hidden');
    document.getElementById('btn-practice-stop').classList.add('hidden');
    document.getElementById('practice-material').classList.add('hidden');
    document.getElementById('practice-question').classList.add('hidden');
    document.getElementById('practice-result').classList.add('hidden');
    document.getElementById('btn-practice-download').classList.add('hidden');
    document.getElementById('practice-notes').value = '';
    document.getElementById('practice-stage').textContent = '';
    document.getElementById('practice-timer').textContent = type === 'monologue' ? '02:00' : '05:00';
    themes.replaceChildren();
    themes.classList.add('hidden');
    try {
        if (type === 'monologue') {
            const bank = await readApiResponse(await fetch(`${API_BASE}/tasks`));
            if (loadId !== practiceLoadId) return;
            title.textContent = 'Выберите одну из трёх тем монолога';
            themes.classList.remove('hidden');
            renderThemeChoices(themes, selectMonologueOptions(bank.monologue), option => {
                activePracticeTask = {...option, task_id: option.id, task_type: 'monologue'};
                record.disabled = false;
            });
        } else {
            const task = await readApiResponse(await fetch(`${API_BASE}/task/${type}`));
            const pairType = type === 'dialogue' ? 'reading' : 'dialogue';
            const pair = await readApiResponse(await fetch(`${API_BASE}/task/${pairType}?task_id=${task.task_id}`));
            if (loadId !== practiceLoadId) return;
            practiceReading = type === 'reading' ? task : pair;
            practiceQuestions = (type === 'dialogue' ? task : pair).questions;
            if (practiceQuestions?.length !== 5) throw new Error('В варианте должны быть пять вопросов по тексту.');
            activePracticeTask = task;
            title.textContent = task.title || 'Чтение текста';
            record.disabled = false;
        }
    } catch (error) {
        if (loadId !== practiceLoadId) return;
        activePracticeTask = null;
        title.textContent = 'Ошибка загрузки';
        document.getElementById('practice-stage').textContent = error.message;
    }
}

async function startPracticePreparation() {
    if (!activePracticeTask || practiceBusy) return;
    const record = document.getElementById('btn-practice-record');
    record.disabled = true;
    setPracticeBusy(true);
    try {
        await beginContinuousCapture('practice');
        practiceCurrentIndex = 0;
        practiceRecordings = [];
        practiceResults = [];
        practiceFullRecording = null;
        document.getElementById('btn-practice-download').classList.add('hidden');
        practiceStopReasons = [];
        state.dialogueStartedAt = Date.now();
        record.classList.add('hidden');
        document.getElementById('practice-result').classList.add('hidden');
        document.getElementById('practice-themes').classList.add('hidden');
        document.getElementById('practice-question').classList.add('hidden');
        document.getElementById('practice-material').classList.remove('hidden');
        document.getElementById('practice-notes').value = '';
        const monologue = activePracticeTask.task_type === 'monologue';
        const content = document.getElementById('practice-content');
        if (monologue) showMonologueMaterial(content, activePracticeTask);
        else {
            content.textContent = practiceReading.content;
        }
        document.getElementById('practice-stage').textContent = monologue
            ? 'Подготовка к монологу — 2 минуты. После сигнала начнётся запись ответа.'
            : 'Подготовка к работе с текстом — 5 минут. Прочитайте текст и сделайте заметки.';
        startCountdown(monologue ? REGULATION.monologuePreparation : REGULATION.textPreparation,
            document.getElementById('practice-timer'), startPracticeAnswer,
            document.getElementById('btn-practice-answer'));
    } catch (error) {
        setPracticeBusy(false);
        record.disabled = false;
        showPracticeError('Не удалось начать запись. Разрешите доступ к микрофону и повторите.');
    }
}

async function startPracticeAnswer() {
    const capture = continuousCapture;
    const type = activePracticeTask.task_type;
    const question = getPracticeQuestion();
    if (type === 'dialogue' && practiceCurrentIndex === 0) state.dialogueStartedAt = Date.now();
    const stage = document.getElementById('practice-stage');
    document.getElementById('btn-practice-stop').classList.add('hidden');
    if (type === 'dialogue') {
        // Удаляем исходный текст и показываем только текущий вопрос, без выбора и списка будущих.
        document.getElementById('practice-content').textContent = '';
        document.getElementById('practice-question').textContent = question.text;
        document.getElementById('practice-question').classList.remove('hidden');
        stage.textContent = `Вопрос ${question.index} из 5`;
        await speakText(question.text);
    } else {
        stage.textContent = type === 'reading' ? 'Чтение вслух — до 2 минут' : 'Монолог — примерно 3 минуты';
        await speakText(type === 'reading' ? 'Начинайте чтение текста вслух.' : 'Начинайте монолог.');
    }
    if (!capture || continuousCapture !== capture) return;
    try {
        document.getElementById('practice-timer').textContent = '00:00';
        await startAudioRecording(document.getElementById('practice-timer'));
        const stop = document.getElementById('btn-practice-stop');
        stop.disabled = false;
        stop.textContent = type === 'dialogue' && practiceCurrentIndex < 4 ? 'Закончить ответ' : 'Завершить задание';
        stop.classList.remove('hidden');
    } catch (error) {
        await endContinuousCapture();
        setPracticeBusy(false);
        showPracticeError('Запись прервалась. Проверьте микрофон и начните задание заново.');
        const record = document.getElementById('btn-practice-record');
        record.disabled = false;
        record.classList.remove('hidden');
    }
}

async function readApiResponse(response) {
    let data;
    try { data = await response.json(); }
    catch { throw new Error('Сервер вернул непонятный ответ. Повторите отправку.'); }
    if (!response.ok) throw new Error(getApiErrorMessage(data));
    return data;
}

async function gradePractice() {
    setPracticeBusy(true);
    const result = document.getElementById('practice-result-content');
    document.getElementById('practice-result').classList.remove('hidden');
    document.getElementById('btn-practice-stop').classList.add('hidden');
    document.getElementById('btn-practice-retry').classList.add('hidden');
    document.getElementById('btn-practice-download').classList.toggle('hidden', !practiceFullRecording?.size);
    document.getElementById('practice-stage').textContent = 'Запись завершена. Проверяем ответ.';
    try {
        for (let index = practiceResults.length; index < practiceRecordings.length; index++) {
            result.textContent = `Проверяем ответ ${index + 1} из ${practiceRecordings.length}. При перегрузке сервиса запрос повторяется автоматически.`;
            const question = activePracticeTask.task_type === 'dialogue' ? practiceQuestions[index] : null;
            const {endpoint, formData} = createPracticeRequest(activePracticeTask, question, practiceRecordings[index]);
            practiceResults.push(await readApiResponse(await fetch(endpoint, {method: 'POST', body: formData})));
        }
        renderPracticeResults(practiceResults);
        document.getElementById('practice-stage').textContent = practiceStopReasons.includes('silence')
            ? 'Запись ответа завершилась после 20 секунд тишины.'
            : practiceStopReasons.includes('time_limit') ? 'Две минуты на чтение закончились.' : 'Задание завершено.';
    } catch (error) {
        showPracticeError(error.message);
        document.getElementById('practice-stage').textContent = 'Запись сохранена в этой вкладке. Можно повторить проверку или скачать запись.';
        document.getElementById('btn-practice-retry').classList.remove('hidden');
    } finally {
        setPracticeBusy(false);
        const record = document.getElementById('btn-practice-record');
        record.disabled = false;
        record.textContent = 'Начать задание заново';
        record.classList.remove('hidden');
    }
}

function renderPracticeResults(results) {
    const content = document.getElementById('practice-result-content');
    content.replaceChildren();
    const score = document.createElement('div');
    score.className = 'practice-score';
    const hasSpeech = results.some(result => result.status !== 'no_speech');
    const total = results.reduce((sum, result) => sum + (result.status === 'no_speech' ? 0 : Number(result.score || 0)), 0);
    const maximum = activePracticeTask.task_type === 'dialogue' ? 5 : 3;
    score.textContent = hasSpeech ? `Баллы: ${total} из ${maximum}` : 'Речь не обнаружена';
    content.appendChild(score);
    results.forEach((result, index) => {
        const section = document.createElement('section');
        section.className = 'mb-3';
        if (activePracticeTask.task_type === 'dialogue') {
            const title = document.createElement('h4');
            title.textContent = result.status === 'no_speech'
                ? `Вопрос ${practiceQuestions[index].index} · нет ответа`
                : `Вопрос ${practiceQuestions[index].index} · ${result.score} из 1`;
            section.appendChild(title);
        }
        for (const text of [result.feedback]) {
            if (!text) continue;
            const paragraph = document.createElement('p');
            paragraph.textContent = text;
            section.appendChild(paragraph);
        }
        appendCriteriaFeedback(section, result.criteria);
        content.appendChild(section);
    });
}


function getApiErrorMessage(data, fallback = 'Не удалось выполнить запрос. Попробуйте ещё раз.') {
    const detail = data?.detail ?? data;
    if (typeof detail === 'string' && detail.trim()) return detail;
    if (Array.isArray(detail)) {
        return detail.map(item => getApiErrorMessage(item, fallback)).join(' ') || fallback;
    }
    if (detail && typeof detail.msg === 'string') {
        const fields = {question_text: 'Текст вопроса', question_index: 'Номер вопроса', variant_id: 'Вариант', audio: 'Аудиозапись', task_id: 'Задание', theme_id: 'Тема'};
        const field = fields[detail.loc?.at(-1)];
        if (detail.type === 'missing' && field) return `Не заполнено поле «${field}».`;
        return field ? `${field}: ${detail.msg}` : detail.msg;
    }
    return typeof detail?.message === 'string' ? detail.message : fallback;
}

function showPracticeError(message) {
    document.getElementById('practice-result').classList.remove('hidden');
    const content = document.getElementById('practice-result-content');
    content.textContent = '';
    const error = document.createElement('div');
    error.className = 'text-danger';
    error.textContent = `Не удалось проверить ответ: ${message}`;
    content.appendChild(error);
}

function createPracticeRequest(task, question, blob) {
    if (!task) throw new Error('Задание не загружено. Выберите задание заново.');
    if (!blob?.size) throw new Error('Запись пустая. Запишите ответ ещё раз.');
    const formData = new FormData();
    formData.append('audio', blob, 'practice.webm');

    const type = task.task_type;
    let endpoint;
    if (type === 'reading') {
        endpoint = `${API_BASE}/evaluate/reading`;
        formData.append('task_id', task.task_id);
    } else if (type === 'dialogue') {
        if (!question?.text?.trim()) throw new Error('В задании отсутствует очередной вопрос.');
        endpoint = `${API_BASE}/evaluate/dialogue-step`;
        formData.append('variant_id', task.task_id);
        formData.append('question_index', question.index);
        formData.append('question_text', question.text);
    } else if (type === 'monologue') {
        endpoint = `${API_BASE}/evaluate/monologue`;
        formData.append('theme_id', task.task_id);
        formData.append('theme_title', task.title || 'Монолог');
        formData.append('theme_type', task.theme_type || 'photo');
    } else {
        throw new Error('Неизвестный тип задания. Выберите задание заново.');
    }
    return {endpoint, formData};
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
    const teacherId = state.user?.id;
    const grid = document.getElementById('teacher-classes-grid');
    const filterSelect = document.getElementById('filter-class');
    const previousClass = filterSelect.value;
    grid.textContent = 'Загружаем классы…';
    try {
        const res = await fetch(`${API_BASE}/teacher/classes`);
        const data = await res.json();
        if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось загрузить классы.');
        if (state.user?.id !== teacherId) return;

        grid.innerHTML = '';
        filterSelect.innerHTML = '<option value="">Все классы</option>';

        if (!data.classes?.length) {
            grid.textContent = 'Ученики появятся здесь после первого входа.';
        }

        (data.classes || []).forEach(c => {
            const card = document.createElement('div');
            card.className = 'class-card';
            card.innerHTML = `
                <h4>${escapeHtml(c.class_name)}</h4>
                <div>Учеников: <strong>${c.students_count}</strong></div>
                <div>Попыток: <strong>${c.total_exams}</strong></div>
                <div>Зачёт: <strong>${c.pass_rate_pct}%</strong></div>
            `;
            grid.appendChild(card);

            const opt = document.createElement('option');
            opt.value = c.class_name;
            opt.textContent = c.class_name;
            filterSelect.appendChild(opt);
        });
        if ([...filterSelect.options].some(option => option.value === previousClass)) filterSelect.value = previousClass;
    } catch (e) {
        if (state.user?.id !== teacherId) return;
        grid.textContent = 'Не удалось загрузить классы. Нажмите «Обновить», чтобы повторить.';
        filterSelect.replaceChildren(new Option('Все классы', ''));
    }
}

async function loadTeacherSessions() {
    const teacherId = state.user?.id;
    const classFilter = document.getElementById('filter-class').value;
    const statusFilter = document.getElementById('filter-status').value;
    const tbody = document.getElementById('teacher-sessions-table');
    tbody.innerHTML = '<tr><td colspan="7" class="text-center py-4">Загружаем работы…</td></tr>';

    let url = `${API_BASE}/teacher/sessions?`;
    if (classFilter) url += `class_name=${encodeURIComponent(classFilter)}&`;
    if (statusFilter) url += `status=${encodeURIComponent(statusFilter)}&`;

    try {
        const res = await fetch(url);
        const data = await res.json();
        if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось загрузить работы.');
        if (state.user?.id !== teacherId || document.getElementById('filter-class').value !== classFilter || document.getElementById('filter-status').value !== statusFilter) return;

        tbody.innerHTML = '';
        if (!data.sessions || data.sessions.length === 0) {
            tbody.innerHTML = '<tr><td colspan="7" class="text-center py-4">Работ по выбранным фильтрам пока нет</td></tr>';
            return;
        }

        data.sessions.forEach(s => {
            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td>${s.started_at}</td>
                <td><strong>${escapeHtml(s.student_name)}</strong></td>
                <td>${escapeHtml(s.class_name)}</td>
                <td>Вариант ${s.variant_id}</td>
                <td><strong>${s.total_score}/17</strong></td>
                <td><span class="session-status ${s.status === 'completed' ? (s.is_passed ? 'passed' : 'failed') : ''}">${s.status !== 'completed' ? 'Не завершён' : (s.is_passed ? 'Зачёт' : 'Незачёт')}</span></td>
                <td><button class="btn btn-secondary btn-sm" onclick="openTeacherReview('${s.session_id}')">Проверить</button></td>
            `;
            tbody.appendChild(tr);
        });
    } catch (e) {
        if (state.user?.id !== teacherId) return;
        tbody.innerHTML = `<tr><td colspan="7" class="text-center py-4 text-danger">Не удалось загрузить работы. Нажмите «Обновить», чтобы повторить.</td></tr>`;
    }
}

window.openTeacherReview = async function(sessionId) {
    const modal = document.getElementById('teacher-review-modal');
    const body = document.getElementById('review-modal-body');
    modal.classList.remove('hidden');
    body.textContent = 'Загрузка работы…';

    try {
        const res = await fetch(`${API_BASE}/teacher/session/${sessionId}`);
        const s = await res.json();
        if (!res.ok) throw new Error(s.detail);

        let attemptsHtml = '';
        (s.attempts || []).forEach(a => {
            const audioTag = a.audio_url ? `<audio controls src="${a.audio_url}" style="width: 100%; margin-top: 6px;"></audio>` : '<em>Нет аудиозаписи</em>';
            attemptsHtml += `
                <div class="feedback-card mb-3">
                    <strong>${{reading: 'Чтение', dialogue: 'Беседа', monologue: 'Монолог'}[a.task_type] || 'Ответ'}: ${a.score}/${a.max_score} баллов</strong>
                    ${audioTag}
                </div>
            `;
        });

        body.innerHTML = `
            <div class="mb-3">
                <h4>${escapeHtml(s.student_name)} (${escapeHtml(s.class_name)}) • Вариант ${s.variant_id}</h4>
                <div>Дата: ${s.started_at} • Текущий балл: <strong>${s.total_score}/17</strong> (${s.status !== 'completed' ? 'Не завершён' : (s.is_passed ? 'Зачёт' : 'Незачёт')})</div>
            </div>

            <div class="mb-3">
                <h5>Аудиозаписи и ответы:</h5>
                ${attemptsHtml}
            </div>

            <div class="setup-controls mt-4">
                <h5>Оценка учителя</h5>
                <div class="form-group">
                    <label>Итоговый балл (0–17):</label>
                    <input type="number" id="override-score-input" class="form-input" min="0" max="17" value="${s.total_score}">
                </div>
                <div class="form-group">
                    <label for="override-comment-input">Комментарий учителя</label>
                    <textarea id="override-comment-input" class="form-input" rows="2">${escapeHtml(s.teacher_comment || '')}</textarea>
                </div>
                <button class="btn btn-primary" onclick="submitScoreOverride('${sessionId}')">Сохранить оценку</button>
            </div>
        `;
    } catch (e) {
        body.innerHTML = `<div class="text-danger">Ошибка: ${escapeHtml(e.message)}</div>`;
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

// ================= АУДИО И ТАЙМЕРЫ =================
let continuousCapture = null;
let answerAnalysis = null;

function formatSeconds(seconds) {
    return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
}

function speakText(text) {
    return new Promise(resolve => {
        if (!('speechSynthesis' in window)) { resolve(); return; }
        window.speechSynthesis.cancel();
        const voices = window.speechSynthesis.getVoices();
        const voice = voices.find(item => item.lang.startsWith('ru'));
        if (!voice) { resolve(); return; }
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.lang = 'ru-RU';
        utterance.voice = voice;
        utterance.rate = 0.95;
        const timeout = setTimeout(() => { window.speechSynthesis.cancel(); resolve(); }, 60000);
        utterance.onend = utterance.onerror = () => { clearTimeout(timeout); resolve(); };
        window.speechSynthesis.speak(utterance);
    });
}

function audioRecorder(stream) {
    const type = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4'].find(candidate => MediaRecorder.isTypeSupported(candidate));
    return type ? new MediaRecorder(stream, {mimeType: type}) : new MediaRecorder(stream);
}

async function createAudioAnalysis(stream) {
    const context = new (window.AudioContext || window.webkitAudioContext)();
    try {
        await context.resume();
        const source = context.createMediaStreamSource(stream);
        const analyser = context.createAnalyser();
        analyser.fftSize = 1024;
        source.connect(analyser);
        return {context, analyser};
    } catch (error) {
        await context.close();
        throw error;
    }
}

async function beginContinuousCapture(owner) {
    if (continuousCapture) throw new Error('Другая запись ещё не завершена.');
    const stream = await navigator.mediaDevices.getUserMedia({audio: true});
    let analysis;
    try {
        analysis = await createAudioAnalysis(stream);
        const recorder = audioRecorder(stream);
        const capture = {stream, recorder, chunks: [], owner, ...analysis};
        recorder.ondataavailable = event => { if (event.data.size) capture.chunks.push(event.data); };
        recorder.addEventListener('error', () => interruptCapture(capture));
        recorder.addEventListener('stop', () => interruptCapture(capture));
        stream.getAudioTracks().forEach(track => track.addEventListener('ended', () => interruptCapture(capture)));
        recorder.start(1000);
        continuousCapture = capture;
        // Некоторые драйверы прекращают поток без события ended на MediaStreamTrack.
        capture.watchdog = setInterval(() => {
            if (!stream.getAudioTracks().some(track => track.readyState === 'live')) interruptCapture(capture);
        }, 500);
    } catch (error) {
        stream.getTracks().forEach(track => track.stop());
        if (analysis) await analysis.context.close();
        throw error;
    }
}

async function interruptCapture(capture) {
    if (continuousCapture !== capture || capture.interrupted) return;
    capture.interrupted = true;
    cancelCountdown();
    clearInterval(state.recordingTimerInterval);
    window.speechSynthesis?.cancel();
    const message = 'Запись прервалась: микрофон отключён или недоступен. Непрерывную запись восстановить нельзя. Можно скачать имеющуюся часть и начать задание заново.';
    try {
        if (state.mediaRecorder) await stopAudioRecording();
        const partial = await endContinuousCapture();
        if (capture.owner === 'exam') {
            examFullRecording = partial;
            switchExamStep('analyzing');
            document.getElementById('exam-analysis-title').textContent = 'Собеседование прервано';
            document.getElementById('exam-analysis-status').textContent = message;
            document.getElementById('exam-analysis-spinner').classList.add('hidden');
            document.getElementById('btn-retry-exam').classList.add('hidden');
            document.getElementById('btn-restart-interrupted').classList.remove('hidden');
        } else {
            practiceFullRecording = partial;
            showPracticeError(message);
            document.getElementById('btn-practice-stop').classList.add('hidden');
            document.getElementById('btn-practice-retry').classList.add('hidden');
            document.getElementById('btn-practice-download').classList.remove('hidden');
            const record = document.getElementById('btn-practice-record');
            record.classList.remove('hidden');
            record.disabled = false;
            record.textContent = 'Начать задание заново';
        }
    } finally {
        setPracticeBusy(false);
        lockNavigation(false);
    }
}

async function endContinuousCapture() {
    const capture = continuousCapture;
    if (!capture) return null;
    continuousCapture = null;
    clearInterval(capture.watchdog);
    const blob = await new Promise(resolve => {
        const finish = () => resolve(new Blob(capture.chunks, {type: capture.recorder.mimeType}));
        if (capture.recorder.state === 'inactive') finish();
        else { capture.recorder.onstop = finish; capture.recorder.stop(); }
    });
    capture.stream.getTracks().forEach(track => track.stop());
    await capture.context.close();
    return blob;
}

async function startAudioRecording(timerDisplayEl) {
    if (state.mediaRecorder?.state === 'recording') throw new Error('Запись уже идёт.');
    state.audioChunks = [];
    state.recordingSeconds = 0;
    state.recordingStopReason = 'manual';
    const stream = continuousCapture?.stream || await navigator.mediaDevices.getUserMedia({audio: true});
    if (!stream.getAudioTracks().some(track => track.readyState === 'live')) throw new Error('Микрофон отключён.');
    answerAnalysis = continuousCapture || await createAudioAnalysis(stream);
    const recorder = audioRecorder(stream);
    state.mediaRecorder = recorder;
    recorder.ondataavailable = event => { if (event.data.size) state.audioChunks.push(event.data); };
    recorder.start(250);
    timerDisplayEl?.closest('.timer-badge')?.classList.add('active-record');
    const id = timerDisplayEl?.id;
    const practice = id === 'practice-timer';
    const type = practice ? activePracticeTask.task_type : (id === 'reading-record-timer' ? 'reading' : id === 'dialogue-record-timer' ? 'dialogue' : 'monologue');
    if (timerDisplayEl) timerDisplayEl.textContent = type === 'reading' ? formatSeconds(REGULATION.readingAnswer) : '00:00';
    const hint = document.getElementById(practice ? 'practice-stage' : type === 'reading' ? 'reading-recorder-hint' : type === 'dialogue' ? 'dialogue-recorder-hint' : 'mono-recorder-hint');
    if (type === 'reading') hint.textContent = 'Идёт запись чтения. После 20 секунд тишины ответ завершится автоматически.';
    const stop = document.getElementById(practice ? 'btn-practice-stop' : `btn-${type === 'monologue' ? 'mono' : type}-stop`);
    const started = Date.now();
    let lastSpeech = started;
    let reminded = false;
    const samples = new Uint8Array(answerAnalysis.analyser.fftSize);
    clearInterval(state.recordingTimerInterval);
    state.recordingTimerInterval = setInterval(() => {
        const now = Date.now();
        state.recordingSeconds = Math.floor((now - started) / 1000);
        if (timerDisplayEl) timerDisplayEl.textContent = formatSeconds(type === 'reading'
            ? Math.max(0, REGULATION.readingAnswer - state.recordingSeconds) : state.recordingSeconds);
        answerAnalysis.analyser.getByteTimeDomainData(samples);
        const rms = Math.sqrt(samples.reduce((sum, sample) => sum + ((sample - 128) / 128) ** 2, 0) / samples.length);
        if (rms > 0.015) lastSpeech = now;
        const silent = now - lastSpeech >= REGULATION.silence * 1000;
        const readingLimit = type === 'reading' && state.recordingSeconds >= REGULATION.readingAnswer;
        if (silent || readingLimit) {
            clearInterval(state.recordingTimerInterval);
            state.recordingStopReason = silent ? 'silence' : 'time_limit';
            hint.textContent = silent ? 'Ответ завершён после 20 секунд тишины.' : 'Две минуты на чтение закончились.';
            if (!stop.disabled) stop.click();
            return;
        }
        const answerSeconds = type === 'dialogue' ? (now - state.dialogueStartedAt) / 1000 : state.recordingSeconds;
        const recommended = type === 'dialogue' ? REGULATION.dialogueAnswer : REGULATION.monologueAnswer;
        if (type !== 'reading' && answerSeconds >= recommended && !reminded) {
            reminded = true;
            const hint = document.getElementById(practice ? 'practice-stage' : type === 'dialogue' ? 'dialogue-recorder-hint' : 'mono-recorder-hint');
            hint.textContent += ' Рекомендуемое время ответа истекло. Завершайте мысль.';
        }
    }, 200);
}

function stopAudioRecording() {
    clearInterval(state.recordingTimerInterval);
    document.querySelectorAll('.timer-badge.active-record').forEach(element => element.classList.remove('active-record'));
    const recorder = state.mediaRecorder;
    return new Promise(resolve => {
        if (!recorder) { resolve(new Blob()); return; }
        const finish = () => {
            const blob = new Blob(state.audioChunks, {type: recorder.mimeType});
            if (!continuousCapture || recorder.stream !== continuousCapture.stream) {
                recorder.stream.getTracks().forEach(track => track.stop());
                answerAnalysis?.context.close();
            }
            state.mediaRecorder = null;
            resolve(blob);
        };
        if (recorder.state === 'inactive') finish();
        else { recorder.onstop = finish; recorder.stop(); }
    });
}

let cancelCountdown = () => {};

function startCountdown(totalSeconds, display, onComplete, answerButton) {
    cancelCountdown();
    const deadline = Date.now() + totalSeconds * 1000;
    let warned = false;
    let finished = false;
    cancelCountdown = () => {
        finished = true;
        clearInterval(state.countdownInterval);
        display?.closest('.timer-badge')?.classList.remove('ending');
        if (answerButton) {
            answerButton.disabled = true;
            answerButton.classList.add('hidden');
            answerButton.onclick = null;
        }
    };
    const finish = () => {
        if (finished) return;
        cancelCountdown();
        onComplete?.();
    };
    if (answerButton) {
        answerButton.disabled = false;
        answerButton.classList.remove('hidden');
        answerButton.onclick = finish;
    }
    const update = () => {
        if (finished) return;
        const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
        if (display) display.textContent = formatSeconds(remaining);
        if (remaining <= 5 && !warned) {
            warned = true;
            // Короткий визуальный сигнал не прерывает подготовку и не запускает запись ответа.
            display?.closest('.timer-badge')?.classList.add('ending');
        }
        if (remaining === 0) {
            finish();
        }
    };
    update();
    state.countdownInterval = setInterval(update, 200);
}

function downloadAudio(blob, name) {
    if (!blob?.size) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${name}.${blob.type.includes('ogg') ? 'ogg' : blob.type.includes('mp4') ? 'm4a' : 'webm'}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

window.addEventListener('beforeunload', event => {
    if (continuousCapture || (examFullRecording && examEvaluationJobs.some(job => !job.done)) || practiceRecordings.length > practiceResults.length) {
        event.preventDefault();
        event.returnValue = '';
    }
});

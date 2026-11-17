(() => {
    const storageKey = 'exam_theme';
    const systemTheme = window.matchMedia('(prefers-color-scheme: dark)');
    let preference = null;

    try {
        const saved = localStorage.getItem(storageKey);
        if (saved === 'light' || saved === 'dark') preference = saved;
    } catch {
        // Если хранилище недоступно, выбор действует до закрытия страницы.
    }

    function applyTheme() {
        const dark = preference ? preference === 'dark' : systemTheme.matches;
        document.documentElement.dataset.theme = dark ? 'dark' : 'light';

        const button = document.getElementById('theme-toggle');
        if (button) {
            const label = dark ? 'Включить светлую тему' : 'Включить тёмную тему';
            button.setAttribute('aria-label', label);
            button.setAttribute('aria-pressed', String(dark));
            button.title = label;
        }
    }

    // До загрузки CSS, чтобы светлая тема не мелькала при открытии страницы.
    applyTheme();
    systemTheme.addEventListener('change', applyTheme);

    window.addEventListener('storage', event => {
        if (event.key === storageKey || event.key === null) {
            preference = event.newValue === 'light' || event.newValue === 'dark' ? event.newValue : null;
            applyTheme();
        }
    });

    document.addEventListener('DOMContentLoaded', () => {
        applyTheme();
        document.getElementById('theme-toggle').addEventListener('click', () => {
            preference = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
            try {
                localStorage.setItem(storageKey, preference);
            } catch {
                // Переключение работает и без localStorage.
            }
            applyTheme();
        });
    });
})();

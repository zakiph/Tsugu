(() => {
    'use strict';

    document.addEventListener('DOMContentLoaded', () => {
        const darkMedia = window.matchMedia('(prefers-color-scheme: dark)');
        const darkToggle = document.querySelector('#dark-mode-toggle input');
        const toggleLabel = document.getElementById('dark-mode-toggle');
        const defaultTheme = (document.body.dataset.defaultTheme || 'system').toLowerCase();

        if (!darkToggle || !toggleLabel) return;

        const syncCheckbox = () => {
            darkToggle.checked = document.body.classList.contains('dark-mode');
        };

        const applyTheme = (dark, softDark = false) => {
            document.body.classList.toggle('dark-mode', dark);
            document.body.classList.toggle('soft-dark', dark && softDark);
            syncCheckbox();
        };

        syncCheckbox();

        darkMedia.addEventListener('change', (event) => {
            if (localStorage.getItem('darkMode') !== null || defaultTheme !== 'system') return;
            applyTheme(event.matches, localStorage.getItem('softDarkMode') === 'true');
        });

        darkToggle.addEventListener('change', () => {
            const isDark = darkToggle.checked;
            document.body.classList.toggle('dark-mode', isDark);
            document.body.classList.toggle(
                'soft-dark',
                isDark && (defaultTheme === 'soft-dark' || localStorage.getItem('softDarkMode') === 'true'),
            );
            localStorage.setItem('darkMode', String(isDark));
        });

        let holdTimer = null;
        let longPressTriggered = false;

        const toggleSoftDark = () => {
            longPressTriggered = true;
            const enableSoft = !document.body.classList.contains('soft-dark');
            document.body.classList.toggle('soft-dark', enableSoft);
            if (enableSoft) {
                localStorage.setItem('softDarkMode', 'true');
            } else {
                localStorage.removeItem('softDarkMode');
            }
        };

        const cancelHold = () => {
            if (holdTimer !== null) {
                clearTimeout(holdTimer);
                holdTimer = null;
            }
        };

        toggleLabel.addEventListener('pointerdown', (event) => {
            if (event.button !== 0 && event.pointerType === 'mouse') return;
            longPressTriggered = false;
            holdTimer = setTimeout(toggleSoftDark, 1000);
        });

        toggleLabel.addEventListener('pointerup', cancelHold);
        toggleLabel.addEventListener('pointerleave', cancelHold);
        toggleLabel.addEventListener('pointercancel', cancelHold);

        toggleLabel.addEventListener('click', (event) => {
            if (longPressTriggered) {
                event.preventDefault();
                longPressTriggered = false;
            }
        });
    });
})();

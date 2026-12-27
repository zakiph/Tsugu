(() => {
    'use strict';

    const getCsrfToken = () =>
        document.querySelector('meta[name="csrf-token"]')?.content || '';

    const getStoredFiles = () => {
        try {
            const parsed = JSON.parse(localStorage.getItem('files'));
            return Array.isArray(parsed) ? parsed : [];
        } catch {
            return [];
        }
    };

    const showError = (message) => {
        const el = document.getElementById('error-message');
        if (!el) return;
        el.textContent = message;
        el.style.animation = 'shake 0.3s';
        el.addEventListener('animationend', () => {
            el.style.animation = '';
        }, { once: true });
    };

    const submitAuth = async (event, register = false) => {
        event.preventDefault();

        const username = document.getElementById('username')?.value || '';
        const password = document.getElementById('password')?.value || '';
        const inviteCode = document.getElementById('invite-code')?.value.trim() || '';
        const buttons = document.querySelectorAll('.login-form-button');

        buttons.forEach((btn) => { btn.disabled = true; });
        try {
            const payload = { username, password, files: getStoredFiles() };
            if (register && inviteCode) {
                payload.invite_code = inviteCode;
            }
            const response = await fetch(register ? '/api/register' : '/api/login', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': getCsrfToken(),
                },
                body: JSON.stringify(payload),
            });

            if (response.ok) {
                localStorage.removeItem('files');
                window.location.href = '/';
                return;
            }

            let message = 'Authentication failed.';
            try {
                const data = await response.json();
                if (data?.message) message = data.message;
            } catch {
                // Keep fallback message when response is not JSON.
            }
            showError(message);
        } catch {
            showError('Network error. Please try again.');
        } finally {
            buttons.forEach((btn) => { btn.disabled = false; });
        }
    };

    document.addEventListener('DOMContentLoaded', () => {
        const loginForm = document.getElementById('login-form');
        const registerBtn = document.getElementById('register-button');
        const loginDialog = document.getElementById('login-dialog');
        const toLoginLink = document.getElementById('to-login');
        const closeBtn = loginDialog?.querySelector('.dialog-close');

        loginForm?.addEventListener('submit', (e) => submitAuth(e, false));
        registerBtn?.addEventListener('click', (e) => submitAuth(e, true));

        if (!loginDialog || !toLoginLink) return;

        toLoginLink.addEventListener('click', (e) => {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
            e.preventDefault();
            const err = document.getElementById('error-message');
            if (err) err.textContent = '';
            loginDialog.showModal();
            document.getElementById('username')?.focus();
        });

        closeBtn?.addEventListener('click', () => loginDialog.close());

        loginDialog.addEventListener('click', (e) => {
            if (e.target === loginDialog) {
                loginDialog.close();
            }
        });

        const params = new URLSearchParams(window.location.search);
        if (params.has('invite')) {
            const inviteEl = document.getElementById('invite-code');
            if (inviteEl && !inviteEl.value) {
                inviteEl.value = params.get('invite') || '';
            }
            loginDialog.showModal();
            document.getElementById('username')?.focus();
        }
    });
})();

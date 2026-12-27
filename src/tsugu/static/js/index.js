(() => {
    'use strict';

    const STORAGE_KEYS = {
        FILES: 'files',
        EXPIRATION: 'expiration',
    };

    const PREVIEW_IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'ico']);
    const PREVIEW_VIDEO_EXTS = new Set(['mp4', 'webm', 'ogg']);
    const PREVIEW_AUDIO_EXTS = new Set(['mp3', 'wav', 'flac', 'm4a']);
    const PREVIEW_TEXT_EXTS = new Set(['txt', 'md', 'json', 'csv', 'log']);

    const getCsrfToken = () =>
        document.querySelector('meta[name="csrf-token"]')?.content || '';

    const getUrlPrefix = () =>
        document.getElementById('container')?.dataset.urlPrefix || '/f';

    const getChunkSize = () =>
        Number(document.getElementById('container')?.dataset.chunkSize || 0);

    const getExtension = (filename) => {
        const idx = filename.lastIndexOf('.');
        return idx > 0 ? filename.slice(idx + 1).toLowerCase() : '';
    };

    const isPreviewable = (originalName, burnAfterRead) => {
        if (burnAfterRead) return false;
        const ext = getExtension(originalName);
        return (
            PREVIEW_IMAGE_EXTS.has(ext) ||
            PREVIEW_VIDEO_EXTS.has(ext) ||
            PREVIEW_AUDIO_EXTS.has(ext) ||
            PREVIEW_TEXT_EXTS.has(ext)
        );
    };

    const getStoredFiles = () => {
        try {
            const parsed = JSON.parse(localStorage.getItem(STORAGE_KEYS.FILES));
            return Array.isArray(parsed) ? parsed : [];
        } catch {
            return [];
        }
    };

    const storeFile = (file) => {
        const files = getStoredFiles();
        files.push(file);
        localStorage.setItem(STORAGE_KEYS.FILES, JSON.stringify(files));
    };

    const updateStoredFile = (filename, patch) => {
        const files = getStoredFiles();
        const item = files.find((f) => f.name === filename);
        if (!item) return;
        Object.assign(item, patch);
        localStorage.setItem(STORAGE_KEYS.FILES, JSON.stringify(files));
    };

    const removeStoredFile = (filename) => {
        const files = getStoredFiles();
        const next = files.filter((file) => file.name !== filename);
        if (next.length !== files.length) {
            localStorage.setItem(STORAGE_KEYS.FILES, JSON.stringify(next));
        }
    };

    const formatBytes = (bytes) => {
        if (!bytes || bytes <= 0) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB', 'EB', 'ZB', 'YB'];
        let i = 0;
        let value = Number(bytes);
        while (value >= 1024 && i < units.length - 1) {
            value /= 1024;
            i++;
        }
        const decimals = (i === 0 || value >= 10 || Number.isInteger(value)) ? 0 : 1;
        return `${value.toFixed(decimals)} ${units[i]}`;
    };

    const formatUtcTimestamp = (unixSeconds) => {
        const date = new Date(unixSeconds * 1000);
        const pad = (n) => String(n).padStart(2, '0');
        const datestr = `${pad(date.getUTCDate())}/${pad(date.getUTCMonth() + 1)}/${date.getUTCFullYear()}`;
        const timestr = `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())}`;
        return { datestr, timestr };
    };

    const showToast = (message, isError = false) => {
        const container = document.getElementById('toast-container');
        if (!container) return;
        const toast = document.createElement('div');
        toast.className = isError ? 'toast error' : 'toast';
        toast.textContent = message;
        container.appendChild(toast);
        setTimeout(() => toast.remove(), 2600);
    };

    const updateSummary = () => {
        const summaryEl = document.getElementById('file-summary');
        if (!summaryEl) return;
        const rows = [...document.querySelectorAll('#file-list tbody tr')].filter(
            (r) => r.style.display !== 'none' && r.dataset.filename,
        );
        const totalBytes = rows.reduce((sum, r) => sum + Number(r.cells[1]?.dataset.size || 0), 0);
        summaryEl.textContent = rows.length
            ? `${rows.length} file${rows.length === 1 ? '' : 's'} · ${formatBytes(totalBytes)}`
            : '';
    };

    const renderPermanentDate = (cell, unixSeconds) => {
        const { datestr, timestr } = formatUtcTimestamp(unixSeconds);
        const span = document.createElement('span');
        span.className = 'permanent-date';
        span.dataset.date = datestr;
        span.dataset.time = timestr;

        const small = document.createElement('small');
        small.textContent = 'Uploaded:';
        const text = document.createElement('span');
        text.className = 'date-text';
        text.textContent = window.matchMedia('(max-width: 768px)').matches
            ? datestr
            : `${datestr} ${timestr}`;

        span.append(small, document.createTextNode(' '), text);
        cell.replaceChildren(span);
    };

    const cloneActionsFragment = (disabled = false) => {
        const tpl = document.getElementById('row-actions-template');
        const frag = tpl.content.cloneNode(true);
        if (disabled) {
            frag.querySelectorAll('button').forEach((btn) => { btn.disabled = true; });
        }
        return frag;
    };

    const cloneTimerElement = (expires) => {
        const tpl = document.getElementById('timer-template');
        const timer = tpl.content.querySelector('.timer').cloneNode(true);
        timer.dataset.time = String(expires);
        return timer;
    };

    const setCellError = (cell, message) => {
        const span = document.createElement('span');
        span.textContent = message;
        cell.replaceChildren(span);
        cell.classList.add('error');
    };

    const createFileRow = (tbody, displayName, size, { pending = false } = {}) => {
        const row = tbody.insertRow(-1);
        const nameCell = row.insertCell(0);
        const sizeCell = row.insertCell(1);
        const statusCell = row.insertCell(2);
        const actionsCell = row.insertCell(3);

        const link = document.createElement('a');
        link.textContent = displayName;
        const mobileSize = document.createElement('span');
        mobileSize.className = 'mobile-size';
        mobileSize.textContent = formatBytes(size);
        nameCell.append(link, mobileSize);

        sizeCell.dataset.size = String(size);
        sizeCell.textContent = formatBytes(size);

        actionsCell.className = 'row-actions';
        actionsCell.appendChild(cloneActionsFragment(pending));

        if (pending) {
            const wrap = document.createElement('div');
            wrap.className = 'progress-wrap';

            const progress = document.createElement('progress');
            progress.value = 0;
            progress.max = 100;

            const pct = document.createElement('span');
            pct.className = 'progress-pct';
            pct.textContent = '0%';

            const cancelBtn = document.createElement('button');
            cancelBtn.type = 'button';
            cancelBtn.className = 'cancel-upload-btn';
            cancelBtn.title = 'Cancel upload';
            cancelBtn.setAttribute('aria-label', 'Cancel upload');
            cancelBtn.textContent = '×';

            wrap.append(progress, pct, cancelBtn);
            statusCell.appendChild(wrap);
        }

        return row;
    };

    const syncRowBadgesAndPreview = (row, originalName, burnAfterRead, downloads) => {
        const nameCell = row.cells[0];
        nameCell.querySelectorAll('.burn-badge, .dl-count').forEach((el) => el.remove());

        const anchor = nameCell.querySelector('a');
        if (burnAfterRead) {
            const badge = document.createElement('span');
            badge.className = 'burn-badge';
            badge.title = 'Burns after first download';
            badge.textContent = '🔥';
            anchor.after(badge);
        }

        const dl = document.createElement('span');
        dl.className = 'dl-count';
        dl.title = 'Downloads';
        dl.textContent = `${downloads ?? 0}↓`;
        const ref = nameCell.querySelector('.burn-badge') || anchor;
        ref.after(dl);

        const previewBtn = row.querySelector('.preview-btn');
        if (previewBtn) {
            previewBtn.hidden = !isPreviewable(originalName, burnAfterRead);
        }
    };

    const finalizeFileRow = (row, file) => {
        const prefix = getUrlPrefix();
        const burn = Boolean(file.burn_after_read);
        const downloads = Number(file.downloads || 0);

        row.dataset.filename = file.name;
        row.dataset.burn = burn ? 'true' : 'false';
        row.dataset.downloads = String(downloads);
        row.dataset.expires = file.expires ? String(file.expires) : '';

        const link = row.cells[0].querySelector('a');
        link.textContent = file.original_name;
        link.href = `${prefix}/${file.name}`;

        const mobileSize = row.cells[0].querySelector('.mobile-size');
        if (mobileSize) mobileSize.textContent = formatBytes(file.size);

        syncRowBadgesAndPreview(row, file.original_name, burn, downloads);

        row.cells[1].dataset.size = String(file.size);
        row.cells[1].textContent = formatBytes(file.size);
        row.cells[3].querySelectorAll('button').forEach((btn) => { btn.disabled = false; });

        if (file.expires) {
            row.cells[2].dataset.sort = String(file.expires);
            row.cells[2].replaceChildren(cloneTimerElement(file.expires));
        } else if (file.created) {
            row.cells[2].dataset.sort = String(file.created);
            renderPermanentDate(row.cells[2], file.created);
        }
    };

    const updateTimers = () => {
        const now = Math.floor(Date.now() / 1000);
        let expiredAny = false;

        document.querySelectorAll('.timer:not(.expired)').forEach((timer) => {
            if (!timer.dataset.time) {
                timer.parentElement.replaceChildren();
                return;
            }
            const remaining = parseInt(timer.dataset.time, 10) - now;
            if (remaining <= 0) {
                timer.textContent = 'Expired';
                timer.classList.add('expired');
                const filename = timer.closest('tr')?.dataset.filename;
                if (filename) removeStoredFile(filename);
                expiredAny = true;
                return;
            }
            const seconds = Math.floor(remaining % 60);
            const minutes = Math.floor((remaining / 60) % 60);
            const hours = Math.floor((remaining / 3600) % 24);
            const days = Math.floor(remaining / 86400);
            timer.querySelector('.Days').textContent = String(days).padStart(2, '0');
            timer.querySelector('.Hours').textContent = String(hours).padStart(2, '0');
            timer.querySelector('.Minutes').textContent = String(minutes).padStart(2, '0');
            timer.querySelector('.Seconds').textContent = String(seconds).padStart(2, '0');
        });

        if (expiredAny) updateSummary();
    };

    const sortTable = (colIndex, descending = false, dataformat = 'string') => {
        const tbody = document.querySelector('#file-list tbody');
        const rows = [...tbody.querySelectorAll('tr')];
        const dir = descending ? -1 : 1;

        rows.sort((a, b) => {
            if (dataformat === 'bytes') {
                return dir * (Number(a.children[colIndex]?.dataset.size || 0) - Number(b.children[colIndex]?.dataset.size || 0));
            }
            if (dataformat === 'number') {
                return dir * (Number(a.children[colIndex]?.dataset.sort || 0) - Number(b.children[colIndex]?.dataset.sort || 0));
            }
            const textA = a.children[colIndex]?.querySelector('a')?.textContent || a.children[colIndex]?.textContent || '';
            const textB = b.children[colIndex]?.querySelector('a')?.textContent || b.children[colIndex]?.textContent || '';
            return dir * textA.localeCompare(textB, undefined, { numeric: true, sensitivity: 'base' });
        });

        rows.forEach((row) => tbody.appendChild(row));
    };

    const setRowProgress = (row, pct) => {
        const prog = row.cells[2].querySelector('progress');
        const pctEl = row.cells[2].querySelector('.progress-pct');
        if (prog) prog.value = pct;
        if (pctEl) pctEl.textContent = `${pct}%`;
    };

    const uploadSingleFile = (file, row, expiration, burnAfterRead, isLoggedIn) => {
        const formData = new FormData();
        formData.append('file', file);
        if (expiration && expiration !== '0') {
            formData.append('expiration', expiration);
        }
        if (burnAfterRead) {
            formData.append('burn_after_read', 'true');
        }

        const xhr = new XMLHttpRequest();
        row.cancelUpload = () => xhr.abort();

        xhr.upload.onprogress = (event) => {
            if (!event.lengthComputable) return;
            setRowProgress(row, Math.round((event.loaded / event.total) * 100));
        };

        xhr.upload.onerror = () => setCellError(row.cells[2], 'Failed to upload');
        xhr.upload.onabort = () => setCellError(row.cells[2], 'Upload cancelled');
        xhr.ontimeout = () => setCellError(row.cells[2], 'Upload timed out');

        xhr.open('POST', '/api/upload', true);
        xhr.setRequestHeader('X-CSRF-Token', getCsrfToken());
        xhr.send(formData);

        xhr.onload = () => {
            if (xhr.status === 200) {
                let data;
                try {
                    data = JSON.parse(xhr.responseText);
                } catch {
                    setCellError(row.cells[2], 'Invalid server response');
                    return;
                }

                const record = {
                    created: data.created,
                    expires: data.expiration,
                    name: data.filename,
                    original_name: data.original_name,
                    password: data.password,
                    size: data.size,
                    downloads: data.downloads || 0,
                    burn_after_read: Boolean(data.burn_after_read),
                };
                if (!isLoggedIn) storeFile(record);

                setTimeout(() => {
                    finalizeFileRow(row, record);
                    updateTimers();
                    updateSummary();
                }, 180);
                return;
            }

            if (xhr.status === 413) {
                setCellError(row.cells[2], 'File size too large');
                showToast('File size too large', true);
                return;
            }

            let message = `Upload failed (${xhr.status})`;
            try {
                const errData = JSON.parse(xhr.responseText);
                if (errData?.message) message = errData.message;
            } catch {
                // Keep fallback message.
            }
            setCellError(row.cells[2], message);
            showToast(message, true);
        };
    };

    const uploadChunkedFile = async (file, row, expiration, burnAfterRead, isLoggedIn, chunkSize) => {
        const controller = new AbortController();
        let uploadId = null;
        row.cancelUpload = () => {
            controller.abort();
            if (uploadId) {
                fetch(`/api/upload/abort/${uploadId}`, {
                    method: 'POST',
                    headers: { 'X-CSRF-Token': getCsrfToken() },
                }).catch(() => {});
            }
        };

        try {
            const initResp = await fetch('/api/upload/init', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': getCsrfToken(),
                },
                body: JSON.stringify({
                    filename: file.name,
                    total_size: file.size,
                    expiration: expiration && expiration !== '0' ? expiration : null,
                    burn_after_read: burnAfterRead,
                }),
                signal: controller.signal,
            });
            const initData = await initResp.json();
            if (!initResp.ok) {
                throw new Error(initData?.message || 'Failed to initialize upload');
            }
            uploadId = initData.upload_id;
            const effectiveChunk = Number(initData.chunk_size || chunkSize);

            for (let offset = 0; offset < file.size; offset += effectiveChunk) {
                const slice = file.slice(offset, offset + effectiveChunk);
                const chunkResp = await fetch(`/api/upload/chunk/${uploadId}`, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/octet-stream',
                        'X-CSRF-Token': getCsrfToken(),
                    },
                    body: slice,
                    signal: controller.signal,
                });
                if (!chunkResp.ok) {
                    const err = await chunkResp.json().catch(() => ({}));
                    throw new Error(err?.message || 'Chunk upload failed');
                }
                const pct = Math.min(99, Math.round(((offset + slice.size) / file.size) * 100));
                setRowProgress(row, pct);
            }

            const compResp = await fetch(`/api/upload/complete/${uploadId}`, {
                method: 'POST',
                headers: { 'X-CSRF-Token': getCsrfToken() },
                signal: controller.signal,
            });
            const data = await compResp.json();
            if (!compResp.ok) {
                throw new Error(data?.message || 'Failed to finalize upload');
            }

            setRowProgress(row, 100);
            const record = {
                created: data.created,
                expires: data.expiration,
                name: data.filename,
                original_name: data.original_name,
                password: data.password,
                size: data.size,
                downloads: data.downloads || 0,
                burn_after_read: Boolean(data.burn_after_read),
            };
            if (!isLoggedIn) storeFile(record);

            setTimeout(() => {
                finalizeFileRow(row, record);
                updateTimers();
                updateSummary();
            }, 180);
        } catch (err) {
            if (err?.name === 'AbortError') {
                setCellError(row.cells[2], 'Upload cancelled');
                return;
            }
            const msg = err?.message || 'Upload failed';
            setCellError(row.cells[2], msg);
            showToast(msg, true);
        }
    };

    const uploadFiles = (files, rows) => {
        const expiration = document.getElementById('expiration')?.value || '';
        const burnAfterRead = document.getElementById('burn-toggle')?.getAttribute('aria-pressed') === 'true';
        const isLoggedIn = document.getElementById('container')?.dataset.loggedIn === 'true';
        const chunkSize = getChunkSize();

        files.forEach((file, idx) => {
            const row = rows[idx];
            if (chunkSize > 0 && file.size > chunkSize) {
                uploadChunkedFile(file, row, expiration, burnAfterRead, isLoggedIn, chunkSize);
            } else {
                uploadSingleFile(file, row, expiration, burnAfterRead, isLoggedIn);
            }
        });
    };

    const handleFiles = (fileList) => {
        const files = [...fileList];
        if (!files.length) return;

        const maxRaw = document.getElementById('file-input')?.dataset.maxsize;
        const maxFileSize = maxRaw ? Number(maxRaw) : null;
        if (maxFileSize) {
            const oversized = files.find((f) => f.size > maxFileSize);
            if (oversized) {
                showToast(`File size must be less than ${formatBytes(maxFileSize)}`, true);
                return;
            }
        }

        const tbody = document.querySelector('#file-list tbody');
        const rows = files.map((file) => createFileRow(tbody, file.name, file.size, { pending: true }));

        const lastRow = rows[rows.length - 1];
        document.getElementById('table-wrapper')?.scrollTo({
            top: lastRow.offsetTop,
            left: 0,
            behavior: 'smooth',
        });
        uploadFiles(files, rows);
    };

    const collectDroppedFiles = async (dataTransfer) => {
        const items = [...(dataTransfer?.items || [])];
        if (!items.length || typeof items[0]?.webkitGetAsEntry !== 'function') {
            return [...(dataTransfer?.files || [])];
        }

        const traverse = (entry) => new Promise((resolve) => {
            if (!entry) return resolve([]);
            if (entry.isFile) {
                entry.file((f) => resolve([f]), () => resolve([]));
                return;
            }
            if (entry.isDirectory) {
                const reader = entry.createReader();
                const all = [];
                const readBatch = () => {
                    reader.readEntries(async (entries) => {
                        if (!entries.length) {
                            const nested = await Promise.all(all.map(traverse));
                            resolve(nested.flat());
                            return;
                        }
                        all.push(...entries);
                        readBatch();
                    }, () => resolve([]));
                };
                readBatch();
                return;
            }
            resolve([]);
        });

        const entries = items.map((item) => item.webkitGetAsEntry()).filter(Boolean);
        const groups = await Promise.all(entries.map(traverse));
        return groups.flat();
    };

    document.addEventListener('DOMContentLoaded', () => {
        const container = document.getElementById('container');
        const isLoggedIn = container?.dataset.loggedIn === 'true';
        const uploadBtn = document.getElementById('upload-button');
        const fileInput = document.getElementById('file-input');
        const expirationInput = document.getElementById('expiration');
        const burnToggle = document.getElementById('burn-toggle');
        const searchInput = document.getElementById('file-search');
        const tbody = document.querySelector('#file-list tbody');
        const tableHeaders = document.querySelectorAll('#file-list th[data-format]');
        let dragDepth = 0;

        window.addEventListener('dragenter', (event) => {
            event.preventDefault();
            dragDepth++;
            document.body.classList.add('dragover');
        });

        window.addEventListener('dragleave', (event) => {
            event.preventDefault();
            dragDepth = Math.max(0, dragDepth - 1);
            if (dragDepth === 0) document.body.classList.remove('dragover');
        });

        window.addEventListener('dragover', (event) => event.preventDefault());

        window.addEventListener('drop', async (event) => {
            event.preventDefault();
            document.body.classList.remove('dragover');
            dragDepth = 0;
            const dropped = await collectDroppedFiles(event.dataTransfer);
            if (dropped.length) handleFiles(dropped);
        });

        window.addEventListener('paste', (event) => {
            const tag = document.activeElement?.tagName;
            if (tag === 'INPUT' || tag === 'TEXTAREA') return;
            const files = event.clipboardData?.files;
            if (files?.length) {
                event.preventDefault();
                handleFiles(files);
            }
        });

        uploadBtn?.addEventListener('click', (event) => {
            event.preventDefault();
            fileInput?.click();
        });

        fileInput?.addEventListener('change', (event) => {
            if (event.target.files?.length) {
                handleFiles(event.target.files);
            }
            event.target.value = '';
        });

        if (expirationInput) {
            const savedExp = localStorage.getItem(STORAGE_KEYS.EXPIRATION);
            if (savedExp) {
                expirationInput.value = savedExp;
            } else if (container?.dataset.defaultExpiration) {
                expirationInput.value = container.dataset.defaultExpiration;
            }
            if (expirationInput.value === '') expirationInput.selectedIndex = 0;
            expirationInput.addEventListener('input', () => {
                localStorage.setItem(STORAGE_KEYS.EXPIRATION, expirationInput.value);
            });
        }

        burnToggle?.addEventListener('click', () => {
            const next = burnToggle.getAttribute('aria-pressed') !== 'true';
            burnToggle.setAttribute('aria-pressed', String(next));
        });

        searchInput?.addEventListener('input', () => {
            const q = searchInput.value.trim().toLowerCase();
            document.querySelectorAll('#file-list tbody tr').forEach((row) => {
                const name = (row.cells[0]?.querySelector('a')?.textContent || '').toLowerCase();
                const share = (row.dataset.filename || '').toLowerCase();
                const match = !q || name.includes(q) || (q.length >= 4 && share.includes(q));
                row.style.display = match ? '' : 'none';
            });
            updateSummary();
        });

        tableHeaders.forEach((header, index) => {
            header.addEventListener('click', () => {
                header.classList.add('active');
                const descending = header.classList.contains('desc');
                sortTable(index, descending, header.dataset.format);
                header.classList.toggle('desc');
                tableHeaders.forEach((h, i) => {
                    if (i !== index) h.classList.remove('active', 'desc');
                });
            });
        });

        const userPill = document.getElementById('user-pill');
        const userMenuTrigger = document.getElementById('user-menu-trigger');
        const userMenuDropdown = document.getElementById('user-menu-dropdown');
        const setUserMenuOpen = (open) => {
            if (!userPill || !userMenuTrigger || !userMenuDropdown) return;
            userPill.dataset.open = String(open);
            userMenuTrigger.setAttribute('aria-expanded', String(open));
            userMenuDropdown.inert = !open;
        };
        const closeUserMenu = () => setUserMenuOpen(false);

        userMenuTrigger?.addEventListener('click', (e) => {
            e.stopPropagation();
            setUserMenuOpen(userPill?.dataset.open !== 'true');
        });

        document.addEventListener('click', (e) => {
            if (!e.target.closest('#corner-actions')) {
                closeUserMenu();
            }
        });

        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') closeUserMenu();
        });

        document.getElementById('logout')?.addEventListener('click', () => {
            closeUserMenu();
            fetch('/api/logout', {
                method: 'POST',
                headers: { 'X-CSRF-Token': getCsrfToken() },
            }).then(() => {
                localStorage.removeItem(STORAGE_KEYS.FILES);
                window.location.href = '/';
            });
        });

        // Preview dialog
        const previewDialog = document.getElementById('preview-dialog');
        const previewTitle = document.getElementById('preview-title');
        const previewRaw = document.getElementById('preview-raw-link');
        const previewBody = document.getElementById('preview-body');

        const closePreview = () => {
            previewBody?.replaceChildren();
            previewDialog?.close();
        };

        previewDialog?.querySelector('.dialog-close')?.addEventListener('click', closePreview);
        document.getElementById('preview-copy-btn')?.addEventListener('click', () => {
            const href = previewRaw?.getAttribute('href');
            if (!href || href === '#') return;
            navigator.clipboard.writeText(window.location.origin + href)
                .then(() => showToast('Link copied to clipboard'))
                .catch(() => showToast('Failed to copy link', true));
        });
        previewDialog?.addEventListener('click', (e) => {
            if (e.target === previewDialog) closePreview();
        });
        previewDialog?.addEventListener('cancel', closePreview);

        const openPreview = async (row) => {
            const href = row.cells[0]?.querySelector('a')?.getAttribute('href');
            const name = row.cells[0]?.querySelector('a')?.textContent || 'Preview';
            if (!href || !previewDialog || !previewBody) return;

            const ext = getExtension(name);
            previewTitle.textContent = name;
            previewRaw.href = href;
            previewBody.replaceChildren();

            if (PREVIEW_IMAGE_EXTS.has(ext)) {
                const img = document.createElement('img');
                img.src = href;
                img.alt = name;
                previewBody.appendChild(img);
            } else if (PREVIEW_VIDEO_EXTS.has(ext)) {
                const video = document.createElement('video');
                video.src = href;
                video.controls = true;
                video.autoplay = true;
                previewBody.appendChild(video);
            } else if (PREVIEW_AUDIO_EXTS.has(ext)) {
                const audio = document.createElement('audio');
                audio.src = href;
                audio.controls = true;
                audio.autoplay = true;
                previewBody.appendChild(audio);
            } else if (PREVIEW_TEXT_EXTS.has(ext)) {
                const pre = document.createElement('pre');
                pre.textContent = 'Loading...';
                previewBody.appendChild(pre);
                fetch(href)
                    .then((r) => r.text())
                    .then((txt) => { pre.textContent = txt.slice(0, 200000); })
                    .catch(() => { pre.textContent = 'Failed to load preview.'; });
            }
            previewDialog.showModal();
        };

        // Edit dialog
        const editDialog = document.getElementById('edit-dialog');
        const editForm = document.getElementById('edit-form');
        const editNameInput = document.getElementById('edit-name');
        const editExpSelect = document.getElementById('edit-expiration');
        const editBurnInput = document.getElementById('edit-burn');
        let editingRow = null;

        editDialog?.querySelector('.dialog-close')?.addEventListener('click', () => editDialog.close());
        editDialog?.addEventListener('click', (e) => {
            if (e.target === editDialog) editDialog.close();
        });

        const openEdit = (row) => {
            if (!editDialog) return;
            editingRow = row;
            editNameInput.value = row.cells[0]?.querySelector('a')?.textContent || '';
            editExpSelect.selectedIndex = 0;
            editBurnInput.checked = row.dataset.burn === 'true';
            editDialog.showModal();
            editNameInput.focus();
        };

        editForm?.addEventListener('submit', async (e) => {
            e.preventDefault();
            if (!editingRow) return;
            const filename = editingRow.dataset.filename;
            if (!filename) return;

            const payload = {
                original_name: editNameInput.value.trim(),
                expiration: editExpSelect.value,
                burn_after_read: editBurnInput.checked,
            };
            if (!isLoggedIn) {
                const stored = getStoredFiles().find((f) => f.name === filename);
                payload.password = stored?.password || '';
            }

            try {
                const resp = await fetch(`/api/files/${encodeURIComponent(filename)}`, {
                    method: 'PATCH',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': getCsrfToken(),
                    },
                    body: JSON.stringify(payload),
                });
                const data = await resp.json();
                if (!resp.ok) {
                    showToast(data?.message || 'Failed to update file', true);
                    return;
                }

                const anchor = editingRow.cells[0].querySelector('a');
                anchor.textContent = data.original_name;
                editingRow.dataset.burn = data.burn_after_read ? 'true' : 'false';
                editingRow.dataset.expires = data.expires ? String(data.expires) : '';

                const downloads = Number(editingRow.dataset.downloads || 0);
                syncRowBadgesAndPreview(editingRow, data.original_name, data.burn_after_read, downloads);

                if (data.expires) {
                    editingRow.cells[2].dataset.sort = String(data.expires);
                    editingRow.cells[2].replaceChildren(cloneTimerElement(data.expires));
                    updateTimers();
                } else {
                    const createdTs = Number(editingRow.cells[2].dataset.sort || Math.floor(Date.now() / 1000));
                    renderPermanentDate(editingRow.cells[2], createdTs);
                }

                if (!isLoggedIn) {
                    updateStoredFile(filename, {
                        original_name: data.original_name,
                        expires: data.expires,
                        burn_after_read: data.burn_after_read,
                    });
                }

                editDialog.close();
                showToast('File updated');
            } catch {
                showToast('Network error updating file', true);
            }
        });

        // API Tokens dialog (logged-in users)
        const tokensDialog = document.getElementById('tokens-dialog');
        const openTokensBtn = document.getElementById('open-tokens');
        const tokenCreateForm = document.getElementById('token-create-form');
        const tokenListEl = document.getElementById('token-list');
        const tokenCreatedBox = document.getElementById('token-created-box');
        const tokenSecretEl = document.getElementById('token-secret-value');
        const tokenCurlEl = document.getElementById('token-curl-example');

        const loadTokens = async () => {
            if (!tokenListEl) return;
            try {
                const resp = await fetch('/api/tokens');
                if (!resp.ok) return;
                const data = await resp.json();
                tokenListEl.replaceChildren();
                if (!data.tokens.length) {
                    const li = document.createElement('li');
                    li.textContent = 'No API tokens yet.';
                    tokenListEl.appendChild(li);
                    return;
                }
                data.tokens.forEach((tok) => {
                    const li = document.createElement('li');
                    const info = document.createElement('div');
                    const title = document.createElement('strong');
                    title.textContent = tok.name;
                    const meta = document.createElement('div');
                    meta.className = 'token-meta';
                    meta.textContent = `${tok.prefix}…`;
                    info.append(title, meta);

                    const revBtn = document.createElement('button');
                    revBtn.type = 'button';
                    revBtn.className = 'dialog-mini-btn';
                    revBtn.textContent = 'Revoke';
                    revBtn.addEventListener('click', async () => {
                        const r = await fetch(`/api/tokens/${tok.id}`, {
                            method: 'DELETE',
                            headers: { 'X-CSRF-Token': getCsrfToken() },
                        });
                        if (r.ok) {
                            showToast('Token revoked');
                            loadTokens();
                        }
                    });
                    li.append(info, revBtn);
                    tokenListEl.appendChild(li);
                });
            } catch {
                // Ignore transient errors.
            }
        };

        openTokensBtn?.addEventListener('click', () => {
            closeUserMenu();
            if (tokenCreatedBox) tokenCreatedBox.hidden = true;
            loadTokens();
            tokensDialog?.showModal();
        });

        tokensDialog?.querySelector('.dialog-close')?.addEventListener('click', () => tokensDialog.close());
        tokensDialog?.addEventListener('click', (e) => {
            if (e.target === tokensDialog) tokensDialog.close();
        });

        tokenCreateForm?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const labelInput = document.getElementById('token-name-input');
            const name = labelInput?.value.trim() || 'default';
            const resp = await fetch('/api/tokens', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': getCsrfToken(),
                },
                body: JSON.stringify({ name }),
            });
            const data = await resp.json();
            if (!resp.ok) {
                showToast(data?.message || 'Failed to create token', true);
                return;
            }
            if (labelInput) labelInput.value = '';
            tokenSecretEl.textContent = data.token;
            tokenCurlEl.textContent = `curl -H "Authorization: Bearer ${data.token}" -F "file=@example.png" ${window.location.origin}/api/upload`;
            tokenCreatedBox.hidden = false;
            loadTokens();
        });

        document.getElementById('copy-token-btn')?.addEventListener('click', () => {
            navigator.clipboard.writeText(tokenSecretEl.textContent || '')
                .then(() => showToast('Token copied'))
                .catch(() => showToast('Failed to copy token', true));
        });

        const copyRowLink = (row) => {
            if (!row || row.querySelector('progress') || row.cells[2]?.classList.contains('error')) return;
            const href = row.cells[0]?.querySelector('a')?.getAttribute('href');
            if (!href) return;
            const url = window.location.origin + href;
            navigator.clipboard.writeText(url).then(() => {
                row.cells[0].classList.add('copied');
                showToast('Link copied to clipboard');
                setTimeout(() => row.cells[0].classList.remove('copied'), 900);
            }).catch(() => showToast('Failed to copy link', true));
        };

        const deleteRowFile = async (row) => {
            if (!row) return;
            if (row.querySelector('.timer.expired') || row.cells[2]?.classList.contains('error')) {
                row.remove();
                updateSummary();
                return;
            }
            if (row.querySelector('progress')) {
                row.cancelUpload?.();
                return;
            }
            const filename = row.dataset.filename;
            if (!filename) return;

            const payload = { filename };
            if (!isLoggedIn) {
                const stored = getStoredFiles().find((file) => file.name === filename);
                payload.password = stored?.password || '';
            }

            try {
                const response = await fetch('/api/delete', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': getCsrfToken(),
                    },
                    body: JSON.stringify(payload),
                });
                if (response.ok) {
                    removeStoredFile(filename);
                    row.remove();
                    updateSummary();
                    showToast('File deleted');
                    return;
                }
                let message = 'Failed to delete file.';
                try {
                    const data = await response.json();
                    if (data?.message) message = data.message;
                } catch {
                    // Keep fallback message.
                }
                showToast(message, true);
            } catch {
                showToast('Network error deleting file.', true);
            }
        };

        document.addEventListener('keydown', (event) => {
            if (event.key === 'Shift') document.body.classList.add('shift');
        });
        document.addEventListener('keyup', (event) => {
            if (event.key === 'Shift') document.body.classList.remove('shift');
        });

        tbody?.addEventListener('click', (event) => {
            const row = event.target.closest('tr');
            if (!row) return;

            if (event.target.closest('.preview-btn')) {
                openPreview(row);
                return;
            }
            if (event.target.closest('.edit-btn')) {
                openEdit(row);
                return;
            }
            if (event.target.closest('.copy-btn')) {
                copyRowLink(row);
                return;
            }
            if (event.target.closest('.delete-btn')) {
                deleteRowFile(row);
                return;
            }
            if (event.target.closest('.cancel-upload-btn')) {
                row.cancelUpload?.();
                return;
            }

            if (event.shiftKey) {
                deleteRowFile(row);
                return;
            }
            if (event.target.tagName === 'A') return;
            copyRowLink(row);
        });

        if (!isLoggedIn && tbody) {
            const files = getStoredFiles();
            const now = Math.floor(Date.now() / 1000);
            const activeFiles = files.filter((f) => !f.expires || f.expires > now);
            if (activeFiles.length !== files.length) {
                localStorage.setItem(STORAGE_KEYS.FILES, JSON.stringify(activeFiles));
            }
            activeFiles.forEach((file) => {
                const row = createFileRow(tbody, file.original_name, file.size || 0);
                finalizeFileRow(row, file);
            });
        }

        document.getElementById('corner-img')?.addEventListener('contextmenu', (event) => {
            event.preventDefault();
        });

        const mobileQuery = window.matchMedia('(max-width: 768px)');
        const handleMobile = (e) => {
            if (uploadBtn) {
                uploadBtn.textContent = e.matches ? 'select files' : 'select or drop files';
            }
            document.querySelectorAll('.permanent-date').forEach((el) => {
                const dateOnly = el.dataset.date;
                const timeOnly = el.dataset.time;
                const dateText = el.querySelector('.date-text');
                if (!dateOnly || !dateText) return;
                dateText.textContent = e.matches
                    ? dateOnly
                    : (timeOnly ? `${dateOnly} ${timeOnly}` : dateOnly);
            });
        };

        handleMobile(mobileQuery);
        mobileQuery.addEventListener('change', handleMobile);

        updateTimers();
        updateSummary();
        setInterval(updateTimers, 1000);
    });
})();

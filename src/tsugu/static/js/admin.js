(() => {
    'use strict';

    const getCsrfToken = () =>
        document.querySelector('meta[name="csrf-token"]')?.content || '';

    const showToast = (message, isError = false) => {
        const container = document.getElementById('toast-container');
        if (!container) return;
        const toast = document.createElement('div');
        toast.className = isError ? 'toast error' : 'toast';
        toast.textContent = message;
        container.appendChild(toast);
        setTimeout(() => toast.remove(), 2600);
    };

    const formatBytes = (bytes) => {
        if (!bytes || bytes <= 0) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
        let i = 0;
        let value = Number(bytes);
        while (value >= 1024 && i < units.length - 1) {
            value /= 1024;
            i++;
        }
        const decimals = (i === 0 || value >= 10 || Number.isInteger(value)) ? 0 : 1;
        return `${value.toFixed(decimals)} ${units[i]}`;
    };

    const apiJson = async (url, options = {}) => {
        const headers = { ...(options.headers || {}) };
        if (options.method && options.method !== 'GET') {
            headers['X-CSRF-Token'] = getCsrfToken();
        }
        if (options.body && typeof options.body !== 'string') {
            headers['Content-Type'] = 'application/json';
            options.body = JSON.stringify(options.body);
        }
        const resp = await fetch(url, { ...options, headers });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            throw new Error(data?.message || `Request failed (${resp.status})`);
        }
        return data;
    };

    let state = null;

    const formatUptime = (seconds) => {
        const s = Math.max(0, Math.floor(Number(seconds) || 0));
        const d = Math.floor(s / 86400);
        const h = Math.floor((s % 86400) / 3600);
        const m = Math.floor((s % 3600) / 60);
        if (d > 0) return `${d}d ${h}h ${m}m`;
        if (h > 0) return `${h}h ${m}m`;
        if (m > 0) return `${m}m ${s % 60}s`;
        return `${s}s`;
    };

    const renderOverview = () => {
        if (!state) return;
        const st = state.stats;
        const ro = state.config.readonly;

        // Alerts & warnings banner
        const alertsEl = document.getElementById('overview-alerts');
        alertsEl.replaceChildren();
        const alerts = [...(state.warnings || [])];
        if (st.broken_symlinks > 0) {
            alerts.push(`${st.broken_symlinks} broken symlink(s) detected — run Storage Doctor Clean up.`);
        }
        if (st.low_disk_threshold && st.disk_free < st.low_disk_threshold) {
            alerts.push(`Free disk space (${formatBytes(st.disk_free)}) is below low-disk threshold (${formatBytes(st.low_disk_threshold)}).`);
        }
        alerts.forEach((msg) => {
            const div = document.createElement('div');
            div.className = 'alert-banner';
            div.textContent = msg;
            alertsEl.appendChild(div);
        });
        alertsEl.hidden = alerts.length === 0;

        // Stat cards
        document.getElementById('stat-users').textContent = String(st.users);
        document.getElementById('stat-users-sub').textContent =
            `${st.active_invites} active invite${st.active_invites === 1 ? '' : 's'} · ${st.api_tokens} token${st.api_tokens === 1 ? '' : 's'}`;

        document.getElementById('stat-files').textContent = String(st.files);
        const fileParts = [];
        if (st.expiring_files > 0) fileParts.push(`${st.expiring_files} expiring`);
        if (st.burn_files > 0) fileParts.push(`${st.burn_files} burn`);
        if (st.symlink_count > 0) fileParts.push(`${st.symlink_count} symlinked`);
        document.getElementById('stat-files-sub').textContent = fileParts.join(' · ') || 'all permanent';

        document.getElementById('stat-downloads').textContent = String(st.total_downloads);
        document.getElementById('stat-downloads-sub').textContent =
            st.broken_symlinks > 0 ? `${st.broken_symlinks} broken symlink(s)` : 'healthy links';

        document.getElementById('stat-used').textContent = formatBytes(st.total_size);
        const usedSubParts = [];
        if (st.max_total_storage) {
            const pct = Math.min(100, Math.round((st.total_size / st.max_total_storage) * 100));
            usedSubParts.push(`${pct}% of ${formatBytes(st.max_total_storage)}`);
            document.getElementById('stat-used-meter').hidden = false;
            const usedFill = document.getElementById('stat-used-fill');
            usedFill.style.width = `${pct}%`;
            usedFill.classList.toggle('warn', pct >= 85);
        } else {
            usedSubParts.push('no quota');
            document.getElementById('stat-used-meter').hidden = true;
        }
        if (st.symlink_size > 0) {
            usedSubParts.push(`+${formatBytes(st.symlink_size)} symlinked`);
        }
        document.getElementById('stat-used-sub').textContent = usedSubParts.join(' · ');

        document.getElementById('stat-free').textContent = formatBytes(st.disk_free);
        const diskUsedPct = st.disk_total > 0
            ? Math.min(100, Math.round(((st.disk_total - st.disk_free) / st.disk_total) * 100))
            : 0;
        document.getElementById('stat-free-sub').textContent =
            `${diskUsedPct}% used of ${formatBytes(st.disk_total)}`;
        const freeFill = document.getElementById('stat-free-fill');
        freeFill.style.width = `${diskUsedPct}%`;
        const diskLow = Boolean(
            (st.low_disk_threshold && st.disk_free < st.low_disk_threshold) ||
            (st.min_free_space && st.disk_free < st.min_free_space) ||
            diskUsedPct >= 90
        );
        freeFill.classList.toggle('warn', diskLow);

        // Top file types
        const typesEl = document.getElementById('type-breakdown');
        typesEl.replaceChildren();
        const types = state.type_breakdown || [];
        if (!types.length) {
            const p = document.createElement('p');
            p.className = 'muted-note';
            p.textContent = 'No files uploaded yet.';
            typesEl.appendChild(p);
        } else {
            const maxTypeSize = Math.max(1, ...types.map((t) => t.size || 1));
            types.forEach((t) => {
                const row = document.createElement('div');
                row.className = 'type-row';

                const head = document.createElement('div');
                head.className = 'type-row-head';
                const name = document.createElement('span');
                name.className = 'type-name';
                name.textContent = t.type;
                const meta = document.createElement('span');
                meta.className = 'type-meta';
                meta.textContent = `${t.count} file${t.count === 1 ? '' : 's'} · ${formatBytes(t.size)}`;
                head.append(name, meta);

                const track = document.createElement('div');
                track.className = 'type-bar-track';
                const fill = document.createElement('div');
                fill.className = 'type-bar-fill';
                fill.style.width = `${Math.max(4, Math.round((t.size / maxTypeSize) * 100))}%`;
                track.appendChild(fill);

                row.append(head, track);
                typesEl.appendChild(row);
            });
        }

        // Recent uploads (top 5)
        const recentBody = document.getElementById('recent-uploads-body');
        recentBody.replaceChildren();
        const recent = (state.files || []).slice(0, 5);
        if (!recent.length) {
            const tr = recentBody.insertRow();
            const td = tr.insertCell();
            td.colSpan = 4;
            td.textContent = 'No files yet.';
        } else {
            recent.forEach((f) => {
                const tr = recentBody.insertRow();
                const nameCell = tr.insertCell();
                const link = document.createElement('a');
                link.href = f.url;
                link.target = '_blank';
                link.rel = 'noopener';
                link.textContent = f.original_name + (f.burn_after_read ? ' 🔥' : '');
                nameCell.appendChild(link);

                tr.insertCell().textContent = f.owner_name || '-';
                const sizeCell = tr.insertCell();
                sizeCell.className = 'mono';
                sizeCell.textContent = formatBytes(f.size);

                const act = tr.insertCell();
                act.className = 'right';
                const delBtn = document.createElement('button');
                delBtn.type = 'button';
                delBtn.className = 'dialog-mini-btn danger-btn';
                delBtn.textContent = 'Delete';
                delBtn.addEventListener('click', async () => {
                    try {
                        await apiJson(`/api/admin/files/${encodeURIComponent(f.name)}`, { method: 'DELETE' });
                        showToast('File deleted');
                        await refresh();
                    } catch (err) {
                        showToast(err.message, true);
                    }
                });
                act.appendChild(delBtn);
            });
        }

        // System & Runtime Info
        const dl = document.getElementById('readonly-info');
        dl.replaceChildren();
        const emailLabel = ro.email_configured
            ? `ready (thresh: ${ro.low_disk_threshold === '0' ? 'off' : ro.low_disk_threshold})`
            : 'not configured';
        const cleanupLabel = ro.cleanup_running
            ? `running (every ${ro.deletion_interval}s)`
            : 'inactive (CLI/test context)';
        const entries = [
            ['Tsugu Version', `v${ro.version} · up ${formatUptime(ro.uptime_seconds)}`],
            ['Cleanup Worker', cleanupLabel],
            ['Email Alerts', emailLabel],
            ['Access Policy', `reg: ${ro.registration_mode} · guests: ${ro.allow_anonymous_upload ? 'on' : 'off'}`],
            ['Config File', ro.config_path],
            ['Server Bind', `${ro.server_host}:${ro.server_port} (${ro.server_threads} threads)`],
            ['URL Prefix', ro.url_prefix],
            ['Trusted Proxies', String(ro.trusted_proxies)],
            ['Database', ro.database],
            ['Upload Folder', ro.upload_folder],
        ];
        entries.forEach(([label, val]) => {
            const wrap = document.createElement('div');
            const dt = document.createElement('dt');
            dt.textContent = label;
            const dd = document.createElement('dd');
            dd.textContent = val;
            wrap.append(dt, dd);
            dl.appendChild(wrap);
        });
    };

    const populateConfigForm = () => {
        const form = document.getElementById('admin-config-form');
        if (!form || !state) return;
        const cfg = state.config.editable;
        Object.entries(cfg).forEach(([key, val]) => {
            const el = form.elements.namedItem(key);
            if (!el) return;
            if (el.type === 'checkbox') {
                el.checked = Boolean(val);
            } else {
                el.value = val ?? '';
            }
        });
        const pwInput = form.elements.namedItem('smtp_password');
        if (pwInput) {
            pwInput.value = '';
            pwInput.placeholder = cfg.smtp_password_set ? '•••••••• (saved)' : 'app password';
        }
    };

    const renderInvites = () => {
        const tbody = document.getElementById('admin-invites-body');
        if (!tbody || !state) return;
        tbody.replaceChildren();
        if (!state.invites.length) {
            const tr = tbody.insertRow();
            const td = tr.insertCell();
            td.colSpan = 5;
            td.textContent = 'No invites yet.';
            return;
        }
        state.invites.forEach((inv) => {
            const tr = tbody.insertRow();
            const cCode = tr.insertCell();
            cCode.className = 'mono';
            cCode.textContent = inv.code;

            tr.insertCell().textContent = `${inv.uses}/${inv.max_uses <= 0 ? '∞' : inv.max_uses}`;
            const status = inv.expired ? 'expired' : (inv.max_uses > 0 && inv.uses >= inv.max_uses ? 'exhausted' : 'active');
            tr.insertCell().textContent = status;
            tr.insertCell().textContent = inv.creator || '-';

            const act = tr.insertCell();
            act.className = 'right';
            const copyBtn = document.createElement('button');
            copyBtn.type = 'button';
            copyBtn.className = 'dialog-mini-btn';
            copyBtn.textContent = 'Copy URL';
            copyBtn.addEventListener('click', () => {
                navigator.clipboard.writeText(inv.url)
                    .then(() => showToast('Invite URL copied'))
                    .catch(() => showToast('Failed to copy URL', true));
            });

            const revBtn = document.createElement('button');
            revBtn.type = 'button';
            revBtn.className = 'dialog-mini-btn danger-btn';
            revBtn.textContent = 'Revoke';
            revBtn.style.marginLeft = '6px';
            revBtn.addEventListener('click', async () => {
                try {
                    await apiJson(`/api/admin/invites/${inv.id}`, { method: 'DELETE' });
                    showToast('Invite revoked');
                    await refresh();
                } catch (err) {
                    showToast(err.message, true);
                }
            });
            act.append(copyBtn, revBtn);
        });
    };

    const renderUsers = () => {
        const tbody = document.getElementById('admin-users-body');
        if (!tbody || !state) return;
        tbody.replaceChildren();
        state.users.forEach((u) => {
            const tr = tbody.insertRow();
            tr.insertCell().textContent = u.username;
            tr.insertCell().textContent = u.is_admin ? 'admin' : 'user';
            tr.insertCell().textContent = String(u.file_count);
            const storageCell = tr.insertCell();
            storageCell.className = 'mono';
            storageCell.textContent = formatBytes(u.storage_used);

            const act = tr.insertCell();
            act.className = 'right';
            const isSelf = u.id === state.acting_user_id;

            const roleBtn = document.createElement('button');
            roleBtn.type = 'button';
            roleBtn.className = 'dialog-mini-btn';
            roleBtn.textContent = u.is_admin ? 'Demote' : 'Make admin';
            roleBtn.disabled = isSelf;
            roleBtn.addEventListener('click', async () => {
                try {
                    await apiJson(`/api/admin/users/${u.id}`, {
                        method: 'PATCH',
                        body: { is_admin: !u.is_admin },
                    });
                    showToast('User role updated');
                    await refresh();
                } catch (err) {
                    showToast(err.message, true);
                }
            });

            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'dialog-mini-btn danger-btn';
            delBtn.textContent = 'Delete';
            delBtn.disabled = isSelf;
            delBtn.style.marginLeft = '6px';
            delBtn.addEventListener('click', async () => {
                try {
                    await apiJson(`/api/admin/users/${u.id}`, { method: 'DELETE' });
                    showToast(`User '${u.username}' deleted`);
                    await refresh();
                } catch (err) {
                    showToast(err.message, true);
                }
            });

            act.append(roleBtn, delBtn);
        });
    };

    const renderFiles = () => {
        const tbody = document.getElementById('admin-files-body');
        const q = (document.getElementById('admin-file-filter')?.value || '').trim().toLowerCase();
        if (!tbody || !state) return;
        tbody.replaceChildren();

        const filtered = state.files.filter((f) => {
            if (!q) return true;
            return (
                f.original_name.toLowerCase().includes(q) ||
                f.name.toLowerCase().includes(q) ||
                (f.owner_name || '').toLowerCase().includes(q)
            );
        });

        if (!filtered.length) {
            const tr = tbody.insertRow();
            const td = tr.insertCell();
            td.colSpan = 5;
            td.textContent = 'No matching files.';
            return;
        }

        filtered.forEach((f) => {
            const tr = tbody.insertRow();
            const nameCell = tr.insertCell();
            const link = document.createElement('a');
            link.href = f.url;
            link.target = '_blank';
            link.rel = 'noopener';
            link.textContent = f.original_name + (f.burn_after_read ? ' 🔥' : '');
            nameCell.appendChild(link);

            tr.insertCell().textContent = f.owner_name || '-';
            const sizeCell = tr.insertCell();
            sizeCell.className = 'mono';
            sizeCell.textContent = formatBytes(f.size);
            tr.insertCell().textContent = String(f.downloads);

            const act = tr.insertCell();
            act.className = 'right';
            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'dialog-mini-btn danger-btn';
            delBtn.textContent = 'Delete';
            delBtn.addEventListener('click', async () => {
                try {
                    await apiJson(`/api/admin/files/${encodeURIComponent(f.name)}`, { method: 'DELETE' });
                    showToast('File deleted');
                    await refresh();
                } catch (err) {
                    showToast(err.message, true);
                }
            });
            act.appendChild(delBtn);
        });
    };

    const refresh = async () => {
        state = await apiJson('/api/admin/overview');
        renderOverview();
        populateConfigForm();
        renderInvites();
        renderUsers();
        renderFiles();
    };

    document.addEventListener('DOMContentLoaded', () => {
        const tabs = document.querySelectorAll('.admin-tab');
        const panels = document.querySelectorAll('.admin-panel');

        tabs.forEach((tab) => {
            tab.addEventListener('click', () => {
                const target = tab.dataset.tab;
                tabs.forEach((t) => {
                    const active = t === tab;
                    t.classList.toggle('active', active);
                    t.setAttribute('aria-selected', String(active));
                });
                panels.forEach((p) => {
                    const show = p.id === `tab-${target}`;
                    p.classList.toggle('active', show);
                    p.hidden = !show;
                });
            });
        });

        document.getElementById('admin-logout')?.addEventListener('click', async () => {
            await fetch('/api/logout', {
                method: 'POST',
                headers: { 'X-CSRF-Token': getCsrfToken() },
            });
            window.location.href = '/';
        });

        const runDoctor = async (fix) => {
            try {
                const res = await apiJson('/api/admin/doctor', {
                    method: 'POST',
                    body: { fix },
                });
                const summary =
                    `Broken symlinks: ${res.broken_symlinks} · ` +
                    `Missing files: ${res.missing_files} · ` +
                    `Expired rows: ${res.expired_files} · ` +
                    `Orphaned files: ${res.orphaned_files}` +
                    (res.fixed ? ' (cleaned)' : '');
                document.getElementById('doctor-result').textContent = summary;
                if (fix) await refresh();
            } catch (err) {
                showToast(err.message, true);
            }
        };

        document.getElementById('doctor-check-btn')?.addEventListener('click', () => runDoctor(false));
        document.getElementById('doctor-fix-btn')?.addEventListener('click', () => runDoctor(true));

        document.getElementById('admin-config-form')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const form = e.currentTarget;
            const payload = {};
            for (const el of form.elements) {
                if (!el.name) continue;
                payload[el.name] = el.type === 'checkbox' ? el.checked : el.value;
            }
            try {
                const res = await apiJson('/api/admin/config', {
                    method: 'POST',
                    body: payload,
                });
                const warnEl = document.getElementById('config-warnings');
                warnEl.textContent = res.warnings?.length ? `Warnings: ${res.warnings.join(' ')}` : '';
                showToast('Configuration saved');
                await refresh();
            } catch (err) {
                showToast(err.message, true);
            }
        });

        document.getElementById('admin-invite-form')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const maxUses = Number(document.getElementById('invite-uses')?.value || 1);
            const expires = document.getElementById('invite-expires')?.value.trim() || '';
            try {
                const inv = await apiJson('/api/admin/invites', {
                    method: 'POST',
                    body: { max_uses: maxUses, expires },
                });
                const box = document.getElementById('invite-created-box');
                document.getElementById('invite-created-url').textContent = inv.url;
                box.hidden = false;
                showToast('Invite created');
                await refresh();
            } catch (err) {
                showToast(err.message, true);
            }
        });

        document.getElementById('copy-invite-url-btn')?.addEventListener('click', () => {
            const url = document.getElementById('invite-created-url')?.textContent || '';
            navigator.clipboard.writeText(url)
                .then(() => showToast('Invite URL copied'))
                .catch(() => showToast('Failed to copy URL', true));
        });

        document.getElementById('admin-file-filter')?.addEventListener('input', renderFiles);

        document.getElementById('test-email-btn')?.addEventListener('click', async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true;
            try {
                const res = await apiJson('/api/admin/test-email', { method: 'POST' });
                showToast(res.message || 'Test email sent');
            } catch (err) {
                showToast(err.message, true);
            } finally {
                btn.disabled = false;
            }
        });

        refresh().catch((err) => showToast(err.message, true));
    });
})();

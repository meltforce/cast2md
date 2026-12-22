// Behaviour shared by the server's pages and the transcriber node's.
// The theme is applied by an inline script in base.html, before the first paint.

// ── Requests ────────────────────────────────────────────────────────────────

function escapeHtml(value) {
    const entities = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
    return String(value ?? '').replace(/[&<>"']/g, (char) => entities[char]);
}

/** Send a request and return the parsed answer; throws with the server's message. */
async function api(method, url, body) {
    const options = {method};
    if (body !== undefined) {
        options.headers = {'Content-Type': 'application/json'};
        options.body = JSON.stringify(body);
    }
    const response = await fetch(url, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        throw new Error(typeof data.detail === 'string' ? data.detail : `The server answered ${response.status}`);
    }
    return data;
}

/** Reload and show the message on the fresh page. */
function reloadWith(message) {
    if (message) sessionStorage.setItem('toast', message);
    window.location.reload();
}

/** Send a request, then reload; an error becomes a toast. Returns false on an error. */
async function submitAndReload(method, url, body) {
    try {
        const data = await api(method, url, body);
        reloadWith(data.message);
        return true;
    } catch (error) {
        showError(error.message);
        return false;
    }
}

/** Copy text; the clipboard API exists on https and localhost only. */
async function copyText(text) {
    if (navigator.clipboard) return navigator.clipboard.writeText(text);
    const field = document.createElement('textarea');
    field.value = text;
    field.style.position = 'fixed';
    document.body.append(field);
    field.select();
    const copied = document.execCommand('copy');
    field.remove();
    if (!copied) throw new Error('the browser refused it');
}

// ── Toast ───────────────────────────────────────────────────────────────────

const ICON_CLOSE = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
const ICON_WARN = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17v.5"/></svg>';

/** One toast at a time. An error, or `sticky`, stays until it is dismissed. */
function showToast(message, type = 'info', {sticky = type === 'error'} = {}) {
    document.querySelector('.toast')?.remove();
    const toast = document.createElement('div');
    toast.className = type === 'error' ? 'toast is-error' : 'toast';
    toast.setAttribute('role', type === 'error' ? 'alert' : 'status');
    toast.innerHTML = `${type === 'error' ? ICON_WARN : ''}<div class="toast-body"></div>`
        + (sticky ? `<button type="button" class="toast-dismiss" aria-label="Dismiss">${ICON_CLOSE}</button>` : '');
    toast.querySelector('.toast-body').textContent = message;
    toast.querySelector('.toast-dismiss')?.addEventListener('click', () => toast.remove());
    // An open dialog covers everything outside of it.
    (document.querySelector('dialog[open]') || document.body).append(toast);
    if (!sticky) setTimeout(() => toast.remove(), 4000);
}

function showSuccess(message) { showToast(message, 'success'); }
function showError(message) { showToast(message, 'error'); }
function showInfo(message) { showToast(message, 'info'); }

// ── Dialogs ─────────────────────────────────────────────────────────────────

/** Open a dialog and resolve with its returnValue; '' when it was dismissed. */
function askDialog(dialog) {
    dialog.returnValue = '';
    dialog.showModal();
    return new Promise((resolve) => {
        dialog.addEventListener('close', () => resolve(dialog.returnValue), {once: true});
    });
}

async function showConfirm(message, title = 'Confirm', buttonText = 'Confirm', danger = false) {
    const dialog = document.getElementById('confirmDialog');
    const button = dialog.querySelector('[value="confirm"]');
    dialog.querySelector('.dialog-title').textContent = title;
    dialog.querySelector('.dialog-body').textContent = message;
    button.textContent = buttonText;
    button.className = `btn ${danger ? 'btn-danger' : 'btn-primary'}`;
    return await askDialog(dialog) === 'confirm';
}

/** Ask for one value; resolves with null when the dialog was dismissed. */
async function showPrompt(message, defaultValue = '', title = 'Input', buttonText = 'OK') {
    const dialog = document.getElementById('promptDialog');
    const input = dialog.querySelector('input');
    dialog.querySelector('.dialog-title').textContent = title;
    dialog.querySelector('label').textContent = message;
    dialog.querySelector('[value="confirm"]').textContent = buttonText;
    input.value = defaultValue;
    return await askDialog(dialog) === 'confirm' ? input.value : null;
}

// ── Menus ───────────────────────────────────────────────────────────────────

function closeMenus() {
    document.querySelectorAll('[data-menu][aria-expanded="true"]').forEach((button) => {
        button.setAttribute('aria-expanded', 'false');
        button.nextElementSibling.hidden = true;
    });
}

function toggleMenu(button) {
    const open = button.getAttribute('aria-expanded') === 'true';
    closeMenus();
    if (open) return;
    const menu = button.nextElementSibling;
    button.setAttribute('aria-expanded', 'true');
    menu.hidden = false;
    menu.querySelector('[role="menuitem"]')?.focus();
}

// ── Declarative actions ─────────────────────────────────────────────────────
//
// <button data-menu>            toggles the .menu that follows it
// <button data-dialog="id">     opens the dialog
// <button data-close>           closes the dialog it is in
// <button data-action="POST /api/…">  sends the request and reloads; with
//     data-confirm, data-confirm-title, data-confirm-button and data-danger it
//     asks first

document.addEventListener('click', async (event) => {
    const target = event.target.closest('button, a');
    const menuButton = target?.closest('[data-menu]');
    if (menuButton) return toggleMenu(menuButton);
    closeMenus();
    if (!target) return;

    if (target.dataset.dialog) document.getElementById(target.dataset.dialog).showModal();
    if (target.hasAttribute('data-close')) target.closest('dialog').close();
    if (target.dataset.action) {
        const {action, confirm, confirmTitle, confirmButton, danger} = target.dataset;
        if (confirm && !await showConfirm(confirm, confirmTitle, confirmButton || confirmTitle, danger !== undefined)) return;
        const [method, url] = action.split(' ');
        target.disabled = true;
        if (!await submitAndReload(method, url)) target.disabled = false;
    }
});

document.addEventListener('keydown', (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        const field = [...document.querySelectorAll('[data-search-field]')].find((input) => input.offsetParent);
        event.preventDefault();
        if (field) {
            field.focus();
            field.select();
        } else if (document.querySelector('[data-search-field]')) {
            window.location.href = '/search';
        }
        return;
    }
    const menu = document.querySelector('[data-menu][aria-expanded="true"]')?.nextElementSibling;
    if (!menu) return;
    if (event.key === 'Escape') {
        const button = menu.previousElementSibling;
        closeMenus();
        button.focus();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        const items = [...menu.querySelectorAll('[role="menuitem"]')];
        const step = event.key === 'ArrowDown' ? 1 : -1;
        items[(items.indexOf(document.activeElement) + step + items.length) % items.length].focus();
    }
});

// A cover that does not load gives way to the drawn one behind it.
document.addEventListener('error', (event) => {
    const art = event.target.closest?.('.thumb, .cover');
    if (!art || event.target.tagName !== 'IMG') return;
    art.classList.add('is-blank');
    art.querySelectorAll('img').forEach((image) => image.remove());
}, true);

// ── Page refresh ────────────────────────────────────────────────────────────

/** Reload every `ms`, unless that would take something away from the reader. */
function autoReload(ms) {
    setInterval(() => {
        const busy = document.hidden
            || document.querySelector('dialog[open], [data-menu][aria-expanded="true"], .toast.is-error')
            || document.activeElement?.matches('input, select, textarea');
        if (!busy) window.location.reload();
    }, ms);
}

// ── Theme ───────────────────────────────────────────────────────────────────

function setTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('theme', theme);
}

document.addEventListener('DOMContentLoaded', () => {
    const current = document.documentElement.getAttribute('data-theme');
    document.querySelectorAll('[name="theme"]').forEach((input) => {
        input.checked = input.value === current;
        input.addEventListener('change', () => setTheme(input.value));
    });
    const message = sessionStorage.getItem('toast');
    if (message) {
        sessionStorage.removeItem('toast');
        showSuccess(message);
    }
});

// ── Add feed ────────────────────────────────────────────────────────────────

function setUpAddFeed(dialog) {
    const input = dialog.querySelector('input');
    const results = dialog.querySelector('.results');
    const hint = '<p class="results-state">Results from the iTunes directory appear here.</p>';
    let timer = null;
    let request = 0;
    let adding = false;

    const showState = (text, isError = false) => {
        results.innerHTML = `<p class="${isError ? 'field-error' : 'results-state'}"></p>`;
        results.firstElementChild.textContent = text;
    };
    const resultRow = (url, title, detail, artwork) => `
        <button type="button" class="result" data-feed-url="${escapeHtml(url)}">
            <span class="cover is-sm">${artwork ? `<img src="${escapeHtml(artwork)}" alt="">` : ''}</span>
            <span class="result-text"><span class="title-line">${escapeHtml(title)}</span><span class="mono-meta">${escapeHtml(detail)}</span></span>
        </button>`;

    async function search(term) {
        const current = ++request;
        showState('Searching…');
        try {
            const data = await api('GET', `/api/itunes/search?q=${encodeURIComponent(term)}&limit=10`);
            // A slower answer to an earlier term must not replace this one.
            if (current !== request || adding) return;
            if (!data.results.length) return showState('No podcast found.');
            results.innerHTML = data.results
                .map((result) => resultRow(result.feed_url, result.title, result.author, result.artwork_url))
                .join('');
        } catch (error) {
            if (current === request) showState(error.message, true);
        }
    }

    async function add(url) {
        if (adding) return;
        adding = true;
        input.disabled = true;
        showState('Adding the podcast and reading its episodes…');
        try {
            const feed = await api('POST', '/api/feeds', {url});
            window.location.href = feed.id ? `/feeds/${feed.id}` : '/feeds';
        } catch (error) {
            showState(error.message, true);
            adding = false;
            input.disabled = false;
        }
    }

    input.addEventListener('input', () => {
        clearTimeout(timer);
        request++;
        const term = input.value.trim();
        if (!term) results.innerHTML = hint;
        else if (/^https?:\/\//i.test(term) || term.toLowerCase().includes('podcasts.apple.com')) {
            results.innerHTML = resultRow(term, 'Add podcast from URL', term, '');
        } else timer = setTimeout(() => search(term), 300);
    });
    input.addEventListener('keydown', (event) => {
        const onlyResult = results.querySelectorAll('.result');
        if (event.key === 'Enter' && onlyResult.length === 1) onlyResult[0].click();
    });
    results.addEventListener('click', (event) => {
        const row = event.target.closest('[data-feed-url]');
        if (row) add(row.dataset.feedUrl);
    });
    dialog.addEventListener('close', () => {
        input.value = '';
        results.innerHTML = hint;
    });
}

document.addEventListener('DOMContentLoaded', () => {
    const dialog = document.getElementById('addFeedDialog');
    if (dialog) setUpAddFeed(dialog);
});

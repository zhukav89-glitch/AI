# -*- coding: utf-8 -*-
"""Локальная страница администратора: пользователи, роли и журнал аудита."""
from web_pages import BASE_CSS

ADMIN_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Администрирование — ПреОпКонтроль</title>
<style>""" + BASE_CSS + """
body{padding:20px}
.wrap{max-width:1240px;margin:0 auto}
.topbar{display:flex;justify-content:flex-end;align-items:center;gap:12px;font-size:13px;color:#5a6e85;margin-bottom:14px;flex-wrap:wrap}
.topbar .back{margin-right:auto;text-decoration:none;font-weight:600}
#logout{padding:6px 12px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;color:#0b2b3d;cursor:pointer;font-size:13px}
.panel{background:#fff;border-radius:16px;padding:20px;margin-bottom:16px;box-shadow:0 4px 16px rgba(15,23,42,.06)}
h1{font-size:24px;margin:0 0 4px} h2{font-size:17px;margin:0 0 12px}
.sub{color:#5a6e85;font-size:13px;margin:0 0 14px;line-height:1.5}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
.create-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.create-grid label{margin-top:0}
select{padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;font-size:13px}
.table-wrap{overflow:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:9px 8px;border-bottom:1px solid #e2e8f0;vertical-align:middle}
th{color:#5a6e85;font-weight:600;white-space:nowrap}
.badge{display:inline-block;padding:3px 8px;border-radius:999px;font-size:12px;font-weight:600;background:#e8eef8;color:#1e3c72}
.badge.off{background:#fee2e2;color:#991b1b}
.badge.on{background:#dcfce7;color:#166534}
.actions{display:flex;gap:6px;flex-wrap:wrap}
.small{padding:5px 9px;font-size:12px}
.danger{border-color:#fca5a5;color:#991b1b}
.status{min-height:20px;font-size:13px;color:#5a6e85;margin:8px 0}
.status.err{color:#b42318}.status.ok{color:#166534}
.muted{color:#5a6e85;font-size:12px}
.audit-details{max-width:340px;white-space:pre-wrap;word-break:break-word;font-size:11px;color:#364c63}
.hidden{display:none}
</style></head><body>
<div class="wrap">
  <div class="topbar">
    <a class="back" id="accountBack" href="/account">← Личный кабинет</a>
    <a id="homeLink" href="/">К проверке обследования</a>
    <span>Администратор: <strong>__DISPLAY_NAME__</strong> (<span>@__USERNAME__</span>)</span>
    <button type="button" id="logout">Выйти</button>
  </div>
  <h1>Администрирование</h1>
  <p class="sub">Пользователи, роли, блокировка доступа и журнал действий. Все изменения проверяются на сервере и записываются в журнал аудита.</p>

  <section class="panel">
    <h2>Новый пользователь</h2>
    <form id="createUserForm" novalidate>
      <div class="create-grid">
        <div><label for="newUsername">Логин</label><input id="newUsername" autocomplete="off" maxlength="32" required></div>
        <div><label for="newDisplay">Имя</label><input id="newDisplay" maxlength="100"></div>
        <div><label for="newRole">Роль</label><select id="newRole"><option value="user">Пользователь</option><option value="doctor">Врач</option><option value="auditor">Аудитор</option><option value="admin">Администратор</option></select></div>
        <div><label for="newPassword">Временный пароль</label><input id="newPassword" type="password" autocomplete="new-password" maxlength="1024" required></div>
      </div>
      <p class="hint">Не менее 12 символов, минимум три класса символов; передайте пароль сотруднику по защищённому каналу.</p>
      <button type="submit" class="secondary">Создать пользователя</button>
      <span id="createMsg" class="status" role="status"></span>
    </form>
  </section>

  <section class="panel">
    <div class="toolbar"><h2 style="margin:0">Пользователи</h2><button type="button" class="secondary" id="refreshAll">Обновить</button></div>
    <div id="usersMsg" class="status">Загрузка…</div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Логин</th><th>Имя</th><th>Роль</th><th>Статус</th><th>Последний вход</th><th>Действия</th></tr></thead>
        <tbody id="usersBody"></tbody>
      </table>
    </div>
  </section>

  <section class="panel">
    <h2>Журнал аудита</h2>
    <div id="auditMsg" class="status">Загрузка…</div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Время</th><th>Кто</th><th>Действие</th><th>Объект</th><th>Детали</th></tr></thead>
        <tbody id="auditBody"></tbody>
      </table>
    </div>
  </section>
</div>
<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const TOKEN_KEY = 'preop_session_token';
  let authToken = window.__preopAuthToken || '';
  try { if (!authToken) authToken = sessionStorage.getItem(TOKEN_KEY) || ''; } catch (ignored) {}
  window.__preopAuthToken = authToken;
  let roles = [['admin','Администратор'],['doctor','Врач'],['user','Пользователь'],['auditor','Аудитор']];
  function authHeaders(extra) {
    const headers = Object.assign({}, extra || {});
    if (authToken) headers.Authorization = 'Bearer ' + authToken;
    return headers;
  }
  function storeAuthToken(token) {
    authToken = token || '';
    window.__preopAuthToken = authToken;
    try { if (authToken) sessionStorage.setItem(TOKEN_KEY, authToken); else sessionStorage.removeItem(TOKEN_KEY); } catch (ignored) {}
  }
  async function openAuthenticatedPage(url) {
    try {
      const response = await fetch(url, {headers: authHeaders(), cache: 'no-store'});
      if (!response.ok) return false;
      const html = await response.text();
      if (!html.includes('id="logout"')) return false;
      document.open(); document.write(html); document.close();
      return true;
    } catch (ignored) { return false; }
  }
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;'
    }[ch]));
  }
  function formatDate(value) {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    return date.toLocaleString('ru-RU', {day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'});
  }
  function setMsg(id, text, kind) {
    const el = $(id);
    el.textContent = text || '';
    el.className = 'status' + (kind ? ' ' + kind : '');
  }
  async function api(url, options) {
    const opts = Object.assign({headers: authHeaders({'Accept':'application/json'})}, options || {});
    if (opts.body && typeof opts.body !== 'string') {
      opts.headers = Object.assign({}, opts.headers, {'Content-Type':'application/json'});
      opts.body = JSON.stringify(opts.body);
    }
    const response = await fetch(url, opts);
    if (response.status === 401) { window.location.assign('/'); throw new Error('Сессия завершена'); }
    let data = {};
    try { data = await response.json(); } catch (ignored) {}
    if (!response.ok || !data.success) throw new Error(data.error || ('Ошибка сервера (HTTP ' + response.status + ')'));
    return data;
  }
  async function loadUsers() {
    const data = await api('/api/admin/users');
    if (Array.isArray(data.roles) && data.roles.length) roles = data.roles.map(r => [r.value, r.label]);
    const body = $('usersBody');
    body.innerHTML = '';
    for (const user of data.users || []) {
      const roleOptions = roles.map(r => '<option value="' + esc(r[0]) + '"' + (r[0] === user.role ? ' selected' : '') + '>' + esc(r[1]) + '</option>').join('');
      const tr = document.createElement('tr');
      tr.innerHTML =
        '<td><strong>' + esc(user.username) + '</strong><div class="muted">с ' + esc(formatDate(user.created_at)) + '</div></td>' +
        '<td>' + esc(user.display_name || '—') + '</td>' +
        '<td><select data-role-select="' + esc(user.username) + '">' + roleOptions + '</select> <button type="button" class="secondary small" data-action="role" data-username="' + esc(user.username) + '">Сохранить</button></td>' +
        '<td><span class="badge ' + (user.active ? 'on' : 'off') + '">' + (user.active ? 'Активен' : 'Заблокирован') + '</span></td>' +
        '<td>' + esc(formatDate(user.last_login_at)) + '</td>' +
        '<td><div class="actions">' +
          '<button type="button" class="secondary small ' + (user.active ? 'danger' : '') + '" data-action="status" data-active="' + (user.active ? '0' : '1') + '" data-username="' + esc(user.username) + '">' + (user.active ? 'Заблокировать' : 'Разблокировать') + '</button>' +
          '<button type="button" class="secondary small" data-action="password" data-username="' + esc(user.username) + '">Сбросить пароль</button>' +
        '</div></td>';
      body.appendChild(tr);
    }
    setMsg('usersMsg', 'Пользователей: ' + (data.users || []).length);
  }
  async function loadAudit() {
    const data = await api('/api/admin/audit?limit=100');
    const body = $('auditBody');
    body.innerHTML = '';
    for (const item of data.items || []) {
      const tr = document.createElement('tr');
      const details = item.details && Object.keys(item.details).length ? JSON.stringify(item.details) : '';
      tr.innerHTML = '<td>' + esc(formatDate(item.created_at)) + '</td><td>' + esc(item.actor || '—') + '</td><td>' + esc(item.action) + '</td><td>' + esc(item.target || '—') + '</td><td class="audit-details">' + esc(details) + '</td>';
      body.appendChild(tr);
    }
    setMsg('auditMsg', 'Записей: ' + (data.total == null ? (data.items || []).length : data.total));
  }
  async function refresh() {
    setMsg('usersMsg', 'Загрузка…');
    setMsg('auditMsg', 'Загрузка…');
    try {
      await Promise.all([loadUsers(), loadAudit()]);
    } catch (error) {
      setMsg('usersMsg', 'Ошибка: ' + error.message, 'err');
      setMsg('auditMsg', '', '');
    }
  }
  $('createUserForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    setMsg('createMsg', '');
    const body = {username: $('newUsername').value.trim(), display_name: $('newDisplay').value.trim(), role: $('newRole').value, password: $('newPassword').value};
    try {
      await api('/api/admin/users', {method:'POST', body});
      $('newPassword').value = '';
      $('createUserForm').reset();
      setMsg('createMsg', 'Пользователь создан', 'ok');
      await refresh();
    } catch (error) { setMsg('createMsg', 'Ошибка: ' + error.message, 'err'); }
  });
  $('usersBody').addEventListener('click', async (event) => {
    const button = event.target.closest('button[data-action]');
    if (!button) return;
    const username = button.dataset.username;
    const action = button.dataset.action;
    try {
      if (action === 'role') {
        const select = $('usersBody').querySelector('select[data-role-select="' + CSS.escape(username) + '"]');
        if (!select) return;
        await api('/api/admin/users/role', {method:'POST', body:{username, role: select.value}});
        setMsg('usersMsg', 'Роль пользователя ' + username + ' обновлена', 'ok');
      } else if (action === 'status') {
        await api('/api/admin/users/status', {method:'POST', body:{username, active: button.dataset.active === '1'}});
        setMsg('usersMsg', 'Статус пользователя ' + username + ' обновлён', 'ok');
      } else if (action === 'password') {
        const password = window.prompt('Новый пароль для ' + username + ' (не менее 12 символов, три класса символов):');
        if (!password) return;
        await api('/api/admin/users/password', {method:'POST', body:{username, new_password: password}});
        setMsg('usersMsg', 'Пароль пользователя ' + username + ' изменён; прежние сессии завершены', 'ok');
      }
      await refresh();
    } catch (error) { setMsg('usersMsg', 'Ошибка: ' + error.message, 'err'); }
  });
  $('refreshAll').onclick = () => refresh();
  $('accountBack').onclick = async (event) => {
    event.preventDefault();
    if (!(await openAuthenticatedPage('/account'))) window.location.assign('/');
  };
  $('homeLink').onclick = async (event) => {
    event.preventDefault();
    if (!(await openAuthenticatedPage('/'))) window.location.assign('/');
  };
  $('logout').onclick = async () => {
    $('logout').disabled = true;
    try { await fetch('/api/logout', {method:'POST', headers: authHeaders()}); } finally { storeAuthToken(''); window.location.assign('/'); }
  };
  refresh();
})();
</script>
</body></html>"""

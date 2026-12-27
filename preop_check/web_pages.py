# -*- coding: utf-8 -*-
"""HTML-страницы регистрации и личного кабинета (без внешних ресурсов)."""

BASE_CSS = """
*{box-sizing:border-box}
body{margin:0;min-height:100vh;font-family:-apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#0b2b3d;background:#eef2f8}
a{color:#1e4fa3}
.center{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px}
.card{width:100%;max-width:460px;background:#fff;border-radius:20px;padding:32px;box-shadow:0 18px 50px rgba(15,23,42,.12)}
.brand{font-size:13px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:#2a5298;margin-bottom:18px}
h1{font-size:26px;line-height:1.2;margin:0 0 10px}
.lead{font-size:14px;line-height:1.5;color:#5a6e85;margin:0 0 22px}
label{display:block;font-size:13px;font-weight:600;margin:14px 0 6px}
input{width:100%;padding:11px 12px;border:1px solid #cbd5e1;border-radius:10px;font-size:15px;outline:none}
input:focus{border-color:#2a5298;box-shadow:0 0 0 3px rgba(42,82,152,.15)}
.hint{font-size:12px;color:#5a6e85;margin-top:5px}
button.primary{width:100%;margin-top:20px;padding:12px 16px;border:0;border-radius:10px;background:linear-gradient(135deg,#1e3c72,#2a5298);color:#fff;font-size:15px;font-weight:600;cursor:pointer}
button.primary:disabled{opacity:.55;cursor:wait}
.secondary{padding:7px 12px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;color:#0b2b3d;cursor:pointer;font-size:13px}
.secondary:hover{background:#f1f5f9}
.msg{min-height:20px;margin-top:14px;color:#b42318;font-size:13px;line-height:1.4}
.alt{margin:18px 0 0;font-size:13px;color:#5a6e85}
.note{margin:20px 0 0;font-size:12px;line-height:1.5;color:#5a6e85}
"""

REGISTER_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Регистрация — ПреОпКонтроль</title>
<style>""" + BASE_CSS + """</style></head><body>
<div class="center"><main class="card">
  <div class="brand">ПреОпКонтроль</div>
  <h1>Регистрация</h1>
  <p class="lead">Создайте учётную запись сотрудника. Логин и имя будут видны только в вашем личном кабинете и в интерфейсе приложения.</p>
  <form id="registerForm" novalidate>
    <label for="username">Логин</label>
    <input id="username" name="username" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" minlength="3" maxlength="32" required>
    <div class="hint">3–32 символа: латинские буквы в нижнем регистре, цифры, точка, дефис или подчёркивание.</div>
    <label for="display_name">Имя для отображения</label>
    <input id="display_name" name="display_name" type="text" autocomplete="name" maxlength="100" placeholder="Например: Иванов И. И.">
    <label for="password">Пароль</label>
    <input id="password" name="password" type="password" autocomplete="new-password" required>
    <div class="hint">Не менее 12 символов; желательно сочетать буквы разного регистра, цифры и спецсимволы.</div>
    <label for="password2">Повторите пароль</label>
    <input id="password2" name="password2" type="password" autocomplete="new-password" required>
    <button type="submit" class="primary" id="registerBtn">Зарегистрироваться</button>
    <div id="registerMsg" class="msg" role="alert"></div>
  </form>
  <p class="alt">Уже есть аккаунт? <a href="/">Войти</a></p>
  <p class="note">MVP. Сервис не заменяет консультацию врача. Не используйте общий пароль для нескольких сотрудников. В логине и имени не указывайте данные пациентов.</p>
</main></div>
<script>
(() => {
  const form = document.getElementById('registerForm');
  const username = document.getElementById('username');
  const displayName = document.getElementById('display_name');
  const password = document.getElementById('password');
  const password2 = document.getElementById('password2');
  const btn = document.getElementById('registerBtn');
  const msg = document.getElementById('registerMsg');
  const TOKEN_KEY = 'preop_session_token';
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    msg.textContent = '';
    const user = username.value.trim().toLowerCase();
    if (!user || !password.value) {
      msg.textContent = 'Заполните обязательные поля';
      return;
    }
    if (password.value !== password2.value) {
      msg.textContent = 'Пароли не совпадают';
      password2.value = '';
      password2.focus();
      return;
    }
    btn.disabled = true;
    try {
      const response = await fetch('/api/register', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({username: user, display_name: displayName.value.trim(), password: password.value})
      });
      let data = {};
      try { data = await response.json(); } catch (ignored) {}
      if (!response.ok || !data.success) {
        if (response.status === 429) throw new Error('Слишком много попыток регистрации. Повторите через минуту.');
        throw new Error(data.error || 'Не удалось зарегистрироваться');
      }
      if (data.token) {
        window.__preopAuthToken = data.token;
        try { sessionStorage.setItem(TOKEN_KEY, data.token); } catch (ignored) {}
        // Если сторонние cookie заблокированы в iframe, сразу открываем
        // кабинет по Authorization-заголовку без перезагрузки.
        const accountResponse = await fetch('/account', {
          headers: {Authorization: 'Bearer ' + data.token}, cache: 'no-store'
        });
        if (accountResponse.ok) {
          const html = await accountResponse.text();
          if (html.includes('id="logout"')) {
            document.open(); document.write(html); document.close();
            return;
          }
        }
      }
      window.location.assign('/account');
    } catch (error) {
      msg.textContent = error.message || 'Не удалось зарегистрироваться';
      password.value = '';
      password2.value = '';
    } finally {
      btn.disabled = false;
    }
  });
})();
</script>
</body></html>"""

ACCOUNT_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Личный кабинет — ПреОпКонтроль</title>
<style>""" + BASE_CSS + """
body{padding:20px}
.wrap{max-width:1100px;margin:0 auto}
.topbar{display:flex;justify-content:flex-end;align-items:center;gap:12px;font-size:13px;color:#5a6e85;margin-bottom:14px;flex-wrap:wrap}
.topbar .back{margin-right:auto;text-decoration:none;font-weight:600}
#logout{padding:6px 12px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;color:#0b2b3d;cursor:pointer;font-size:13px}
h1{font-size:24px;margin:0 0 4px}
.sub{color:#5a6e85;font-size:13px;margin:0 0 16px;line-height:1.5}
.panel{background:#fff;border-radius:16px;padding:20px;margin-bottom:16px;box-shadow:0 4px 16px rgba(15,23,42,.06)}
.profile{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px}
.profile div{display:flex;flex-direction:column;gap:3px}
.profile span{font-size:12px;color:#5a6e85}
.profile strong{font-size:15px;font-weight:600}
.section-head{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:8px}
h2{font-size:17px;margin:0}
.status{font-size:13px;color:#5a6e85;min-height:20px;margin:4px 0 10px}
.history-item{border:1px solid #e2e8f0;border-radius:12px;padding:14px 16px;margin-top:10px;background:#fbfdff}
.history-top{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;margin-bottom:8px}
.history-date{font-size:13px;color:#5a6e85}
.history-id{font-weight:700;color:#0b2b3d;margin-left:6px}
.badge{display:inline-block;padding:4px 9px;border-radius:999px;font-size:12px;font-weight:600;background:#e8eef8;color:#1e3c72}
.history-fields{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;color:#364c63;margin-bottom:6px}
.files{font-size:12px;color:#5a6e85;word-break:break-word;margin-bottom:10px}
.hidden{display:none}
.password-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
.password-grid label{margin-top:0}
.change-btn{margin-top:14px;padding:10px 16px;border:0;border-radius:10px;background:linear-gradient(135deg,#1e3c72,#2a5298);color:#fff;font-size:14px;font-weight:600;cursor:pointer}
.change-btn:disabled{opacity:.55;cursor:wait}
.password-msg{min-height:20px;margin-top:12px;font-size:13px;line-height:1.4;color:#b42318}
.password-msg.ok{color:#166534}
#reportBody{white-space:pre-wrap;background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;line-height:1.55;max-height:640px;overflow:auto;margin:12px 0 0}
.report-meta{font-size:13px;color:#5a6e85;margin-top:6px}
.export-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:12px;font-size:13px;color:#5a6e85}
.export-row .secondary:disabled{opacity:.5;cursor:wait}
</style></head><body>
<div class="wrap">
  <div class="topbar">
    <a class="back" href="/">← К проверке обследования</a>
    __ADMIN_NAV__
    <span>Вы вошли как <strong>__DISPLAY_NAME__</strong> (<span>@__USERNAME__</span>)</span>
    <button type="button" id="logout">Выйти</button>
  </div>
  <h1>Личный кабинет</h1>
  <p class="sub">История ваших запросов и сформированные отчёты. Другие пользователи не видят вашу историю.</p>
  <section class="panel profile">
    <div><span>Логин</span><strong>@__USERNAME__</strong></div>
    <div><span>Имя</span><strong>__DISPLAY_NAME__</strong></div>
    <div><span>Роль</span><strong>__ROLE_LABEL__</strong></div>
    <div><span>Дата регистрации</span><strong><time data-utc="__CREATED_AT__">__CREATED_AT__</time></strong></div>
  </section>
  <section class="panel">
    <div class="section-head"><h2>Смена пароля</h2></div>
    <p class="sub" style="margin-bottom:14px">После смены пароля текущая сессия сохранится, а остальные сессии этого пользователя завершатся.</p>
    <form id="passwordForm" novalidate>
      <div class="password-grid">
        <div><label for="current_password">Текущий пароль</label><input id="current_password" name="current_password" type="password" autocomplete="current-password" required></div>
        <div><label for="new_password">Новый пароль</label><input id="new_password" name="new_password" type="password" autocomplete="new-password" required></div>
        <div><label for="new_password2">Повторите новый пароль</label><input id="new_password2" name="new_password2" type="password" autocomplete="new-password" required></div>
      </div>
      <p class="hint">Не менее 12 символов, минимум три типа символов (буквы разного регистра, цифры, спецсимволы). Пароль не должен содержать логин и совпадать с текущим.</p>
      <button type="submit" class="change-btn" id="changePasswordBtn">Сменить пароль</button>
      <div id="passwordMsg" class="password-msg" role="status"></div>
    </form>
  </section>
  <section class="panel">
    <div class="section-head"><h2>История запросов</h2><button type="button" class="secondary" id="refreshHistory">Обновить</button></div>
    <div class="status" id="historyMsg">Загрузка…</div>
    <div id="historyList"></div>
  </section>
  <section class="panel hidden" id="reportPanel">
    <div class="section-head"><h2 id="reportTitle">Отчёт</h2></div>
    <div class="report-meta" id="reportMeta"></div>
    <div class="export-row"><span>Скачать отчёт:</span>
      <button type="button" class="secondary export-report-btn" data-export-format="pdf">PDF</button>
      <button type="button" class="secondary export-report-btn" data-export-format="csv">CSV</button>
      <button type="button" class="secondary export-report-btn" data-export-format="xls">XLS</button>
      <button type="button" class="secondary export-report-btn" data-export-format="docx">Word</button>
      <button type="button" class="secondary" id="downloadReport">Markdown (.md)</button>
    </div>
    <pre id="reportBody"></pre>
  </section>
</div>
<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const TOKEN_KEY = 'preop_session_token';
  let authToken = window.__preopAuthToken || '';
  try { if (!authToken) authToken = sessionStorage.getItem(TOKEN_KEY) || ''; } catch (ignored) {}
  window.__preopAuthToken = authToken;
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
  let currentReport = '';
  let currentReportId = null;
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;'
    }[ch]));
  }
  function formatDate(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value || '—';
    return date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
  }
  function formatUtcElements(root) {
    root.querySelectorAll('time[data-utc]').forEach((el) => { el.textContent = formatDate(el.dataset.utc); });
  }
  function badgeClass(status) {
    const value = String(status || '').toUpperCase();
    if (value.includes('ОТЧЕТ ГОТОВ')) return 'badge ok';
    if (value.includes('НЕПОЛНОЕ')) return 'badge warn';
    return 'badge';
  }
  const canReadAll = __CAN_READ_ALL__;
  async function loadHistory() {
    $('historyMsg').textContent = 'Загрузка…';
    const response = await fetch('/api/history' + (canReadAll ? '?scope=all' : ''), {headers: authHeaders({'Accept': 'application/json'})});
    if (response.status === 401) { window.location.assign('/'); return; }
    const data = await response.json();
    if (!response.ok || !data.success) throw new Error(data.error || 'Не удалось загрузить историю');
    renderHistory(data.items || []);
  }
  function renderHistory(items) {
    const box = $('historyList');
    box.innerHTML = '';
    if (!items.length) {
      $('historyMsg').textContent = 'Запросов пока нет. Вернитесь в приложение, чтобы выполнить первую проверку.';
      return;
    }
    $('historyMsg').textContent = 'Найдено запросов: ' + items.length;
    for (const item of items) {
      const files = (item.files || []).map((file) => esc(file.name)).join(', ') || '—';
      const card = document.createElement('article');
      card.className = 'history-item';
      card.innerHTML =
        '<div class="history-top">' +
          '<div class="history-date"><time data-utc="' + esc(item.created_at) + '">' + esc(formatDate(item.created_at)) + '</time><span class="history-id">№' + esc(item.id) + '</span></div>' +
          '<span class="' + badgeClass(item.status) + '">' + esc(item.status || '—') + '</span>' +
        '</div>' +
        '<div class="history-fields">' +
          (canReadAll ? '<span><b>Пользователь:</b> ' + esc(item.username || '—') + '</span>' : '') +
          '<span><b>Направление:</b> ' + esc(item.direction || '—') + '</span>' +
          '<span><b>Операция:</b> ' + esc(item.operation || '—') + '</span>' +
                '<span><b>Дата аудита:</b> ' + esc(item.surgery_date || '—') + '</span>' +
        '</div>' +
        '<div class="files">Файлы (' + esc(item.file_count) + '): ' + files + '</div>' +
        '<button type="button" class="secondary" data-report-id="' + esc(item.id) + '">Открыть отчёт</button>';
      box.appendChild(card);
    }
  }
  async function openReport(id) {
    const response = await fetch('/api/history/' + encodeURIComponent(id), {headers: authHeaders({'Accept': 'application/json'})});
    if (response.status === 401) { window.location.assign('/'); return; }
    const data = await response.json();
    if (!response.ok || !data.success) throw new Error(data.error || 'Отчёт не найден');
    currentReport = (data.result && data.result.report_markdown) || '';
    currentReportId = data.id;
    $('reportTitle').textContent = 'Отчёт №' + data.id + ' от ' + formatDate(data.created_at);
    $('reportMeta').textContent = 'Файлов: ' + data.file_count + ' · ' + (data.operation || 'операция не указана') + ' · ' + (data.status || '');
    $('reportBody').textContent = currentReport || 'Текст отчёта отсутствует';
    $('reportPanel').classList.remove('hidden');
    $('reportPanel').scrollIntoView({behavior: 'smooth', block: 'start'});
  }
  $('historyList').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-report-id]');
    if (!button) return;
    openReport(button.dataset.reportId).catch((error) => { $('historyMsg').textContent = 'Ошибка: ' + error.message; });
  });
  $('refreshHistory').onclick = () => loadHistory().catch((error) => { $('historyMsg').textContent = 'Ошибка: ' + error.message; });
  const passwordForm = document.getElementById('passwordForm');
  const passwordMsg = document.getElementById('passwordMsg');
  const changePasswordBtn = document.getElementById('changePasswordBtn');
  passwordForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    passwordMsg.classList.remove('ok');
    passwordMsg.textContent = '';
    const currentPassword = document.getElementById('current_password').value;
    const newPassword = document.getElementById('new_password').value;
    const repeatPassword = document.getElementById('new_password2').value;
    if (!currentPassword || !newPassword || !repeatPassword) {
      passwordMsg.textContent = 'Заполните все поля пароля';
      return;
    }
    if (newPassword !== repeatPassword) {
      passwordMsg.textContent = 'Новые пароли не совпадают';
      document.getElementById('new_password2').value = '';
      return;
    }
    changePasswordBtn.disabled = true;
    try {
      const response = await fetch('/api/account/password', {
        method: 'POST',
        headers: authHeaders({'Content-Type': 'application/json'}),
        body: JSON.stringify({current_password: currentPassword, new_password: newPassword})
      });
      if (response.status === 401) { window.location.assign('/'); return; }
      let data = {};
      try { data = await response.json(); } catch (ignored) {}
      if (!response.ok || !data.success) throw new Error(data.error || 'Не удалось сменить пароль');
      passwordMsg.textContent = data.message || 'Пароль изменён. Остальные сессии завершены.';
      passwordMsg.classList.add('ok');
      passwordForm.reset();
      if (data.token) storeAuthToken(data.token);
    } catch (error) {
      passwordMsg.textContent = error.message || 'Не удалось сменить пароль';
    } finally {
      changePasswordBtn.disabled = false;
    }
  });
  $('downloadReport').onclick = () => {
    if (!currentReport) return;
    const blob = new Blob([currentReport], {type: 'text/markdown;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'preop-report-' + (currentReportId || 'report') + '.md';
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  document.querySelectorAll('.export-report-btn').forEach((button) => {
    button.onclick = async () => {
      if (!currentReportId) return;
      const format = button.dataset.exportFormat;
      const original = button.textContent;
      button.disabled = true;
      button.textContent = '…';
      try {
        const response = await fetch('/api/history/' + encodeURIComponent(currentReportId) + '/export/' + encodeURIComponent(format), {headers: authHeaders()});
        if (response.status === 401) { window.location.assign('/'); return; }
        if (!response.ok) {
          let data = {};
          try { data = await response.json(); } catch (ignored) {}
          throw new Error(data.error || 'Не удалось скачать файл');
        }
        const blob = await response.blob();
        let filename = 'preop-report-' + currentReportId + '.' + format;
        const disposition = response.headers.get('Content-Disposition') || '';
        const match = disposition.match(/filename="?([^";]+)"?/i);
        if (match) filename = match[1];
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (error) {
        $('reportMeta').textContent = 'Ошибка экспорта: ' + error.message;
      } finally {
        button.disabled = false;
        button.textContent = original;
      }
    };
  });
  $('logout').onclick = async () => {
    $('logout').disabled = true;
    try { await fetch('/api/logout', {method: 'POST', headers: authHeaders()}); } finally { storeAuthToken(''); window.location.assign('/'); }
  };
  const back = document.querySelector('a.back');
  if (back) back.onclick = async (event) => {
    event.preventDefault();
    if (!(await openAuthenticatedPage('/'))) window.location.assign('/');
  };
  const adminLink = document.getElementById('adminLink');
  if (adminLink) adminLink.onclick = async (event) => {
    event.preventDefault();
    if (!(await openAuthenticatedPage('/admin'))) window.location.assign('/');
  };
  formatUtcElements(document);
  loadHistory().catch((error) => { $('historyMsg').textContent = 'Ошибка: ' + error.message; });
})();
</script>
</body></html>"""

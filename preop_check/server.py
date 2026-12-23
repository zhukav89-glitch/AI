# -*- coding: utf-8 -*-
"""Локальный веб-сервер «ПреОпКонтроль». Закрытый контур: без CDN и внешних скриптов."""
import html as html_lib
import json

from version import VERSION, install_check
import logging
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")

import auth as authlib                           # noqa: E402
from exporters import export_report              # noqa: E402
import history as history_store                  # noqa: E402
from orchestrator import Orchestrator            # noqa: E402
from settings import Settings                    # noqa: E402
from web_pages import ACCOUNT_HTML, REGISTER_HTML  # noqa: E402

MAX_ANALYZE_BODY_BYTES = 64 * 1024 * 1024

settings = Settings.from_env()
orchestrator = Orchestrator(settings)

DIRECTIONS = ["хирургия", "урология", "гинекология", "пластика"]
COMORB_KEYS = [
    ("сд", "Сахарный диабет"), ("ибс", "ИБС/АГ/ХСН"), ("аритмия", "Аритмии"),
    ("хобл", "ХОБЛ/астма"), ("язва", "Язвенная болезнь ЖКТ"),
    ("щитовидка", "Щитовидная железа"), ("анемия", "Анемия"),
    ("тромбозы", "Тромбозы/варикоз"), ("неврология", "Неврология (ОНМК/эпилепсия)"),
]

HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ПреОпКонтроль — проверка предоперационного обследования</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"Segoe UI",Roboto,Arial,sans-serif;background:#eef2f8;color:#0b2b3d;padding:20px}
.wrap{max-width:1200px;margin:0 auto}
h1{font-size:22px;margin-bottom:4px} .sub{color:#5a6e85;font-size:13px;margin-bottom:16px}
.panel{background:#fff;border-radius:16px;padding:20px;margin-bottom:16px;box-shadow:0 4px 16px rgba(15,23,42,.06)}
label{font-size:13px;font-weight:600;display:block;margin:10px 0 4px}
input,select{width:100%;padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px;font-size:14px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.drop{border:2px dashed #94a3b8;border-radius:12px;padding:24px;text-align:center;cursor:pointer;background:#f8fafc;margin-top:8px}
.drop.hover{background:#e0eaff}
ul.files{list-style:none;margin-top:8px} ul.files li{background:#f1f5f9;border-radius:8px;padding:6px 10px;margin-top:4px;font-size:13px;display:flex;justify-content:space-between}
button.primary{margin-top:16px;width:100%;padding:12px;border:none;border-radius:10px;background:linear-gradient(135deg,#1e3c72,#2a5298);color:#fff;font-size:15px;cursor:pointer}
button.primary:disabled{opacity:.5}
.status{margin-top:12px;font-size:13px;color:#5a6e85;min-height:18px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px}
.chip{padding:5px 10px;border:1px solid #cbd5e1;border-radius:999px;font-size:12px;cursor:pointer;background:#fff}
.chip.on{background:#1e3c72;color:#fff;border-color:#1e3c72}
table{width:100%;border-collapse:collapse;font-size:12px;margin-top:8px}
th{background:#1e3c72;color:#fff;padding:6px 8px;text-align:left;position:sticky;top:0}
td{border-bottom:1px solid #e2e8f0;padding:5px 8px;vertical-align:top}
.tbl-wrap{overflow-x:auto;max-height:70vh;overflow-y:auto;border:1px solid #e2e8f0;border-radius:8px}
pre{white-space:pre-wrap;font-family:inherit}
.hidden{display:none}
.tabs{display:flex;gap:8px;margin-bottom:12px}
.tab{padding:6px 14px;border:1px solid #cbd5e1;border-radius:999px;cursor:pointer;font-size:13px;background:#fff}
.tab.on{background:#1e3c72;color:#fff;border-color:#1e3c72}
.note{font-size:12px;color:#5a6e85;margin-top:10px}
.userbar{display:flex;justify-content:flex-end;align-items:center;gap:10px;margin-bottom:10px;font-size:13px;color:#5a6e85}
.userbar strong{color:#0b2b3d}
.userbar .userlink{color:#1e4fa3;text-decoration:none;font-weight:600}
.userbar .userlink:hover{text-decoration:underline}
#logout{padding:6px 12px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;color:#0b2b3d;cursor:pointer;font-size:13px}
#logout:hover{background:#f1f5f9}
.export-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:14px;font-size:13px;color:#5a6e85}
.export-btn{padding:7px 12px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;color:#0b2b3d;cursor:pointer;font-size:13px}
.export-btn:hover{background:#f1f5f9}
.export-btn:disabled{opacity:.45;cursor:default}
</style></head><body><div class="wrap">
<div class="userbar"><span>Вы вошли как <strong>__PREOP_USER__</strong></span><a class="userlink" id="accountLink" href="/account">Личный кабинет</a><button type="button" id="logout">Выйти</button></div>
<h1>ПреОпКонтроль</h1>
<div class="sub">Проверка предоперационного обследования по приказу №41-ОД. Внутренний контур, данные не покидают сервер. Итоговое заключение выносит врач.</div>

<div class="panel">
<div class="grid">
 <div><label>Дата операции</label><input id="surgeryDate" type="date"></div>
 <div><label>Направление</label><select id="direction">
   <option value="">— не указано —</option>""" + "".join(
    f'<option>{d}</option>' for d in DIRECTIONS) + """</select></div>
 <div><label>Операция (текст)</label><input id="operation" placeholder="например: ТУР простаты"></div>
 <div><label>Анестезия</label><input id="anesthesia" placeholder="например: эндотрахеальный наркоз"></div>
</div>
<label>Сопутствующие патологии (учитываются отдельными строками приказа)</label>
<div class="chips" id="comorbs">""" + "".join(
    f'<div class="chip" data-key="{k}">{t}</div>' for k, t in COMORB_KEYS) + """</div>
</div>

<div class="panel">
<label>Документы пациента (PDF, JPG, PNG — до 20 МБ)</label>
<div class="drop" id="drop">Перетащите файлы или нажмите для выбора</div>
<input id="fileInput" type="file" multiple accept=".pdf,.jpg,.jpeg,.png" class="hidden">
<ul class="files" id="fileList"></ul>
<button class="primary" id="run">Проверить обследование</button>
<div class="status" id="status"></div>
</div>

<div class="panel hidden" id="resultPanel">
<div class="tabs"><div class="tab on" data-tab="table">Таблица</div><div class="tab" data-tab="summary">Отчет (текст)</div><div class="tab" data-tab="json">JSON</div></div>
<div class="tbl-wrap hidden" id="tab-table"></div>
<pre class="hidden" id="tab-summary"></pre>
<pre class="hidden" id="tab-json"></pre>
<div class="export-row"><span>Скачать отчёт:</span>
  <button type="button" class="export-btn" data-export-format="pdf" disabled>PDF</button>
  <button type="button" class="export-btn" data-export-format="csv" disabled>CSV</button>
  <button type="button" class="export-btn" data-export-format="xls" disabled>XLS</button>
  <button type="button" class="export-btn" data-export-format="docx" disabled>Word</button>
</div>
<div class="note">Отчет вспомогательный. «Не найдено» = не найдено в загруженных документах. Решение принимает врач.</div>
</div>
</div></body>
<script>
(() => {
let files=[];let comorbs=new Set();let historyId=null;
// Резервная авторизация для браузеров, блокирующих сторонние cookie в iframe.
let authToken=window.__preopAuthToken||'';
try{if(!authToken)authToken=sessionStorage.getItem('preop_session_token')||''}catch(ignored){}
window.__preopAuthToken=authToken;
function authHeaders(extra){const h=Object.assign({},extra||{});if(authToken)h.Authorization='Bearer '+authToken;return h}
function storeAuthToken(token){authToken=token||'';window.__preopAuthToken=authToken;try{if(authToken)sessionStorage.setItem('preop_session_token',authToken);else sessionStorage.removeItem('preop_session_token')}catch(ignored){}}
async function openAuthenticatedPage(url){
  try{const response=await fetch(url,{headers:authHeaders(),cache:'no-store'});if(!response.ok)return false;
    const html=await response.text();if(!html.includes('id="logout"'))return false;
    document.open();document.write(html);document.close();return true;
  }catch(ignored){return false}
}
const $=id=>document.getElementById(id);
function renderFiles(){$('fileList').innerHTML=files.map((f,i)=>`<li><span>${esc(f.name)} (${f.size<1048576?(f.size/1024).toFixed(0)+' КБ':(f.size/1048576).toFixed(1)+' МБ'})</span><span data-i="${i}" class="rm" style="cursor:pointer;color:#b91c1c">✕</span></li>`).join('');}
$('fileInput').onchange=e=>{files.push(...e.target.files);renderFiles()};
const drop=$('drop');
drop.onclick=()=>$('fileInput').click();
drop.ondragover=e=>{e.preventDefault();drop.classList.add('hover')};
drop.ondragleave=()=>drop.classList.remove('hover');
drop.ondrop=e=>{e.preventDefault();drop.classList.remove('hover');files.push(...e.dataTransfer.files);renderFiles()};
$('fileList').onclick=e=>{if(e.target.classList.contains('rm')){files.splice(+e.target.dataset.i,1);renderFiles()}};
$('comorbs').onclick=e=>{if(e.target.classList.contains('chip')){const k=e.target.dataset.key;if(comorbs.has(k)){comorbs.delete(k);e.target.classList.remove('on')}else{comorbs.add(k);e.target.classList.add('on')}}};
document.querySelectorAll('.tab').forEach(t=>t.onclick=()=>{document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));t.classList.add('on');['table','summary','json'].forEach(n=>$('tab-'+n).classList.add('hidden'));$('tab-'+t.dataset.tab).classList.remove('hidden')});

function esc(s){const d=document.createElement('div');d.textContent=s==null?'—':String(s);return d.innerHTML}
function mdTable(md){
  const lines=md.split('\\n').filter(l=>l.trim());
  const rows=lines.filter(l=>l.startsWith('|'));
  if(!rows.length)return '<pre>'+esc(md)+'</pre>';
  let html='<table>';
  rows.forEach((r,i)=>{const cells=r.split('|').slice(1,-1);
    if(i===1&&/^[-: ]+$/.test(rows[i].replace(/\\|/g,'')))return;
    html+='<tr>'+cells.map(c=>(i===0?'<th>':'<td>')+esc(c.trim())+(i===0?'</th>':'</td>')).join('')+'</tr>';});
  return html+'</table>';
}

// Дата операции по умолчанию — текущая системная дата (можно изменить вручную)
(function(){const t=new Date();const p=n=>String(n).padStart(2,'0');
  if(!$('surgeryDate').value)$('surgeryDate').value=t.getFullYear()+'-'+p(t.getMonth()+1)+'-'+p(t.getDate());})();

$('run').onclick=async()=>{
  if(!files.length){alert('Прикрепите документы');return}
  const startedAt=Date.now();
  const progressText=()=>{const total=Math.floor((Date.now()-startedAt)/1000),m=Math.floor(total/60),s=String(total%60).padStart(2,'0');return 'Идёт обработка документов… прошло '+m+' мин '+s+' сек. Сканы могут обрабатываться несколько минут — не закрывайте вкладку.'};
  historyId=null;document.querySelectorAll('.export-btn').forEach(btn=>{btn.disabled=true});
  $('run').disabled=true;$('status').textContent=progressText();
  const timer=setInterval(()=>{$('status').textContent=progressText()},1000);
  try{
    const payload={action:'analyze',direction:$('direction').value,operation:$('operation').value,
      anesthesia:$('anesthesia').value,surgery_date:$('surgeryDate').value,
      comorbidities:[...comorbs],files:[]};
    for(const f of files){const b64=await new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>res(r.result.split(',')[1]);r.onerror=rej;r.readAsDataURL(f)});
      payload.files.push({name:f.name,type:f.type||'application/octet-stream',size:f.size,content:b64});}
    const r=await fetch(window.location.origin+'/api/analyze',{method:'POST',headers:authHeaders({'Content-Type':'application/json'}),body:JSON.stringify(payload)});
    const raw=await r.text();let j={};try{j=JSON.parse(raw)}catch(ignored){}
    if(!r.ok||!j.success){
      if(r.status===504)throw new Error('Сервер не дождался окончания обработки. Загляните в личный кабинет позже или повторите запрос.');
      throw new Error(j.error||('Ошибка сервера (HTTP '+r.status+')'));
    }
    $('resultPanel').classList.remove('hidden');
    const summary=j.report_markdown||'';
    const tblStart=summary.indexOf('| №'),tblEnd=summary.indexOf('## В.');
    $('tab-table').innerHTML=mdTable(tblStart>=0?summary.slice(tblStart,tblEnd>0?tblEnd:undefined):summary);
    $('tab-summary').textContent=summary;
    $('tab-json').textContent=JSON.stringify(j.audit||j,null,2);
    const activeTab=(document.querySelector('.tab.on')||{dataset:{tab:'table'}}).dataset.tab;
    ['table','summary','json'].forEach(n=>$('tab-'+n).classList.toggle('hidden',n!==activeTab));
    $('status').textContent='Готово. Документов: '+(j.docs||[]).length;
    historyId=Number.isInteger(j.history_id)?j.history_id:null;
    document.querySelectorAll('.export-btn').forEach(btn=>{btn.disabled=!historyId});
  }catch(e){$('status').textContent='Ошибка: '+e.message}
  finally{clearInterval(timer);$('run').disabled=false;}
};
async function downloadExport(format,button){
  if(!historyId)return;
  const original=button.textContent;button.disabled=true;button.textContent='…';
  try{
    const r=await fetch(window.location.origin+'/api/history/'+historyId+'/export/'+format,{headers:authHeaders()});
    if(r.status===401){window.location.reload();return}
    if(!r.ok){let d={};try{d=await r.json()}catch(ignored){}throw new Error(d.error||'Не удалось скачать файл')}
    const blob=await r.blob();
    let filename='preop-report-'+historyId+'.'+format;
    const disp=r.headers.get('Content-Disposition')||'';const m=disp.match(/filename="?([^";]+)"?/i);if(m)filename=m[1];
    const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=filename;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }catch(e){$('status').textContent='Ошибка экспорта: '+e.message}
  finally{button.disabled=false;button.textContent=original}
}
document.querySelectorAll('.export-btn').forEach(btn=>{btn.onclick=()=>downloadExport(btn.dataset.exportFormat,btn)});
$('accountLink').onclick=async(e)=>{e.preventDefault();if(!(await openAuthenticatedPage('/account')))window.location.reload()};
$('logout').onclick=async()=>{ $('logout').disabled=true; try{ await fetch(window.location.origin+'/api/logout',{method:'POST',headers:authHeaders()}); } finally { storeAuthToken('');window.location.reload(); } };
})();
</script></html>"""

LOGIN_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Вход — ПреОпКонтроль</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;font-family:-apple-system,"Segoe UI",Roboto,Arial,sans-serif;background:radial-gradient(circle at top,#e8efff 0,#eef2f8 45%,#edf2f7 100%);color:#0b2b3d}
.card{width:100%;max-width:440px;background:#fff;border-radius:20px;padding:32px;box-shadow:0 18px 50px rgba(15,23,42,.12)}
.brand{font-size:13px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:#2a5298;margin-bottom:18px}
h1{font-size:26px;line-height:1.2;margin:0 0 10px}
.lead{font-size:14px;line-height:1.5;color:#5a6e85;margin:0 0 22px}
label{display:block;font-size:13px;font-weight:600;margin:14px 0 6px}
input{width:100%;padding:11px 12px;border:1px solid #cbd5e1;border-radius:10px;font-size:15px;outline:none}
input:focus{border-color:#2a5298;box-shadow:0 0 0 3px rgba(42,82,152,.15)}
button{width:100%;margin-top:20px;padding:12px 16px;border:0;border-radius:10px;background:linear-gradient(135deg,#1e3c72,#2a5298);color:#fff;font-size:15px;font-weight:600;cursor:pointer}
button:disabled{opacity:.55;cursor:wait}
.msg{min-height:20px;margin-top:14px;color:#b42318;font-size:13px;line-height:1.4}
.alt{margin:18px 0 0;font-size:13px;color:#5a6e85}
.alt a{color:#1e4fa3;font-weight:600}
.note{margin:20px 0 0;font-size:12px;line-height:1.5;color:#5a6e85}
</style></head><body>
<main class="card">
  <div class="brand">ПреОпКонтроль</div>
  <h1>Вход в систему</h1>
  <p class="lead">Доступ к проверке предоперационного обследования открыт только авторизованным сотрудникам.</p>
  <form id="loginForm" novalidate>
    <label for="username">Логин</label>
    <input id="username" name="username" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" required>
    <label for="password">Пароль</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required>
    <button type="submit" id="loginBtn">Войти</button>
    <div id="loginMsg" class="msg" role="alert"></div>
  </form>
  <p class="alt">Нет учётной записи? <a href="/register">Зарегистрироваться</a></p>
  <p class="note">MVP. Сервис не заменяет консультацию врача. Не используйте общий пароль для нескольких сотрудников.</p>
</main>
<script>
(() => {
  const form = document.getElementById('loginForm');
  const user = document.getElementById('username');
  const pass = document.getElementById('password');
  const btn = document.getElementById('loginBtn');
  const msg = document.getElementById('loginMsg');
  const TOKEN_KEY = 'preop_session_token';
  function saveAuthToken(token) {
    window.__preopAuthToken = token || '';
    try { if (token) sessionStorage.setItem(TOKEN_KEY, token); else sessionStorage.removeItem(TOKEN_KEY); } catch (ignored) {}
  }
  function savedAuthToken() {
    if (window.__preopAuthToken) return window.__preopAuthToken;
    try { return sessionStorage.getItem(TOKEN_KEY) || ''; } catch (ignored) { return ''; }
  }
  async function showAuthenticatedApp(token) {
    try {
      const response = await fetch('/', {headers: {Authorization: 'Bearer ' + token}, cache: 'no-store'});
      if (!response.ok) return false;
      const html = await response.text();
      if (!html.includes('id="logout"')) return false;
      window.__preopAuthToken = token;
      document.open(); document.write(html); document.close();
      return true;
    } catch (ignored) { return false; }
  }
  async function resumeByBearer() {
    const token = savedAuthToken();
    if (!token) return false;
    if (await showAuthenticatedApp(token)) return true;
    saveAuthToken('');
    return false;
  }
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    msg.textContent = '';
    if (!user.value.trim() || !pass.value) {
      msg.textContent = 'Введите логин и пароль';
      return;
    }
    btn.disabled = true;
    try {
      const response = await fetch('/api/login', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({username: user.value, password: pass.value})
      });
      let data = {};
      try { data = await response.json(); } catch (ignored) {}
      if (!response.ok || !data.success) {
        if (response.status === 429) throw new Error('Слишком много попыток входа. Повторите через минуту.');
        throw new Error(data.error || 'Не удалось выполнить вход');
      }
      if (data.token) {
        saveAuthToken(data.token);
        if (await showAuthenticatedApp(data.token)) return;
      }
      window.location.reload();
    } catch (error) {
      msg.textContent = error.message || 'Не удалось выполнить вход';
      pass.value = '';
      pass.focus();
    } finally {
      btn.disabled = false;
    }
  });
  resumeByBearer();
})();
</script>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str, extra_headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra_headers or []):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict, extra_headers=None):
        self._send(code, json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8", extra_headers)

    def _redirect(self, location: str):
        self._send(302, b"", "text/plain; charset=utf-8", [("Location", location)])

    def _account_html(self, username: str) -> str:
        entry = authlib.get_user(username) or {}
        display_name = str(entry.get("display_name") or username)
        created_at = str(entry.get("created_at") or "")
        replacements = {
            "__DISPLAY_NAME__": html_lib.escape(display_name),
            "__USERNAME__": html_lib.escape(username),
            "__CREATED_AT__": html_lib.escape(created_at),
        }
        pattern = re.compile("|".join(re.escape(key) for key in replacements))
        return pattern.sub(lambda match: replacements[match.group(0)], ACCOUNT_HTML)

    def _current_user(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            cookie = SimpleCookie()
        morsel = cookie.get(authlib.COOKIE_NAME)
        if morsel:
            try:
                username = authlib.verify_session(morsel.value)
                if username:
                    return username
            except Exception:
                logging.exception("session verification error")
        # Резерв для браузеров, блокирующих сторонние cookie в iframe
        # (Яндекс.Браузер/Safari и т.п.): тот же HMAC-токен в Authorization.
        authorization = self.headers.get("Authorization", "")
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
            if token:
                try:
                    return authlib.verify_session(token)
                except Exception:
                    logging.exception("bearer session verification error")
        return None

    def _read_json(self, limit: int):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            self._json(400, {"success": False, "error": "Некорректный Content-Length"})
            return None
        if length <= 0:
            self._json(400, {"success": False, "error": "Пустой запрос"})
            return None
        if length > limit:
            self._json(413, {"success": False, "error": "Слишком большой запрос"})
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"success": False, "error": "Некорректный JSON"})
            return None

    def do_GET(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path in ("/", "/index.html", "/login"):
            username = self._current_user()
            if username:
                if path == "/login":
                    self._redirect("/")
                    return
                page = HTML.replace("__PREOP_USER__", html_lib.escape(username))
            else:
                page = LOGIN_HTML
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/register":
            if self._current_user():
                self._redirect("/account")
                return
            if not authlib.registration_enabled():
                page = (
                    '<!DOCTYPE html><html lang="ru"><head><meta charset="UTF-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
                    '<title>Регистрация отключена — ПреОпКонтроль</title></head><body '
                    'style="font-family:Arial,sans-serif;padding:40px;color:#0b2b3d">'
                    '<h1>Регистрация новых пользователей отключена</h1>'
                    '<p>Обратитесь к администратору сервиса.</p><p><a href="/">Вернуться ко входу</a></p>'
                    '</body></html>'
                )
                self._send(403, page.encode("utf-8"), "text/html; charset=utf-8")
                return
            self._send(200, REGISTER_HTML.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/account":
            username = self._current_user()
            if not username:
                self._redirect("/")
                return
            self._send(200, self._account_html(username).encode("utf-8"),
                       "text/html; charset=utf-8")
        elif path == "/api/history":
            username = self._current_user()
            if not username:
                self._json(401, {"success": False, "error": "Требуется авторизация"})
                return
            try:
                items = history_store.list_requests(username)
            except Exception:
                logging.exception("history list error")
                self._json(500, {"success": False, "error": "Не удалось загрузить историю"})
                return
            self._json(200, {"success": True, "items": items})
        elif path.startswith("/api/history/"):
            username = self._current_user()
            if not username:
                self._json(401, {"success": False, "error": "Требуется авторизация"})
                return
            export_match = re.fullmatch(
                r"/api/history/(\d+)/export/(pdf|csv|xls|docx)", path
            )
            raw_id = export_match.group(1) if export_match else path[len("/api/history/"):]
            if not raw_id.isdigit():
                self._json(404, {"success": False, "error": "Отчёт не найден"})
                return
            try:
                item = history_store.get_request(username, int(raw_id))
            except Exception:
                logging.exception("history read error")
                self._json(500, {"success": False, "error": "Не удалось загрузить отчёт"})
                return
            if item is None:
                self._json(404, {"success": False, "error": "Отчёт не найден"})
                return
            if export_match:
                fmt = export_match.group(2)
                try:
                    data, content_type, extension = export_report(item, fmt)
                except Exception:
                    logging.exception("report export error format=%s id=%s", fmt, raw_id)
                    self._json(500, {"success": False,
                                     "error": "Не удалось сформировать файл"})
                    return
                filename = "preop-report-{}.{}".format(item["id"], extension)
                self._send(
                    200, data, content_type,
                    [("Content-Disposition", 'attachment; filename="{}"'.format(filename))],
                )
                return
            self._json(200, {"success": True, **item})
        elif path == "/api/health":
            import shutil
            tcmd = settings.tesseract_cmd or shutil.which("tesseract")
            # реальный самотест: распознаем тестовую картинку через tesseract
            ocr_test = {"ok": False, "error": ""}
            try:
                from text_extractor import TextExtractor
                te = TextExtractor(settings)
                from PIL import Image, ImageDraw
                import io as _io
                img = Image.new("L", (320, 80), 255)
                try:
                    from PIL import ImageFont
                    font = ImageFont.load_default(size=32)
                except TypeError:
                    font = None
                ImageDraw.Draw(img).text((10, 20), "TEST 12345", fill=0, font=font)
                buf = _io.BytesIO()
                img.save(buf, format="PNG")
                pt = te._image_to_page(1, buf.getvalue())
                if pt and "12345" in (pt.text or ""):
                    ocr_test = {"ok": True, "recognized": pt.text.strip(),
                                "confidence": pt.confidence}
                else:
                    ocr_test = {"ok": False,
                                "error": te._last_ocr_error or "пустой результат"}
            except Exception as e:
                ocr_test = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            self._send(200, json.dumps({
                "success": True, "service": "preop-check",
                "version": VERSION,
                "install_check": install_check(),
                "tesseract_cmd": tcmd,
                "tesseract_available": ocr_test["ok"],
                "ocr_selftest": ocr_test,
                "hint": ("Укажите TESSERACT_CMD в .env и перезапустите сервер"
                         if not tcmd else
                         ("OCR работает" if ocr_test["ok"]
                          else f"OCR НЕ РАБОТАЕТ: {ocr_test['error']}")),
            }, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        else:
            self._json(404, {"success": False, "error": "not found"})

    def do_POST(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path == "/api/login":
            self._handle_login()
            return
        if path == "/api/register":
            self._handle_register()
            return
        if path == "/api/account/password":
            self._handle_change_password()
            return
        if path == "/api/logout":
            self._json(200, {"success": True},
                       [("Set-Cookie", authlib.session_cookie("", max_age=0))])
            return
        if path != "/api/analyze":
            self._json(404, {"success": False, "error": "not found"})
            return
        username = self._current_user()
        if not username:
            self._json(401, {"success": False, "error": "Требуется авторизация"})
            return
        try:
            payload = self._read_json(MAX_ANALYZE_BODY_BYTES)
            if payload is None:
                return
            if not isinstance(payload, dict):
                raise ValueError("Ожидается JSON-объект")
            result = orchestrator.process(
                files=payload.get("files") or [],
                direction=payload.get("direction") or "",
                operation=payload.get("operation") or "",
                anesthesia=payload.get("anesthesia") or "",
                surgery_date_str=payload.get("surgery_date") or "",
                comorbidity_keys=payload.get("comorbidities") or [],
            )
            history_id = None
            try:
                history_id = history_store.add_request(username, {
                    "direction": payload.get("direction") or "",
                    "operation": payload.get("operation") or "",
                    "anesthesia": payload.get("anesthesia") or "",
                    "surgery_date": payload.get("surgery_date") or "",
                    "comorbidities": payload.get("comorbidities") or [],
                    "files": payload.get("files") or [],
                }, result)
            except Exception:
                logging.exception("history save error")
            response_payload = dict(result)
            if history_id is not None:
                response_payload["history_id"] = history_id
            self._json(200, response_payload)
        except Exception as e:
            logging.exception("analyze error")
            self._json(500, {"success": False, "error": "Ошибка обработки документа"})

    def _handle_login(self):
        payload = self._read_json(8192)
        if payload is None:
            return
        if not isinstance(payload, dict):
            self._json(400, {"success": False, "error": "Некорректный запрос"})
            return
        username = payload.get("username")
        password = payload.get("password")
        if (not isinstance(username, str) or not isinstance(password, str)
                or not username.strip() or not password
                or len(username) > 128 or len(password) > 1024):
            self._json(400, {"success": False, "error": "Введите логин и пароль"})
            return
        try:
            user = authlib.authenticate(username, password)
        except Exception:
            logging.exception("authentication backend error")
            self._json(503, {"success": False,
                             "error": "Авторизация временно недоступна"})
            return
        if not user:
            logging.warning("failed login attempt for %r", username.strip().lower()[:64])
            self._json(401, {"success": False, "error": "Неверный логин или пароль"})
            return
        try:
            token = authlib.create_session(user["username"])
        except Exception:
            logging.exception("session creation error")
            self._json(503, {"success": False,
                             "error": "Авторизация временно недоступна"})
            return
        logging.info("login succeeded for %r", user["username"])
        self._json(
            200,
            {"success": True, "username": user["username"],
             "display_name": user.get("display_name") or user["username"],
             "token": token},
            [("Set-Cookie", authlib.session_cookie(token))],
        )

    def _handle_register(self):
        if not authlib.registration_enabled():
            self._json(403, {"success": False,
                             "error": "Регистрация новых пользователей отключена администратором"})
            return
        payload = self._read_json(8192)
        if payload is None:
            return
        if not isinstance(payload, dict):
            self._json(400, {"success": False, "error": "Некорректный запрос"})
            return
        username = payload.get("username")
        password = payload.get("password")
        display_name = payload.get("display_name", "")
        if (not isinstance(username, str) or not isinstance(password, str)
                or not isinstance(display_name, str)):
            self._json(400, {"success": False, "error": "Некорректный запрос"})
            return
        try:
            user = authlib.create_user(username, password, display_name)
        except authlib.UsernameTaken as exc:
            self._json(409, {"success": False, "error": str(exc)})
            return
        except ValueError as exc:
            self._json(400, {"success": False, "error": str(exc)})
            return
        except Exception:
            logging.exception("registration error")
            self._json(500, {"success": False, "error": "Не удалось создать учётную запись"})
            return
        try:
            token = authlib.create_session(user["username"])
        except Exception:
            logging.exception("session creation after registration error")
            self._json(503, {"success": False, "error": "Учётная запись создана, но вход не выполнен. Войдите вручную."})
            return
        logging.info("registered new user %r", user["username"])
        self._json(
            201,
            {"success": True, "username": user["username"],
             "display_name": user["display_name"], "token": token},
            [("Set-Cookie", authlib.session_cookie(token))],
        )

    def _handle_change_password(self):
        username = self._current_user()
        if not username:
            self._json(401, {"success": False, "error": "Требуется авторизация"})
            return
        payload = self._read_json(8192)
        if payload is None:
            return
        if not isinstance(payload, dict):
            self._json(400, {"success": False, "error": "Некорректный запрос"})
            return
        current_password = payload.get("current_password")
        new_password = payload.get("new_password")
        if (not isinstance(current_password, str) or not isinstance(new_password, str)
                or not current_password or not new_password):
            self._json(400, {"success": False, "error": "Введите текущий и новый пароль"})
            return
        try:
            authlib.change_password(username, current_password, new_password)
        except authlib.InvalidPassword as exc:
            logging.warning("failed password change for %r", username)
            self._json(400, {"success": False, "error": str(exc)})
            return
        except ValueError as exc:
            self._json(400, {"success": False, "error": str(exc)})
            return
        except Exception:
            logging.exception("password change error")
            self._json(500, {"success": False, "error": "Не удалось изменить пароль"})
            return
        try:
            token = authlib.create_session(username)
        except Exception:
            logging.exception("session refresh after password change error")
            self._json(200, {
                "success": True,
                "message": "Пароль изменён. Войдите заново.",
            })
            return
        logging.info("password changed for %r", username)
        self._json(
            200,
            {"success": True,
             "message": "Пароль изменён. Текущая сессия сохранена, остальные сессии завершены.",
             "token": token},
            [("Set-Cookie", authlib.session_cookie(token))],
        )

    def log_message(self, fmt, *args):
        logging.info("%s %s", self.command, self.path)


if __name__ == "__main__":
    srv = ThreadingHTTPServer((settings.host, settings.port), Handler)
    print(f"ПреОпКонтроль запущен: http://{settings.host}:{settings.port}")
    print("Хранилище оригиналов:", os.path.abspath(settings.storage_dir))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен")

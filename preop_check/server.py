# -*- coding: utf-8 -*-
"""Локальный веб-сервер «ПреОпКонтроль». Закрытый контур: без CDN и внешних скриптов."""
import html as html_lib
import json

from version import VERSION, install_check
import logging
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")

import auth as authlib                           # noqa: E402
from admin_page import ADMIN_HTML                # noqa: E402
from exporters import export_report              # noqa: E402
import history as history_store                  # noqa: E402
from monitoring import JobRegistry                # noqa: E402
from orchestrator import Orchestrator            # noqa: E402
from settings import Settings                    # noqa: E402
from web_pages import ACCOUNT_HTML, REGISTER_HTML  # noqa: E402

MAX_ANALYZE_BODY_BYTES = 64 * 1024 * 1024

settings = Settings.from_env()
orchestrator = Orchestrator(settings)
jobs = JobRegistry()


def _audit_event(actor, action, target="", details=None, ip=""):
    """Запись аудита не должна ломать основную операцию, но ошибка логируется."""
    try:
        history_store.add_audit(actor, action, target=target, details=details or {}, ip=ip)
    except Exception:
        logging.exception("audit write error action=%s actor=%r", action, actor)


def _role_context(username):
    try:
        entry = authlib.get_user(username) or {}
    except Exception:
        logging.exception("role lookup error")
        entry = {}
    return entry, authlib.role_of(entry), authlib.permissions_for(entry)


def _can(username, permission):
    entry, _, permissions = _role_context(username)
    return bool(entry and authlib.is_active(entry) and permission in permissions)


def _admin_navigation(username):
    if _can(username, "admin:users"):
        return '<a class="userlink" id="adminLink" href="/admin">Администрирование</a>'
    return ""


def _persist_analysis_history(username, payload, result):
    """Сохраняет историю; сбой сохранения не отменяет готовый отчёт."""
    try:
        return history_store.add_request(username, {
            "direction": payload.get("direction") or "",
            "operation": payload.get("operation") or "",
            "anesthesia": payload.get("anesthesia") or "",
            "diagnosis": payload.get("diagnosis") or "",
            "surgery_date": payload.get("surgery_date") or "",
            "comorbidities": payload.get("comorbidities") or [],
            "files": payload.get("files") or [],
        }, result)
    except Exception:
        logging.exception("history save error")
        return None


def _run_analysis_job(job_id, username, payload):
    """Фоновая обработка для онлайн-мониторинга. У каждого задания свой Orchestrator."""
    jobs.start(job_id)
    started = time.monotonic()
    files = payload.get("files") or []
    _audit_event(username, "analysis.start", target=job_id,
                 details={"file_count": len(files)})
    logging.info("analysis job %s started user=%r files=%d", job_id, username, len(files))
    try:
        runner = Orchestrator(settings)
        result = runner.process(
            files=files,
            direction=payload.get("direction") or "",
            operation=payload.get("operation") or "",
            anesthesia=payload.get("anesthesia") or "",
            diagnosis=payload.get("diagnosis") or "",
            surgery_date_str=payload.get("surgery_date") or "",
            comorbidity_keys=payload.get("comorbidities") or [],
            progress=lambda event: jobs.emit(job_id, event),
        )
        history_id = _persist_analysis_history(username, payload, result)
        response_payload = dict(result)
        if history_id is not None:
            response_payload["history_id"] = history_id
            jobs.emit(job_id, {"type": "log", "level": "success", "stage": "ИСТОРИЯ",
                               "message": f"Результат сохранён в истории, запись № {history_id}"})
        else:
            jobs.emit(job_id, {"type": "log", "level": "warning", "stage": "ИСТОРИЯ",
                               "message": "Отчёт готов, но сохранить его в истории не удалось"})
        docs_count = len(response_payload.get("docs") or [])
        jobs.emit(job_id, {"type": "log", "level": "success", "stage": "ЗАВЕРШЕНО",
                           "message": f"Обработка завершена: документов {docs_count}"})
        jobs.finish(job_id, response_payload)
        _audit_event(username, "analysis.complete", target=job_id,
                     details={"history_id": history_id, "documents": docs_count})
        logging.info("analysis job %s completed in %.1fs documents=%d history=%s",
                     job_id, time.monotonic() - started, docs_count, history_id)
    except Exception:
        logging.exception("analysis job %s error after %.1fs", job_id, time.monotonic() - started)
        jobs.fail(job_id)
        _audit_event(username, "analysis.error", target=job_id,
                     details={"file_count": len(files)})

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
.monitor-panel{padding:0;overflow:hidden;border:1px solid #d9e3f0}
.monitor-head{display:flex;justify-content:space-between;align-items:center;gap:16px;padding:17px 20px 14px;background:linear-gradient(135deg,#f8fbff,#edf4ff)}
.monitor-head h2{font-size:18px;margin:2px 0 0}
.monitor-kicker{font-size:11px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:#315a9a}
.monitor-meta{display:flex;align-items:center;gap:10px;white-space:nowrap}
.monitor-badge{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:700;background:#e2e8f0;color:#475569}
.monitor-badge.running{background:#dbeafe;color:#1d4ed8}
.monitor-badge.done{background:#dcfce7;color:#166534}
.monitor-badge.warning{background:#fef3c7;color:#92400e}
.monitor-badge.error{background:#fee2e2;color:#b91c1c}
.monitor-elapsed{font-size:12px;color:#5a6e85;font-variant-numeric:tabular-nums;min-width:48px;text-align:right}
.monitor-body{padding:15px 20px 0}
.m-progress-top{display:flex;justify-content:space-between;gap:12px;align-items:baseline;font-size:13px}
#monitorStage{font-weight:700;color:#173b67}
#monitorPercent{font-weight:700;color:#1d4ed8;font-variant-numeric:tabular-nums}
.m-bar{height:8px;background:#e2e8f0;border-radius:999px;overflow:hidden;margin:8px 0 7px}
#monitorBar{height:100%;width:0;border-radius:999px;background:linear-gradient(90deg,#2563eb,#22c55e);transition:width .35s ease}
.monitor-message{font-size:13px;line-height:1.45;color:#49647d;min-height:20px;overflow-wrap:anywhere}
.m-caption{display:flex;justify-content:space-between;gap:12px;margin:15px 0 6px;font-size:11px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:#64748b}
.m-caption span:last-child{font-weight:400;letter-spacing:0;text-transform:none}
.m-docs{display:flex;flex-direction:column;gap:6px;max-height:270px;overflow:auto}
.m-doc{display:grid;grid-template-columns:28px minmax(0,1fr) auto;align-items:center;gap:10px;padding:8px 10px;border:1px solid #e2e8f0;border-radius:10px;background:#f8fafc}
.m-doc-num{width:24px;height:24px;display:flex;align-items:center;justify-content:center;border-radius:7px;background:#e0eaff;color:#1e4fa3;font-size:12px;font-weight:700}
.m-doc-name{font-size:13px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.m-doc-sub{font-size:12px;color:#64748b;margin-top:2px;overflow-wrap:anywhere}
.m-doc-side{display:flex;flex-direction:column;align-items:flex-end;gap:3px;text-align:right}
.m-doc-status{font-size:11px;font-weight:700;padding:3px 8px;border-radius:999px;white-space:nowrap;background:#e2e8f0;color:#475569}
.m-doc-more{font-size:11px;color:#64748b;max-width:260px}
.m-doc.status-processing{border-color:#bfdbfe;background:#eff6ff}
.m-doc.status-processing .m-doc-status{background:#dbeafe;color:#1d4ed8}
.m-doc.status-extracted .m-doc-status,.m-doc.status-parsed .m-doc-status{background:#e0e7ff;color:#3730a3}
.m-doc.status-done .m-doc-status{background:#dcfce7;color:#166534}
.m-doc.status-warning{border-color:#fde68a;background:#fffbeb}
.m-doc.status-warning .m-doc-status{background:#fef3c7;color:#92400e}
.m-doc.status-error{border-color:#fecaca;background:#fef2f2}
.m-doc.status-error .m-doc-status{background:#fee2e2;color:#b91c1c}
.m-empty,.m-log-empty{font-size:12px;color:#8196aa;padding:6px 0}
.m-log{min-height:132px;max-height:280px;overflow:auto;margin-bottom:18px;border:1px solid #1e293b;border-radius:10px;background:#0b172a;padding:9px 12px;color:#d7e4f4;font:12px/1.55 ui-monospace,SFMono-Regular,Consolas,"Liberation Mono",monospace}
.m-log-line{display:grid;grid-template-columns:62px 152px minmax(0,1fr);gap:8px;padding:1px 0}
.m-log-time{color:#7f9cbd;font-variant-numeric:tabular-nums}
.m-log-stage{color:#7dd3fc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.m-log-message{overflow-wrap:anywhere}
.m-log-line.level-success .m-log-message{color:#86efac}
.m-log-line.level-warning .m-log-message{color:#fcd34d}
.m-log-line.level-error .m-log-message{color:#fca5a5}
@media(max-width:680px){.monitor-head{align-items:flex-start;flex-direction:column}.monitor-meta{width:100%;justify-content:space-between}.m-log-line{grid-template-columns:54px minmax(0,1fr)}.m-log-stage{grid-column:2}.m-log-message{grid-column:2}.m-doc{grid-template-columns:26px minmax(0,1fr)}.m-doc-side{grid-column:2;align-items:flex-start;text-align:left;flex-direction:row;flex-wrap:wrap}.m-doc-more{max-width:100%}}
</style></head><body><div class="wrap">
<div class="userbar"><span>Вы вошли как <strong>__PREOP_USER__</strong></span>__ADMIN_NAV__<a class="userlink" id="accountLink" href="/account">Личный кабинет</a><button type="button" id="logout">Выйти</button></div>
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
<label>Диагноз, по которому планируется операция</label><input id="diagnosis" placeholder="если пусто, берется из протокола врача и требует подтверждения">
<label>Сопутствующие патологии (учитываются отдельными строками приказа)</label>
<div class="chips" id="comorbs">""" + "".join(
    f'<div class="chip" data-key="{k}">{t}</div>' for k, t in COMORB_KEYS) + """</div>
</div>

<div class="panel">
<label>Документы пациента (PDF, DOCX, JPG, PNG — до 20 МБ)</label>
<div class="drop" id="drop">Перетащите файлы или нажмите для выбора</div>
<input id="fileInput" type="file" multiple accept=".pdf,.docx,.jpg,.jpeg,.png" class="hidden">
<ul class="files" id="fileList"></ul>
<button class="primary" id="run">Проверить обследование</button>
<div class="status" id="status"></div>
</div>

<div class="panel monitor-panel" id="monitorPanel">
<div class="monitor-head">
 <div><div class="monitor-kicker">Онлайн-мониторинг</div><h2>Обработка документов</h2></div>
 <div class="monitor-meta"><span class="monitor-badge" id="monitorBadge">Ожидание</span><span class="monitor-elapsed" id="monitorElapsed">00:00</span></div>
</div>
<div class="monitor-body">
 <div class="m-progress-top"><span id="monitorStage">Система готова</span><span id="monitorPercent">0%</span></div>
 <div class="m-bar"><div id="monitorBar"></div></div>
 <div class="monitor-message" id="monitorMessage">Загрузите документы и нажмите «Проверить обследование» — здесь появится текущий этап, статусы файлов и журнал обработки.</div>
 <div class="m-caption"><span>Документы в обработке</span><span id="monitorCount"></span></div>
 <div class="m-docs" id="monitorDocs"><div class="m-empty">Файлы ещё не выбраны</div></div>
 <div class="m-caption"><span>Журнал обработки</span><span>обновляется автоматически</span></div>
 <div class="m-log" id="monitorLog" role="log" aria-live="polite"><div class="m-log-empty">Журнал пуст. Начните проверку обследования.</div></div>
</div>
</div>

<div class="panel hidden" id="resultPanel">
<div class="tabs"><div class="tab on" data-tab="table">Таблица</div><div class="tab" data-tab="summary">Отчет (текст)</div><div class="tab" data-tab="card">Текст для карты</div><div class="tab" data-tab="json">JSON</div></div>
<div class="tbl-wrap hidden" id="tab-table"></div>
<pre class="hidden" id="tab-summary"></pre>
<div class="hidden" id="tab-card"><b>Проверить перед вставкой:</b><ul id="cardChecks" style="margin:6px 0 10px 20px;font-size:13px"></ul>
<textarea id="cardText" rows="28" style="width:100%;font:14px/1.5 inherit;padding:10px"></textarea>
<button class="primary" id="copyCard">Скопировать текст</button></div>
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
document.querySelectorAll('.tab').forEach(t=>t.onclick=()=>{document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));t.classList.add('on');['table','summary','card','json'].forEach(n=>$('tab-'+n).classList.add('hidden'));$('tab-'+t.dataset.tab).classList.remove('hidden')});

// execCommand работает и по http, где navigator.clipboard недоступен
$('copyCard').onclick=()=>{$('cardText').select();$('status').textContent=document.execCommand('copy')?'Текст скопирован':'Не удалось скопировать: выделите текст вручную'};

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

let monitorStartedAt=Date.now(),monitorJobId='',monitorLogSeq=0;
const MONITOR_LABELS={waiting:'Ожидает',processing:'Обрабатывается',extracted:'Текст извлечён',parsed:'Разобран',done:'Готово',warning:'С замечаниями',error:'Ошибка'};
function durationText(seconds){const total=Math.max(0,Math.floor(Number(seconds)||0)),m=Math.floor(total/60),s=String(total%60).padStart(2,'0');return String(m).padStart(2,'0')+':'+s}
function shortSize(n){n=Number(n)||0;return n<1048576?(n/1024).toFixed(0)+' КБ':(n/1048576).toFixed(1)+' МБ'}
function appendClientLog(level,stage,message){
  const box=$('monitorLog');const empty=box.querySelector('.m-log-empty');if(empty)empty.remove();
  const line=document.createElement('div');line.className='m-log-line level-'+level;
  const t=document.createElement('span');t.className='m-log-time';t.textContent=new Date().toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const st=document.createElement('span');st.className='m-log-stage';st.textContent=stage;
  const ms=document.createElement('span');ms.className='m-log-message';ms.textContent=message;
  line.append(t,st,ms);box.appendChild(line);box.scrollTop=box.scrollHeight;
}
function renderMonitorDocs(docs){
  const box=$('monitorDocs');
  if(!docs.length){box.innerHTML='<div class="m-empty">Файлы ещё не выбраны</div>';return}
  box.innerHTML=docs.map((d,i)=>{
    const status=d.status||'waiting',label=MONITOR_LABELS[status]||status;
    let pages='';
    if(d.pages_total){
      if(status==='processing'&&d.activity_total){pages='доп. проверка: '+(d.activity_done||0)+' / '+d.activity_total}
      else if(status==='processing'&&d.current_page){pages='стр. '+d.current_page+' / '+d.pages_total}
      else{pages='стр. '+Math.min(d.pages_done||0,d.pages_total)+' / '+d.pages_total}
    }
    const sub=[d.stage||label,pages,d.warning?String(d.warning):''].filter(Boolean).join(' · ');
    const meta=[];if(d.kind)meta.push(d.kind);if(d.size)meta.push(shortSize(d.size));
    if(d.documents!=null)meta.push('частей: '+d.documents);if(d.findings!=null)meta.push('показателей: '+d.findings);
    return '<div class="m-doc status-'+esc(status)+'"><div class="m-doc-num">'+(i+1)+'</div><div><div class="m-doc-name" title="'+esc(d.name)+'">'+esc(d.name)+'</div><div class="m-doc-sub">'+esc(sub)+'</div></div><div class="m-doc-side"><span class="m-doc-status">'+esc(label)+'</span><span class="m-doc-more">'+esc(meta.join(' · '))+'</span></div></div>';
  }).join('');
}
function renderMonitorLogs(logs){
  const box=$('monitorLog');let added=false;
  for(const entry of logs){
    if((entry.seq||0)<=monitorLogSeq)continue;
    if(!added&&monitorLogSeq===0)box.innerHTML='';
    const line=document.createElement('div');line.className='m-log-line level-'+esc(entry.level||'info');
    const t=document.createElement('span');t.className='m-log-time';t.textContent=new Date((entry.ts||0)*1000).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit',second:'2-digit'});
    const st=document.createElement('span');st.className='m-log-stage';st.textContent=entry.stage||'';st.title=entry.stage||'';
    const ms=document.createElement('span');ms.className='m-log-message';ms.textContent=entry.message||'';
    line.append(t,st,ms);box.appendChild(line);added=true;monitorLogSeq=Math.max(monitorLogSeq,entry.seq||0);
  }
  if(added)box.scrollTop=box.scrollHeight;
}
function renderMonitor(job){
  if(!job)return;
  if(job.id&&job.id!==monitorJobId){monitorJobId=job.id;monitorLogSeq=0;$('monitorLog').innerHTML='<div class="m-log-empty">Ожидание первых событий…</div>'}
  const status=job.status||'queued',percent=Math.max(0,Math.min(100,Math.round(Number(job.percent)||0)));
  $('monitorBar').style.width=percent+'%';$('monitorPercent').textContent=percent+'%';
  $('monitorStage').textContent=job.stage||'Обработка';$('monitorMessage').textContent=job.message||'';
  let badgeClass=status,label='Ожидание';
  if(status==='queued'){label='В очереди'}
  else if(status==='running'){label='Идёт обработка'}
  else if(status==='done'){label='Готово';if(((job.result||{}).status||'').includes('НЕПОЛНОЕ')){badgeClass='warning';label='Готово с замечаниями'}}
  else if(status==='error'){label='Ошибка'}
  $('monitorBadge').className='monitor-badge '+badgeClass;$('monitorBadge').textContent=label;
  if(status==='running')$('status').textContent='Идёт обработка документов — подробности в онлайн-мониторе ниже.';
  else if(status==='queued')$('status').textContent='Задача в очереди…';
  if(job.elapsed_seconds!=null){monitorStartedAt=Date.now()-Math.max(0,Number(job.elapsed_seconds)||0)*1000;$('monitorElapsed').textContent=durationText(job.elapsed_seconds)}
  const docs=job.documents||[];$('monitorCount').textContent=docs.length?('файлов: '+docs.length):'';
  renderMonitorDocs(docs);renderMonitorLogs(job.logs||[]);
}
function beginMonitor(){
  monitorStartedAt=Date.now();monitorJobId='local-'+Date.now();monitorLogSeq=0;
  renderMonitor({id:monitorJobId,status:'running',stage:'ПОДГОТОВКА ФАЙЛОВ',message:'Документы читаются и передаются на сервер…',percent:0,elapsed_seconds:0,
    documents:files.map((f,i)=>({index:i,name:f.name,status:'waiting',stage:'Ожидает отправки',pages_done:0,pages_total:null,size:f.size,kind:(f.name.split('.').pop()||'ФАЙЛ').toUpperCase()})),logs:[]});
  $('monitorLog').innerHTML='<div class="m-log-empty">Подготовка документов к отправке…</div>';
}
async function pollAnalysisJob(jobId){
  let failures=0;
  while(true){
    let response;
    try{
      response=await fetch('/api/analysis/'+encodeURIComponent(jobId),{headers:authHeaders({'Accept':'application/json'}),cache:'no-store'});
    }catch(networkError){
      failures++;
      if(failures<=10){$('monitorMessage').textContent='Связь с сервером прервана, переподключаемся…';await new Promise(resolve=>setTimeout(resolve,1000));continue}
      throw new Error('Не удалось получить статус обработки');
    }
    if(response.status===401){window.location.reload();throw new Error('Сессия завершена')}
    let data={};try{data=await response.json()}catch(ignored){}
    if(!response.ok||!data.success)throw new Error(data.error||('Ошибка мониторинга (HTTP '+response.status+')'));
    const job=data.job;renderMonitor(job);
    if(job.status==='done')return job.result;
    if(job.status==='error')throw new Error(job.error||'Ошибка обработки документа');
    failures=0;await new Promise(resolve=>setTimeout(resolve,500));
  }
}
function showResult(j){
  $('resultPanel').classList.remove('hidden');
  const summary=j.report_markdown||'';
  const tblStart=summary.indexOf('| №'),tblEnd=summary.indexOf('## В.');
  $('tab-table').innerHTML=mdTable(tblStart>=0?summary.slice(tblStart,tblEnd>0?tblEnd:undefined):summary);
  $('tab-summary').textContent=summary;
  const ct=j.card_text||{text:'',checks:[]};
  $('cardText').value=ct.text||'';
  $('cardChecks').innerHTML=((ct.checks||[]).length?ct.checks:['Замечаний нет']).map(c=>'<li>'+esc(c)+'</li>').join('');
  $('tab-json').textContent=JSON.stringify(j.audit||j,null,2);
  const activeTab=(document.querySelector('.tab.on')||{dataset:{tab:'table'}}).dataset.tab;
  ['table','summary','card','json'].forEach(n=>$('tab-'+n).classList.toggle('hidden',n!==activeTab));
  historyId=Number.isInteger(j.history_id)?j.history_id:null;
  document.querySelectorAll('.export-btn').forEach(btn=>{btn.disabled=!historyId});
}
$('run').onclick=async()=>{
  if(!files.length){alert('Прикрепите документы');return}
  historyId=null;document.querySelectorAll('.export-btn').forEach(btn=>{btn.disabled=true});
  $('run').disabled=true;$('status').textContent='Идёт обработка документов — подробности в онлайн-мониторе ниже.';
  beginMonitor();
  const timer=setInterval(()=>{$('monitorElapsed').textContent=durationText((Date.now()-monitorStartedAt)/1000)},500);
  try{
    const payload={action:'analyze',async:true,direction:$('direction').value,operation:$('operation').value,
      anesthesia:$('anesthesia').value,diagnosis:$('diagnosis').value,surgery_date:$('surgeryDate').value,
      comorbidities:[...comorbs],files:[]};
    for(let i=0;i<files.length;i++){
      const f=files[i];
      $('monitorStage').textContent='ПОДГОТОВКА ДАННЫХ';$('monitorMessage').textContent='Чтение файла '+(i+1)+' из '+files.length+': '+f.name;$('status').textContent='Подготовка файлов: '+(i+1)+' из '+files.length;
      const b64=await new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>res(r.result.split(',')[1]);r.onerror=rej;r.readAsDataURL(f)});
      payload.files.push({name:f.name,type:f.type||'application/octet-stream',size:f.size,content:b64});
    }
    $('monitorStage').textContent='ОТПРАВКА НА СЕРВЕР';$('monitorMessage').textContent='Документы переданы, ожидаем запуск обработки…';$('status').textContent='Отправка на сервер…';
    const r=await fetch(window.location.origin+'/api/analyze',{method:'POST',headers:authHeaders({'Content-Type':'application/json'}),body:JSON.stringify(payload)});
    const raw=await r.text();let j={};try{j=JSON.parse(raw)}catch(ignored){}
    if(!r.ok||!j.success)throw new Error(j.error||('Ошибка сервера (HTTP '+r.status+')'));
    let result=j;
    if(j.job_id){result=await pollAnalysisJob(j.job_id)}
    if(!result)throw new Error('Сервер не вернул результат обработки');
    showResult(result);
    $('status').textContent='Готово. Документов: '+(result.docs||[]).length;
  }catch(e){
    const message=e.message||'Ошибка обработки документа';
    $('status').textContent='Ошибка: '+message;
    if(!$('monitorBadge').classList.contains('error')){
      $('monitorBadge').className='monitor-badge error';$('monitorBadge').textContent='Ошибка';
      $('monitorStage').textContent='ОШИБКА';$('monitorMessage').textContent=message;
      appendClientLog('error','ОШИБКА',message);
    }
  }finally{clearInterval(timer);$('run').disabled=false}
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
if($('adminLink'))$('adminLink').onclick=async(e)=>{e.preventDefault();if(!(await openAuthenticatedPage('/admin')))window.location.reload()};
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
        role = authlib.role_of(entry)
        replacements = {
            "__DISPLAY_NAME__": html_lib.escape(display_name),
            "__USERNAME__": html_lib.escape(username),
            "__CREATED_AT__": html_lib.escape(created_at),
            "__ROLE_LABEL__": html_lib.escape(authlib.ROLE_LABELS[role]),
            "__ADMIN_NAV__": _admin_navigation(username),
            "__CAN_READ_ALL__": "true" if authlib.has_permission(role, "history:read_all") else "false",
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

    def _has_bearer(self) -> bool:
        return self.headers.get("Authorization", "").strip().lower().startswith("bearer ")

    def _discard_request_body(self, limit: int = 65536) -> None:
        """Дочитать небольшое тело POST перед ранним отказом.

        Иначе BaseHTTPRequestHandler закрывает сокет с непрочитанным телом,
        клиент получает ConnectionReset вместо JSON 403 (особенно заметно на
        Windows). Очень большое тело не читаем, а явно закрываем соединение.
        """
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            self.close_connection = True
            return
        if length <= 0:
            return
        if length > limit:
            self.close_connection = True
            return
        try:
            self.rfile.read(length)
        except Exception:
            self.close_connection = True

    def _client_ip(self) -> str:
        peer = self.client_address[0] if self.client_address else ""
        if peer in ("127.0.0.1", "::1"):
            forwarded = (self.headers.get("X-Real-IP")
                         or self.headers.get("X-Forwarded-For", "").split(",")[0]).strip()
            if forwarded:
                return forwarded[:128]
        return peer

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
                page = (HTML.replace("__PREOP_USER__", html_lib.escape(username))
                        .replace("__ADMIN_NAV__", _admin_navigation(username)))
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
        elif path == "/admin":
            username = self._current_user()
            if not username:
                self._redirect("/")
                return
            if not _can(username, "admin:users"):
                self._send(403, (
                    '<!DOCTYPE html><html lang="ru"><head><meta charset="UTF-8">'
                    '<title>Доступ запрещён</title></head><body style="font-family:Arial,sans-serif;'
                    'padding:40px;color:#0b2b3d"><h1>Доступ запрещён</h1>'
                    '<p>Раздел администрирования доступен только администраторам.</p>'
                    '<p><a href="/">Вернуться в приложение</a></p></body></html>'
                ).encode("utf-8"), "text/html; charset=utf-8")
                return
            entry = authlib.get_user(username) or {}
            display_name = str(entry.get("display_name") or username)
            page = (ADMIN_HTML.replace("__DISPLAY_NAME__", html_lib.escape(display_name))
                    .replace("__USERNAME__", html_lib.escape(username)))
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/admin/users":
            username = self._current_user()
            if not username:
                self._json(401, {"success": False, "error": "Требуется авторизация"})
                return
            if not _can(username, "admin:users"):
                self._json(403, {"success": False, "error": "Требуются права администратора"})
                return
            try:
                self._json(200, {
                    "success": True,
                    "users": authlib.list_users_safe(),
                    "roles": [{"value": role, "label": authlib.ROLE_LABELS[role]}
                              for role in authlib.ROLES],
                })
            except Exception:
                logging.exception("admin users list error")
                self._json(500, {"success": False, "error": "Не удалось загрузить пользователей"})
        elif path == "/api/admin/audit":
            username = self._current_user()
            if not username:
                self._json(401, {"success": False, "error": "Требуется авторизация"})
                return
            if not _can(username, "audit:read"):
                self._json(403, {"success": False, "error": "Недостаточно прав для журнала аудита"})
                return
            query = parse_qs(urlsplit(self.path).query)
            try:
                limit = int((query.get("limit") or ["100"])[0])
                offset = int((query.get("offset") or ["0"])[0])
            except (TypeError, ValueError):
                self._json(400, {"success": False, "error": "Некорректные параметры журнала"})
                return
            actor = (query.get("actor") or [""])[0]
            action = (query.get("action") or [""])[0]
            try:
                result = history_store.list_audit(limit=limit, offset=offset,
                                                  actor=actor, action=action)
                self._json(200, {"success": True, **result})
            except Exception:
                logging.exception("audit list error")
                self._json(500, {"success": False, "error": "Не удалось загрузить журнал"})
        elif path == "/api/admin/audit/verify":
            username = self._current_user()
            if not username:
                self._json(401, {"success": False, "error": "Требуется авторизация"})
                return
            if not _can(username, "audit:read"):
                self._json(403, {"success": False, "error": "Недостаточно прав для журнала аудита"})
                return
            try:
                integrity = history_store.verify_audit_chain()
                self._json(200, {"success": True, "integrity": integrity})
            except Exception:
                logging.exception("audit verify error")
                self._json(500, {"success": False, "error": "Не удалось проверить журнал"})
        elif path.startswith("/api/analysis/"):
            username = self._current_user()
            if not username:
                self._json(401, {"success": False, "error": "Требуется авторизация"})
                return
            job_id = path[len("/api/analysis/"):]
            if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", job_id):
                self._json(404, {"success": False, "error": "Задача мониторинга не найдена"})
                return
            # Видеть чужое задание в реальном времени может только администратор;
            # врачи/аудиторы работают с завершёнными отчётами через историю.
            snapshot = jobs.snapshot(job_id, username,
                                     allow_any=_can(username, "admin:users"))
            if snapshot is None:
                self._json(404, {"success": False,
                                 "error": "Задача не найдена: возможно, сервер был перезапущен"})
                return
            self._json(200, {"success": True, "job": snapshot})
        elif path == "/api/history":
            username = self._current_user()
            if not username:
                self._json(401, {"success": False, "error": "Требуется авторизация"})
                return
            query = parse_qs(urlsplit(self.path).query)
            scope = (query.get("scope") or ["own"])[0].strip().lower()
            try:
                if scope == "all":
                    if not _can(username, "history:read_all"):
                        self._json(403, {"success": False,
                                         "error": "Недостаточно прав для просмотра всех отчётов"})
                        return
                    items = history_store.list_all_requests()
                elif scope == "own":
                    items = history_store.list_requests(username)
                else:
                    self._json(400, {"success": False, "error": "Неизвестная область истории"})
                    return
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
            allow_any = _can(username, "history:read_all")
            try:
                item = history_store.get_request(username, int(raw_id), allow_any=allow_any)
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
                _audit_event(username, "report.export", target=str(item["id"]),
                             details={"format": fmt, "owner": item.get("username", "")},
                             ip=self._client_ip())
                self._send(
                    200, data, content_type,
                    [("Content-Disposition", 'attachment; filename="{}"'.format(filename))],
                )
                return
            _audit_event(username, "report.view", target=str(item["id"]),
                         details={"owner": item.get("username", "")},
                         ip=self._client_ip())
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
            username = self._current_user()
            if username and not self._has_bearer():
                self._discard_request_body()
                self._json(403, {"success": False,
                                 "error": "Для выхода требуется Bearer-токен"})
                return
            if username:
                _audit_event(username, "logout", ip=self._client_ip())
            self._json(200, {"success": True},
                       [("Set-Cookie", authlib.session_cookie("", max_age=0))])
            return
        if path.startswith("/api/admin/"):
            self._handle_admin(path)
            return
        if path != "/api/analyze":
            self._json(404, {"success": False, "error": "not found"})
            return
        username = self._current_user()
        if not username:
            self._discard_request_body()
            self._json(401, {"success": False, "error": "Требуется авторизация"})
            return
        if not _can(username, "analysis:run"):
            self._discard_request_body()
            self._json(403, {"success": False, "error": "Недостаточно прав для запуска анализа"})
            return
        if not self._has_bearer():
            self._discard_request_body()
            self._json(403, {"success": False,
                             "error": "Для запуска анализа требуется Bearer-токен"})
            return
        try:
            payload = self._read_json(MAX_ANALYZE_BODY_BYTES)
            if payload is None:
                return
            if not isinstance(payload, dict):
                raise ValueError("Ожидается JSON-объект")
            files = payload.get("files") or []
            if payload.get("async") is True:
                job_id = jobs.create(username)
                worker = threading.Thread(
                    target=_run_analysis_job, args=(job_id, username, payload),
                    name="preop-analysis-" + job_id[:8], daemon=True,
                )
                worker.start()
                self._json(202, {"success": True, "job_id": job_id,
                                 "status": "queued", "poll_interval_ms": 500})
                return
            result = Orchestrator(settings).process(
                files=files,
                direction=payload.get("direction") or "",
                operation=payload.get("operation") or "",
                anesthesia=payload.get("anesthesia") or "",
                diagnosis=payload.get("diagnosis") or "",
                surgery_date_str=payload.get("surgery_date") or "",
                comorbidity_keys=payload.get("comorbidities") or [],
            )
            history_id = _persist_analysis_history(username, payload, result)
            response_payload = dict(result)
            if history_id is not None:
                response_payload["history_id"] = history_id
            self._json(200, response_payload)
        except Exception as e:
            logging.exception("analyze error")
            self._json(500, {"success": False, "error": "Ошибка обработки документа"})

    def _handle_admin(self, path: str):
        actor = self._current_user()
        if not actor:
            self._discard_request_body()
            self._json(401, {"success": False, "error": "Требуется авторизация"})
            return
        if not _can(actor, "admin:users"):
            self._discard_request_body()
            self._json(403, {"success": False, "error": "Требуются права администратора"})
            return
        # Административные POST не принимают одну только cookie: это защищает
        # от CSRF-формы со стороннего сайта. Штатный интерфейс всегда шлёт Bearer.
        if not self.headers.get("Authorization", "").strip().lower().startswith("bearer "):
            self._discard_request_body()
            self._json(403, {"success": False,
                             "error": "Для административных изменений требуется Bearer-токен"})
            return
        payload = self._read_json(16384)
        if payload is None:
            return
        if not isinstance(payload, dict):
            self._json(400, {"success": False, "error": "Некорректный запрос"})
            return
        try:
            if path == "/api/admin/users":
                username = payload.get("username")
                display_name = payload.get("display_name", "")
                password = payload.get("password")
                role = payload.get("role") or "user"
                if not all(isinstance(value, str) for value in
                           (username, display_name, password, role)):
                    self._json(400, {"success": False, "error": "Некорректные поля пользователя"})
                    return
                user = authlib.create_user(username, password, display_name, role=role)
                _audit_event(actor, "admin.user_create", target=user["username"],
                             details={"role": user["role"]}, ip=self._client_ip())
                self._json(201, {"success": True, "user": user})
                return
            if path == "/api/admin/users/role":
                username = payload.get("username")
                role = payload.get("role")
                if not isinstance(username, str) or not isinstance(role, str):
                    self._json(400, {"success": False, "error": "Укажите пользователя и роль"})
                    return
                target = authlib.normalize_username(username)
                if target == actor and role.strip().lower() != "admin":
                    self._json(400, {"success": False,
                                     "error": "Нельзя понизить собственную учётную запись"})
                    return
                old_role = authlib.get_role(target)
                user = authlib.set_user_role(actor, target, role)
                _audit_event(actor, "admin.role_change", target=target,
                             details={"from": old_role or "", "to": user["role"]},
                             ip=self._client_ip())
                self._json(200, {"success": True, "user": user})
                return
            if path == "/api/admin/users/status":
                username = payload.get("username")
                active = payload.get("active")
                if not isinstance(username, str) or not isinstance(active, bool):
                    self._json(400, {"success": False,
                                     "error": "Укажите пользователя и новое состояние"})
                    return
                target = authlib.normalize_username(username)
                user = authlib.set_user_active(actor, target, active)
                action = "admin.user_enable" if active else "admin.user_disable"
                _audit_event(actor, action, target=target,
                             details={"active": active}, ip=self._client_ip())
                self._json(200, {"success": True, "user": user})
                return
            if path == "/api/admin/users/password":
                username = payload.get("username")
                new_password = payload.get("new_password")
                if not isinstance(username, str) or not isinstance(new_password, str):
                    self._json(400, {"success": False,
                                     "error": "Укажите пользователя и новый пароль"})
                    return
                target = authlib.normalize_username(username)
                if target == actor:
                    self._json(400, {"success": False,
                                     "error": "Для смены собственного пароля используйте личный кабинет"})
                    return
                user = authlib.admin_reset_password(actor, target, new_password)
                _audit_event(actor, "admin.password_reset", target=target,
                             ip=self._client_ip())
                self._json(200, {"success": True, "user": user,
                                 "message": "Пароль сброшен; прежние сессии пользователя завершены"})
                return
            self._json(404, {"success": False, "error": "not found"})
        except authlib.UsernameTaken as exc:
            self._json(409, {"success": False, "error": str(exc)})
        except PermissionError as exc:
            self._json(403, {"success": False, "error": str(exc)})
        except (authlib.LastAdminError, authlib.SelfLockoutError, ValueError) as exc:
            self._json(400, {"success": False, "error": str(exc)})
        except Exception:
            logging.exception("admin action error path=%s actor=%r", path, actor)
            self._json(500, {"success": False, "error": "Не удалось выполнить административное действие"})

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
            rejected = username.strip().lower()[:64]
            _audit_event(rejected, "login.failure", target=rejected,
                         ip=self._client_ip())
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
        try:
            authlib.mark_login(user["username"])
        except Exception:
            logging.exception("last login update error")
        _audit_event(user["username"], "login.success", target=user["username"],
                     ip=self._client_ip())
        self._json(
            200,
            {"success": True, "username": user["username"],
             "display_name": user.get("display_name") or user["username"],
             "role": user.get("role") or authlib.get_role(user["username"]) or "user",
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
        _audit_event(user["username"], "register", target=user["username"],
                     ip=self._client_ip())
        self._json(
            201,
            {"success": True, "username": user["username"],
             "display_name": user["display_name"], "role": user.get("role") or "user",
             "token": token},
            [("Set-Cookie", authlib.session_cookie(token))],
        )

    def _handle_change_password(self):
        username = self._current_user()
        if not username:
            self._discard_request_body()
            self._json(401, {"success": False, "error": "Требуется авторизация"})
            return
        if not self._has_bearer():
            self._discard_request_body()
            self._json(403, {"success": False,
                             "error": "Для смены пароля требуется Bearer-токен"})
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
        _audit_event(username, "password.change", target=username,
                     ip=self._client_ip())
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
    try:
        promoted = authlib.bootstrap_admin_from_env()
        if promoted:
            logging.warning("bootstrap: пользователь %r получил роль администратора", promoted)
    except Exception:
        logging.exception("bootstrap administrator error")
    srv = ThreadingHTTPServer((settings.host, settings.port), Handler)
    print(f"ПреОпКонтроль запущен: http://{settings.host}:{settings.port}")
    print("Хранилище оригиналов:", os.path.abspath(settings.storage_dir))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен")

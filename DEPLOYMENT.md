# Развёртывание и интеграция «ПреОпКонтроль»

## Рабочий контур

| Компонент | Адрес / расположение |
|---|---|
| Приложение | `https://89-108-113-189.sslip.io/` |
| Виджет на сайте | `https://gurupm.ru/preop-audit/` (iframe на приложение) |
| VPS | `89.108.113.189`, каталог `/opt/preop-check` |
| systemd | `preop-check.service`, пользователь `preop` |
| Локальный backend | `127.0.0.1:8080` |
| Данные | `/var/lib/preop-check/storage` |
| TLS | Let's Encrypt для `89-108-113-189.sslip.io` |
| Реверс-прокси | nginx, конфигурация `deploy/nginx-preop.conf` |

## Как работает деплой

Каждый push в `main` запускает `.github/workflows/deploy.yml`:

1. GitHub Actions подключается к VPS по SSH.
2. На VPS обновляется `/opt/preop-check` до `origin/main`.
3. `deploy/deploy.sh` создаёт/обновляет `.venv`, устанавливает зависимости,
   обновляет systemd unit и nginx-конфигурацию, перезапускает сервис.
4. Скрипт проверяет `/api/health`: `success=true`, `install_check.ok=true`,
   `tesseract_available=true`. Без этого деплой считается неуспешным.

Первый деплой в новую директорию создаёт клон репозитория. Повторные деплои
делают `git fetch` и `git reset --hard origin/main`.

## Первичная настройка сервера

Выполняется один раз при provisioning VPS:

```bash
apt update
apt install -y nginx certbot python3-certbot-nginx python3-venv tesseract-ocr tesseract-ocr-rus
```

Сертификат Let's Encrypt для домена приложения:

```bash
certbot certonly --nginx -d 89-108-113-189.sslip.io \
  --non-interactive --agree-tos --register-unsafely-without-email
```

После появления сертификата `deploy/deploy.sh` сам устанавливает
`deploy/nginx-preop.conf` и перезагружает nginx. Продление выполняет штатный
`certbot.timer`.

Для собственного поддомена (например, `preop.gurupm.ru`) нужно направить его
A-записью на `89.108.113.189`, получить сертификат для него и задать
`PREOP_DOMAIN` при запуске `deploy/deploy.sh` и `PREOP_AUDIT_URL` для
`widget.py`.

## Виджет

`preop_check/widget.py` формирует HTML-вставку с кнопкой и iframe на
приложение. По умолчанию `auto_open=True`, поэтому iframe сразу отображается
на странице. Адрес приложения задаётся `PREOP_AUDIT_URL`; значение по
умолчанию — `https://89-108-113-189.sslip.io/`.

Для WordPress на страницу `gurupm.ru/preop-audit/` вставляется HTML-виджет:

```html
<iframe src="https://89-108-113-189.sslip.io/"
        title="ПреОпКонтроль — проверка предоперационного обследования"
        style="width:100%;height:900px;border:0"></iframe>
```

Старый inline-виджет «ProМед Аудит» с внешним Yandex API должен быть заменён
этим iframe; иначе страница продолжает работать со старым продуктом.

## Проверка

```bash
curl -fsS https://89-108-113-189.sslip.io/api/health
curl -fsS https://gurupm.ru/preop-audit/ | grep -F '89-108-113-189.sslip.io'
systemctl status preop-check --no-pager
journalctl -u preop-check -n 50 --no-pager
```

Важно: это MVP, не клинически валидированный продукт. Публичный контур без
аутентификации обрабатывает загруженные документы; перед реальной эксплуатацией
с персональными данными нужны организационные и технические меры защиты.

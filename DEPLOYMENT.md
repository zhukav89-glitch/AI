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
| Авторизация | `/etc/preop-check/auth.env`, `/etc/preop-check/users.json` |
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
   Также требуется наличие настроенной авторизации; иначе деплой остановится
   до перезапуска сервиса.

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

## Авторизация посетителей

Приложение закрыто логином и паролем. Без действующей сессии:

- по `/` показывается только страница входа;
- `POST /api/analyze` возвращает HTTP 401;
- данные пациента недоступны.

Пароли хранятся только как PBKDF2-HMAC-SHA256 хэши (600 000 итераций).
Сессия — подписанный HMAC-SHA256 токен в cookie `preop_session` с флагами
`HttpOnly`, `SameSite=None`, `Secure`, `Partitioned` (CHIPS — отдельная
сессия для iframe на `gurupm.ru`); срок жизни по умолчанию 12 часов.
После смены пароля старые сессии пользователя перестают действовать.
Выход выполняется кнопкой «Выйти» в приложении (`POST /api/logout`).

Файлы конфигурации создаются только на сервере и не коммитятся:

```bash
install -d -m 0750 -o root -g preop /etc/preop-check
cat > /etc/preop-check/auth.env <<EOF
PREOP_SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
PREOP_USERS_FILE=/etc/preop-check/users.json
PREOP_COOKIE_SECURE=1
PREOP_SESSION_TTL=43200
EOF
chmod 0600 /etc/preop-check/auth.env
```

Первый пользователь (пароль вводится скрытно; минимум 12 символов):

```bash
/opt/preop-check/.venv/bin/python /opt/preop-check/preop_check/manage_users.py \
  set-password admin --name "Администратор"
```

Дальнейшее управление пользователями:

```bash
# добавить сотрудника или сменить пароль (старые сессии будут отозваны)
/opt/preop-check/.venv/bin/python /opt/preop-check/preop_check/manage_users.py \
  set-password doctor --name "Иванов И. И."

# список логинов
/opt/preop-check/.venv/bin/python /opt/preop-check/preop_check/manage_users.py list-users

# удалить пользователя (нельзя удалить последнего)
/opt/preop-check/.venv/bin/python /opt/preop-check/preop_check/manage_users.py delete-user doctor
```

`deploy/deploy.sh` выставляет владельцев и права: `auth.env` — `0600 root:root`,
`users.json` — `0640 root:preop`. Не задавайте общий пароль на нескольких
сотрудников: для каждого создаётся отдельная запись. Для входа через API
используется `POST /api/login` с JSON `{"username": "...", "password": "..."}`.
Частота попыток входа ограничена nginx (15 запросов/мин, burst 5).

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

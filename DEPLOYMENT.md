# Развёртывание и интеграция «ПреОпКонтроль»

## Рабочий контур

| Компонент | Адрес / расположение |
|---|---|
| Приложение | `https://89-108-113-189.sslip.io/` |
| Виджет на сайте | `https://gurupm.ru/preop-audit/` (iframe на приложение) |
| VPS | `89.108.113.189`, каталог `/opt/preop-check` |
| systemd | `preop-check.service`, пользователь `preop` |
| Локальный backend | `127.0.0.1:8080` |
| Данные | `/var/lib/preop-check/storage`, `/var/lib/preop-check/history/history.sqlite3` |
| Авторизация | `/etc/preop-check/auth.env`, `/var/lib/preop-check/auth/users.json` |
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
install -d -m 0700 -o preop -g preop /var/lib/preop-check/auth /var/lib/preop-check/history
cat > /etc/preop-check/auth.env <<EOF
PREOP_SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
PREOP_USERS_FILE=/var/lib/preop-check/auth/users.json
PREOP_COOKIE_SECURE=1
PREOP_SESSION_TTL=43200
PREOP_REGISTRATION_ENABLED=1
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
каталог `/etc/preop-check` — `0750 root:root`; каталог `auth` — `0700 preop:preop`,
`users.json` — `0660 root:preop` (сервис должен иметь возможность записывать
новые учётные записи). Не задавайте общий пароль на нескольких сотрудников:
для каждого создаётся отдельная запись. Для входа через API используется
`POST /api/login` с JSON `{"username": "...", "password": "..."}`.
Частота попыток входа ограничена nginx (15 запросов/мин, burst 5).

## Регистрация новых пользователей

На странице входа есть ссылка «Зарегистрироваться» (`/register`). Посетитель
указывает логин, отображаемое имя и пароль; после регистрации сессия создаётся
автоматически. Требования: логин 3–32 символа (латиница в нижнем регистре,
цифры, `. _ -`), пароль не короче 12 символов и не содержит логин. Логины
уникальны, пароли хранятся только как PBKDF2-хэши. Форма и API
`POST /api/register` защищены ограничением nginx: 5 запросов/мин на IP, burst 2.

Регистрацию можно отключить без изменения кода: установите
`PREOP_REGISTRATION_ENABLED=0` в `/etc/preop-check/auth.env` и перезапустите
`preop-check.service`. При отключённой регистрации `/register` и
`POST /api/register` возвращают отказ, а существующие пользователи продолжают
входить.

## Личный кабинет и история запросов

После входа в приложении доступна ссылка «Личный кабинет» (`/account`).
Кабинет показывает логин, имя, дату регистрации, историю запросов и полные
отчёты. Для истории используется локальная SQLite-база
`/var/lib/preop-check/history/history.sqlite3` (каталог `history` — `0700 preop:preop`).

### Смена пароля пользователем

В личном кабинете есть форма «Смена пароля»: текущий пароль, новый пароль и
повтор. `POST /api/account/password` (только с действующей сессией) принимает
JSON `{"current_password": "...", "new_password": "..."}`. Сервер проверяет
текущий пароль, требования к новому паролю (те же 12+ символов и три класса
символов, логин в пароле запрещён) и что новый пароль отличается от текущего.
При успехе пароль перехэшируется, старые подписанные сессии пользователя
становятся недействительными, а текущему браузеру сразу выдаётся новая cookie —
пользователь остаётся в кабинете. Попытки смены ограничены rate-limit nginx
(та же зона, что для входа: 15/мин, burst 5). Сбросить забытый пароль
по-прежнему может администратор через `manage_users.py set-password`.

- Каждый успешный `POST /api/analyze` автоматически сохраняет запись: дата/время
  (UTC), направление, операция, анестезия, дата операции, сопутствующие патологии,
  метаданные файлов (имя, тип, размер) и полный результат с `report_markdown`.
  Содержимое загруженных файлов (base64) в историю не копируется.
- `GET /api/history` возвращает только записи текущего пользователя (до 100
  последних, можно задать `?limit=`); `GET /api/history/{id}` возвращает полный
  отчёт только владельцу записи. Анонимные запросы получают 401, чужие отчёты — 404.
- В кабинете отчёт открывается по кнопке «Открыть отчёт», доступно скачивание
  `.md`. Интерфейс не использует внешние CDN.
- При удалении пользователя через `manage_users.py delete-user` его записи
  истории также удаляются (если используется путь базы по умолчанию).
- Для резервного копирования достаточно сохранить каталог `/var/lib/preop-check`
  (или как минимум `auth/users.json` и `history/history.sqlite3`).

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

## Длительная обработка сканов

На VPS один vCPU. Страница сканированного PDF обрабатывается локально
Tesseract в несколько проходов; по замеру на реальном скане это занимает
около 1,5–2 минут на страницу. Поэтому PDF на 10 сканов может обрабатываться
15–20 минут. В `deploy/nginx-preop.conf` установлены `proxy_read_timeout 3600s`
(ранее 300s, из-за чего большие запросы получали 504 Gateway Time-out) и
`send_timeout 3600s`. Интерфейс показывает счётчик прошедшего времени и
предупреждает, что вкладку закрывать не нужно.

Если клиент всё же получил тайм-аут, серверный поток может продолжить
обработку и сохранить результат в историю пользователя; после завершения
отчёт появится в личном кабинете. Повторная отправка того же большого PDF
создаст отдельную долгую задачу, поэтому сначала проверьте историю.

Важно: это MVP, не клинически валидированный продукт. Доступ закрыт паролем,
однако самостоятельная регистрация открыта всем, у кого есть ссылка; при
необходимости отключите её через `PREOP_REGISTRATION_ENABLED=0`. Перед реальной
эксплуатацией с персональными данными нужны организационные и технические меры
защиты, включая резервное копирование и управление учётными записями.

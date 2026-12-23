from __future__ import annotations

import os
import secrets
import sqlite3
import time
from functools import wraps
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import (
    Flask, abort, flash, g, has_request_context, jsonify, redirect, render_template, request, send_from_directory, session, url_for
)
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("IT_FORUM_DB", BASE_DIR.parent / "db" / "База данных форума.sqlite3"))
UPLOAD_DIR = Path(os.environ.get("IT_FORUM_UPLOAD_DIR", BASE_DIR / "uploads"))
MAX_POST_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("IT_FORUM_SECRET", "dev-only-change-this-secret")
app.config["SESSION_COOKIE_SAMESITE"] = "None"
app.config["SESSION_COOKIE_SECURE"] = True
app.config["SESSION_COOKIE_PARTITIONED"] = True
app.config["MAX_CONTENT_LENGTH"] = 22 * 1024 * 1024
app.config["PREVIEW_AUTH_ENABLED"] = os.environ.get("IT_FORUM_PREVIEW_AUTH", "0") == "1"
app.config["PREVIEW_AUTH_MAX_AGE"] = 4 * 60 * 60
PREVIEW_AUTH_SERIALIZER = URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="it-forum-preview-auth-v1")
REVOKED_PREVIEW_TOKENS = {}

SCHEMA_PATH = BASE_DIR.parent / "db" / "Схема базы данных.sql"


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def image_extension(data: bytes):
    if data[:8] == bytes.fromhex("89504e470d0a1a0a"):
        return "png"
    if data[:3] == bytes.fromhex("ffd8ff"):
        return "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def read_image_uploads(files):
    uploads = []
    for file in files:
        if not file or not file.filename:
            continue
        if len(uploads) >= MAX_POST_IMAGES:
            raise ValueError(f"Можно прикрепить не более {MAX_POST_IMAGES} изображений к одному сообщению или публикации.")
        data = file.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("Размер каждого изображения не должен превышать 5 МБ.")
        extension = image_extension(data)
        if extension is None:
            raise ValueError("Поддерживаются изображения PNG, JPEG и WebP.")
        uploads.append((data, extension))
    return uploads


def remove_uploaded_files(filenames):
    for filename in filenames:
        safe_name = Path(str(filename)).name
        if safe_name != str(filename) or not safe_name:
            continue
        try:
            (UPLOAD_DIR / safe_name).unlink(missing_ok=True)
        except OSError:
            app.logger.warning("Не удалось удалить файл изображения %s", safe_name)


def save_post_images(db, uploads, *, question_id=None, answer_id=None):
    if not uploads:
        return []
    if (question_id is None) == (answer_id is None):
        raise ValueError("Изображение должно быть привязано к вопросу или ответу.")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    saved_names = []
    owner_column = "question_id" if question_id is not None else "answer_id"
    owner_id = question_id if question_id is not None else answer_id
    image_counts = db.execute(
        f"SELECT COALESCE(MAX(position)+1,0),COUNT(*) FROM post_images WHERE {owner_column}=?", (owner_id,)
    ).fetchone()
    position, existing_count = image_counts[0], image_counts[1]
    if existing_count + len(uploads) > MAX_POST_IMAGES:
        raise ValueError(f"В публикации может быть не более {MAX_POST_IMAGES} изображений.")
    try:
        for offset, (data, extension) in enumerate(uploads):
            filename = f"{secrets.token_hex(16)}.{extension}"
            with (UPLOAD_DIR / filename).open("xb") as destination:
                destination.write(data)
            saved_names.append(filename)
            db.execute(
                "INSERT INTO post_images(question_id,answer_id,filename,position) VALUES(?,?,?,?)",
                (question_id, answer_id, filename, position + offset),
            )
        return saved_names
    except Exception:
        remove_uploaded_files(saved_names)
        raise


def save_message_images(db, uploads, message_id):
    if not uploads:
        return []
    if len(uploads) > MAX_POST_IMAGES:
        raise ValueError(f"К одному сообщению можно прикрепить не более {MAX_POST_IMAGES} изображений.")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    saved_names = []
    try:
        for position, (data, extension) in enumerate(uploads):
            filename = f"{secrets.token_hex(16)}.{extension}"
            with (UPLOAD_DIR / filename).open("xb") as destination:
                destination.write(data)
            saved_names.append(filename)
            db.execute(
                "INSERT INTO message_images(message_id,filename,position) VALUES(?,?,?)",
                (message_id, filename, position),
            )
        return saved_names
    except Exception:
        remove_uploaded_files(saved_names)
        raise


def message_images_by_message(db, message_ids):
    if not message_ids:
        return {}
    placeholders = ",".join("?" for _ in message_ids)
    rows = db.execute(
        "SELECT message_id,filename,position FROM message_images WHERE message_id IN (" + placeholders + ") "
        "ORDER BY position,id", message_ids,
    ).fetchall()
    result = {}
    for row in rows:
        result.setdefault(row["message_id"], []).append(dict(row))
    return result


def seed_demo_data(db):
    """Add a compact, repeatable demo dataset without changing existing posts/accounts."""
    demo_users = [
        ("anna_dev", "anna.demo@example.local"),
        ("sergey_db", "sergey.demo@example.local"),
        ("elena_ui", "elena.demo@example.local"),
        ("dmitry_ops", "dmitry.demo@example.local"),
        ("marina_qa", "marina.demo@example.local"),
        ("roman_git", "roman.demo@example.local"),
    ]
    for username, email in demo_users:
        existing_account = db.execute(
            "SELECT 1 FROM users WHERE username=? OR email=? LIMIT 1", (username, email)
        ).fetchone()
        if existing_account:
            continue
        db.execute(
            "INSERT INTO users(username,email,password_hash,role) VALUES(?,?,?,'user')",
            (username, email, generate_password_hash("demo12345")),
        )
    user_ids = {row["username"]: row["id"] for row in db.execute(
        "SELECT id,username FROM users WHERE username IN (" + ",".join("?" for _ in demo_users) + ")",
        [username for username, _ in demo_users],
    ).fetchall()}

    demo_tags = [
        ("Docker", "docker"), ("PostgreSQL", "postgresql"), ("CSS", "css"),
        ("Git", "git"), ("Тестирование", "testing"), ("FastAPI", "fastapi"),
        ("JavaScript", "javascript"),
    ]
    for name, slug in demo_tags:
        db.execute("INSERT OR IGNORE INTO tags(name,slug) VALUES(?,?)", (name, slug))

    sample_questions = [
        {
            "author": "anna_dev",
            "title": "Как запустить Flask и PostgreSQL через Docker Compose?",
            "body": "Собираю небольшое приложение на Flask и хочу запускать его вместе с PostgreSQL одной командой. "
                    "Как правильно связать контейнеры, задать переменные окружения и сохранить данные между перезапусками?",
            "tags": ("python", "docker", "postgresql"),
            "answers": [
                ("sergey_db", "Создайте отдельные сервисы app и db, задайте приложению DATABASE_URL по имени сервиса db, "
                             "а для Postgres подключите named volume к /var/lib/postgresql/data. Секреты храните в .env "
                             "и добавьте его в .gitignore.", True),
                ("dmitry_ops", "Для локальной разработки ещё удобно добавить healthcheck базы и depends_on с условием service_healthy.", False),
            ],
        },
        {
            "author": "sergey_db",
            "title": "Почему PostgreSQL игнорирует индекс в запросе?",
            "body": "Создал индекс по колонке created_at, но запрос всё равно выполняется медленно. "
                    "Подскажите, как проверить план выполнения и в каких случаях оптимизатор решает читать таблицу целиком?",
            "tags": ("databases", "postgresql"),
            "answers": [
                ("anna_dev", "Начните с EXPLAIN (ANALYZE, BUFFERS). Если условие выбирает значительную часть строк, "
                            "последовательное чтение может быть дешевле индекса. После массовых изменений выполните ANALYZE; "
                            "также проверьте типы сравниваемых значений и не оборачивайте индексированную колонку в функцию.", True),
            ],
        },
        {
            "author": "elena_ui",
            "title": "Как сделать адаптивную сетку карточек на CSS Grid?",
            "body": "Карточки каталога хорошо выглядят на широком экране, но на телефоне становятся слишком узкими. "
                    "Хочу автоматически менять число колонок без набора отдельных медиазапросов для каждого разрешения.",
            "tags": ("frontend", "css"),
            "answers": [
                ("marina_qa", "Попробуйте grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); и задайте контейнеру gap. "
                             "Карточки будут переноситься сами, а minmax ограничит их минимальную ширину.", True),
            ],
        },
        {
            "author": "dmitry_ops",
            "title": "После настройки firewall перестал открываться SSH",
            "body": "На Linux-сервере включил firewall, после этого соединение по SSH зависает. "
                    "Как безопасно проверить правила и не потерять доступ к удалённой машине?",
            "tags": ("linux", "networks"),
            "answers": [
                ("sergey_db", "Если у вас ещё открыта активная SSH-сессия, не закрывайте её. Проверьте статус службы sshd "
                             "и разрешите входящий порт 22/tcp до включения новых правил. Для нестандартного порта укажите "
                             "именно его; сначала проверьте конфигурацию и откройте вторую сессию.", False),
            ],
        },
        {
            "author": "marina_qa",
            "title": "Как тестировать Flask API с временной базой SQLite?",
            "body": "Нужны интеграционные тесты маршрутов, которые не меняют рабочую базу. "
                    "Как создать отдельную SQLite-базу на время теста и очистить её после завершения?",
            "tags": ("python", "testing", "databases"),
            "answers": [
                ("anna_dev", "Передайте приложению тестовый путь к базе через конфигурацию или переменную окружения, "
                            "создайте схему в setUp/fixture и используйте временный каталог. В Flask удобно включить TESTING, "
                            "создать test_client и закрывать соединение в teardown.", True),
            ],
        },
        {
            "author": "roman_git",
            "title": "Как отменить последний коммит Git, сохранив изменения?",
            "body": "Случайно создал коммит до проверки файлов. Нужно убрать коммит, оставить изменения в рабочем дереве "
                    "и затем добавить только нужные файлы. Какую команду выбрать?",
            "tags": ("git",),
            "answers": [
                ("dmitry_ops", "Если коммит ещё не отправлен, git reset --soft HEAD~1 уберёт его, оставив изменения "
                             "в индексе. Если нужно оставить изменения только в рабочем каталоге, используйте --mixed. "
                             "Для уже опубликованного коммита безопаснее git revert.", True),
            ],
        },
        {
            "author": "anna_dev",
            "title": "FastAPI возвращает 422 при отправке JSON",
            "body": "Маршрут ожидает модель с несколькими полями, но запрос из клиента получает статус 422. "
                    "Какие детали тела запроса и схемы стоит проверить в первую очередь?",
            "tags": ("fastapi", "python"),
            "answers": [],
        },
        {
            "author": "elena_ui",
            "title": "Почему SVG-иконка смещается внутри круглой кнопки?",
            "body": "Иконка в кнопке визуально уходит вверх и влево, хотя у кнопки одинаковые ширина и высота. "
                    "Как выровнять её по центру и учесть внутренние поля SVG?",
            "tags": ("frontend", "css"),
            "answers": [],
        },
    ]

    for sample in sample_questions:
        author_id = user_ids.get(sample["author"])
        if author_id is None:
            continue
        question = db.execute(
            "SELECT id FROM questions WHERE user_id=? AND title=?", (author_id, sample["title"])
        ).fetchone()
        is_new = question is None
        if is_new:
            cursor = db.execute(
                "INSERT INTO questions(user_id,title,body) VALUES(?,?,?)",
                (author_id, sample["title"], sample["body"]),
            )
            question_id = cursor.lastrowid
        else:
            question_id = question["id"]

        for slug in sample["tags"]:
            tag = db.execute("SELECT id FROM tags WHERE slug=?", (slug,)).fetchone()
            if tag:
                db.execute("INSERT OR IGNORE INTO question_tags(question_id,tag_id) VALUES(?,?)",
                           (question_id, tag["id"]))

        if is_new:
            accepted_answer_id = None
            for responder_name, answer_body, is_accepted in sample["answers"]:
                responder_id = user_ids.get(responder_name)
                if responder_id is None or responder_id == author_id:
                    continue
                answer_cursor = db.execute(
                    "INSERT INTO answers(question_id,user_id,body) VALUES(?,?,?)",
                    (question_id, responder_id, answer_body),
                )
                if is_accepted and accepted_answer_id is None:
                    accepted_answer_id = answer_cursor.lastrowid
            if accepted_answer_id:
                db.execute("UPDATE questions SET accepted_answer_id=? WHERE id=?",
                           (accepted_answer_id, question_id))

    # A ready-made conversation lets demo users explore the messenger without changing real chats.
    sender_id = user_ids.get("anna_dev")
    recipient_id = user_ids.get("sergey_db")
    if sender_id and recipient_id:
        invite = db.execute(
            "SELECT id FROM dm_invites WHERE sender_id=? AND recipient_id=? AND status='accepted' LIMIT 1",
            (sender_id, recipient_id),
        ).fetchone()
        if invite is None:
            cursor = db.execute(
                "INSERT INTO dm_invites(sender_id,recipient_id,note,status,sender_accepted,recipient_accepted) "
                "VALUES(?,?,?,'accepted',1,1)",
                (sender_id, recipient_id, "Демо-переписка форума."),
            )
            invite_id = cursor.lastrowid
        else:
            invite_id = invite["id"]
        conversation = db.execute("SELECT id FROM conversations WHERE invite_id=?", (invite_id,)).fetchone()
        if conversation is None:
            conversation_id = db.execute("INSERT INTO conversations(invite_id) VALUES(?)", (invite_id,)).lastrowid
        else:
            conversation_id = conversation["id"]
        if db.execute("SELECT 1 FROM messages WHERE conversation_id=? LIMIT 1", (conversation_id,)).fetchone() is None:
            db.execute("INSERT INTO messages(conversation_id,sender_id,body) VALUES(?,?,?)",
                       (conversation_id, sender_id, "Привет! Я добавила пример Docker Compose для Flask и PostgreSQL — посмотри вопрос в ленте."))
            db.execute("INSERT INTO messages(conversation_id,sender_id,body) VALUES(?,?,?)",
                       (conversation_id, recipient_id, "Уже посмотрел, спасибо! Добавил пояснение про healthcheck и постоянный том для базы."))


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        user_columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
        if "is_banned" not in user_columns:
            db.execute("ALTER TABLE users ADD COLUMN is_banned INTEGER NOT NULL DEFAULT 0 CHECK(is_banned IN (0,1))")
            user_columns.add("is_banned")

        # Keep existing accounts and forum data while retiring the optional rank/vote features.
        if {"rank_id", "reputation"} & user_columns:
            db.commit()
            db.execute("PRAGMA foreign_keys = OFF")
            try:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE users_simplified (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE CHECK(length(username) BETWEEN 3 AND 30),
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
                    is_banned INTEGER NOT NULL DEFAULT 0 CHECK(is_banned IN (0,1)),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""")
                db.execute("""INSERT INTO users_simplified
                    (id,username,email,password_hash,role,is_banned,created_at)
                    SELECT id,username,email,password_hash,role,is_banned,created_at FROM users""")
                db.execute("DROP TABLE users")
                db.execute("ALTER TABLE users_simplified RENAME TO users")
                db.execute("DROP TABLE IF EXISTS votes")
                db.execute("DROP TABLE IF EXISTS ranks")
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.execute("PRAGMA foreign_keys = ON")
        else:
            db.execute("DROP TABLE IF EXISTS votes")
            db.execute("DROP TABLE IF EXISTS ranks")

        invite_columns = {row["name"] for row in db.execute("PRAGMA table_info(dm_invites)")}
        if "sender_accepted" not in invite_columns:
            db.execute("ALTER TABLE dm_invites ADD COLUMN sender_accepted INTEGER NOT NULL DEFAULT 0 CHECK(sender_accepted IN (0,1))")
        if "recipient_accepted" not in invite_columns:
            db.execute("ALTER TABLE dm_invites ADD COLUMN recipient_accepted INTEGER NOT NULL DEFAULT 0 CHECK(recipient_accepted IN (0,1))")
        # A sender has already consented by initiating the invite. Keep old two-step
        # invitations compatible, but open chats immediately after recipient acceptance.
        db.execute("UPDATE dm_invites SET sender_accepted=1 WHERE status='pending'")
        db.execute("UPDATE dm_invites SET status='accepted',sender_accepted=1 WHERE status='pending' AND recipient_accepted=1")
        db.execute("UPDATE dm_invites SET sender_accepted=1,recipient_accepted=1 WHERE status='accepted'")
        db.execute("INSERT OR IGNORE INTO conversations(invite_id) SELECT id FROM dm_invites WHERE status='accepted'")
        for name, slug in [
            ("Python", "python"), ("Django", "django"), ("Базы данных", "databases"),
            ("C", "c"), ("Frontend", "frontend"), ("Сети", "networks"),
            ("Алгоритмы", "algorithms"), ("Linux", "linux")
        ]:
            db.execute("INSERT OR IGNORE INTO tags(name,slug) VALUES(?,?)", (name, slug))

        if os.environ.get("IT_FORUM_SEED_DEMO", "1") == "1" and db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            for username, email, password, role in [
                ("moderator", "moderator@example.local", "moderator123", "admin"),
                ("irina", "irina@example.local", "demo12345", "user"),
                ("max", "max@example.local", "demo12345", "user"),
            ]:
                db.execute(
                    "INSERT OR IGNORE INTO users(username,email,password_hash,role) VALUES(?,?,?,?)",
                    (username, email, generate_password_hash(password), role),
                )
            user_ids = {row["username"]: row["id"] for row in db.execute("SELECT id,username FROM users")}
            if db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0:
                irina_id = user_ids["irina"]
                max_id = user_ids["max"]
                db.execute("INSERT INTO questions(user_id,title,body) VALUES(?,?,?)", (
                    irina_id, "Как создать виртуальное окружение Python?",
                    "У меня несколько проектов на Python. Как изолировать библиотеки каждого проекта, "
                    "чтобы установки не конфликтовали между собой? Нужны пример команд и пояснение."
                ))
                q1 = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                python_tag = db.execute("SELECT id FROM tags WHERE slug='python'").fetchone()[0]
                db.execute("INSERT INTO question_tags(question_id,tag_id) VALUES(?,?)", (q1, python_tag))
                db.execute("INSERT INTO answers(question_id,user_id,body) VALUES(?,?,?)", (
                    q1, max_id, "В папке проекта выполните python -m venv .venv. Затем активируйте окружение "
                    "и устанавливайте пакеты через python -m pip. Для каждого проекта создавайте своё окружение."
                ))
                a1 = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                db.execute("UPDATE questions SET accepted_answer_id=? WHERE id=?", (a1, q1))
                db.execute("INSERT INTO questions(user_id,title,body) VALUES(?,?,?)", (
                    max_id, "Почему Django не подключается к SQLite?",
                    "После запуска приложения появляется сообщение об ошибке соединения. "
                    "Проверил имя файла базы, но не понимаю, где ещё искать причину."
                ))
                q2 = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                django_tag = db.execute("SELECT id FROM tags WHERE slug='django'").fetchone()[0]
                db.execute("INSERT INTO question_tags(question_id,tag_id) VALUES(?,?)", (q2, django_tag))
                db.execute("INSERT INTO dm_invites(sender_id,recipient_id,note,sender_accepted) VALUES(?,?,?,1)", (
                    irina_id, max_id, "Здравствуйте! Можно уточнить детали настройки окружения?"
                ))
        if os.environ.get("IT_FORUM_SEED_DEMO", "1") == "1":
            seed_demo_data(db)
        db.commit()
    db.close()


def current_user():
    return getattr(g, "user", None)


def make_preview_auth_token(user_id):
    return PREVIEW_AUTH_SERIALIZER.dumps({"uid": int(user_id)})


def append_preview_auth(url, token, welcome):
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({"auth": token, "welcome": welcome})
    return urlunsplit(("", "", parts.path or "/", urlencode(query), parts.fragment))


@app.url_defaults
def preserve_preview_auth(endpoint, values):
    if not app.config["PREVIEW_AUTH_ENABLED"] or endpoint == "static" or not has_request_context():
        return
    token = getattr(g, "preview_auth_token", None)
    if token and not values.get("auth"):
        values["auth"] = token


@app.before_request
def load_user():
    now = time.time()
    expired_tokens = [token for token, revoked_at in REVOKED_PREVIEW_TOKENS.items()
                      if now - revoked_at > app.config["PREVIEW_AUTH_MAX_AGE"]]
    for token in expired_tokens:
        REVOKED_PREVIEW_TOKENS.pop(token, None)

    uid = session.get("user_id")
    g.preview_auth_token = None
    if app.config["PREVIEW_AUTH_ENABLED"]:
        token = request.values.get("auth", "").strip()
        if token and token not in REVOKED_PREVIEW_TOKENS:
            try:
                payload = PREVIEW_AUTH_SERIALIZER.loads(
                    token, max_age=app.config["PREVIEW_AUTH_MAX_AGE"]
                )
                if isinstance(payload, dict):
                    token_uid = int(payload.get("uid", 0))
                    if token_uid > 0:
                        uid = token_uid
                        g.preview_auth_token = token
            except (BadSignature, TypeError, ValueError):
                pass

    user = get_db().execute(
        "SELECT * FROM users WHERE id=?",
        (uid,),
    ).fetchone() if uid else None
    if user and user["is_banned"]:
        if g.preview_auth_token:
            REVOKED_PREVIEW_TOKENS[g.preview_auth_token] = now
        session.clear()
        g.preview_auth_token = None
        g.user = None
        flash("Ваш аккаунт заблокирован администратором.", "error")
    else:
        g.user = user
        g.unread_message_count = 0
        g.unread_answer_count = 0
        g.unread_invite_count = 0
        if user:
            refresh_unread_counts(get_db(), user["id"])


@app.after_request
def set_preview_auth_headers(response):
    if app.config["PREVIEW_AUTH_ENABLED"]:
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
    return response


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            flash("Для этого действия сначала войдите в аккаунт.", "warning")
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapped


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapped(*args, **kwargs):
        if current_user()["role"] != "admin":
            abort(403)
        return fn(*args, **kwargs)
    return wrapped


def validate_text(value: str, minimum: int, maximum: int, label: str) -> str:
    value = (value or "").strip()
    if len(value) < minimum:
        raise ValueError(f"Поле «{label}»: введите не менее {minimum} символов.")
    if len(value) > maximum:
        raise ValueError(f"Поле «{label}»: максимум {maximum} символов.")
    return value


def create_notification(db, user_id, kind, summary, *, actor_id=None,
                        question_id=None, conversation_id=None, invite_id=None):
    if not user_id or actor_id == user_id:
        return None
    summary = (summary or "").strip()[:500]
    if not summary:
        return None
    cursor = db.execute(
        "INSERT INTO notifications(user_id,actor_id,kind,question_id,conversation_id,invite_id,summary) "
        "VALUES(?,?,?,?,?,?,?)",
        (user_id, actor_id, kind, question_id, conversation_id, invite_id, summary),
    )
    return cursor.lastrowid


def refresh_unread_counts(db, user_id):
    counts = db.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind='message' THEN 1 ELSE 0 END),0) AS messages, "
        "COALESCE(SUM(CASE WHEN kind='answer' THEN 1 ELSE 0 END),0) AS answers, "
        "COALESCE(SUM(CASE WHEN kind='invite' THEN 1 ELSE 0 END),0) AS invites "
        "FROM notifications WHERE user_id=? AND is_read=0", (user_id,)
    ).fetchone()
    g.unread_message_count = counts["messages"]
    g.unread_answer_count = counts["answers"]
    g.unread_invite_count = counts["invites"]


def mark_notifications_read(db, user_id, kind, target_id):
    target_columns = {"answer": "question_id", "message": "conversation_id"}
    column = target_columns.get(kind)
    if column is None:
        raise ValueError("Неизвестный тип уведомления.")
    db.execute(
        f"UPDATE notifications SET is_read=1 WHERE user_id=? AND kind=? AND {column}=? AND is_read=0",
        (user_id, kind, target_id),
    )
    db.commit()
    refresh_unread_counts(db, user_id)


def clear_unavailable_answer_notifications(db, question_id):
    """Drop unread answer notices when their question or all visible answers disappear."""
    question = db.execute("SELECT is_hidden FROM questions WHERE id=?", (question_id,)).fetchone()
    has_visible_answer = db.execute(
        "SELECT 1 FROM answers WHERE question_id=? AND is_hidden=0 LIMIT 1", (question_id,)
    ).fetchone()
    if question is None or question["is_hidden"] or has_visible_answer is None:
        db.execute(
            "DELETE FROM notifications WHERE kind='answer' AND question_id=? AND is_read=0",
            (question_id,),
        )


def mark_resolved_invite_notifications_read(db, user_id, invite_id=None):
    """Clear accepted/rejected invite notices after the participant opens the inbox or chat."""
    db.execute(
        "UPDATE notifications SET is_read=1 "
        "WHERE user_id=? AND kind='invite' AND is_read=0 AND invite_id IN ("
        "SELECT i.id FROM dm_invites i "
        "WHERE i.status IN ('accepted','rejected') AND (i.sender_id=? OR i.recipient_id=?) "
        "AND (? IS NULL OR i.id=?))",
        (user_id, user_id, user_id, invite_id, invite_id),
    )
    db.commit()
    refresh_unread_counts(db, user_id)


def make_tag_slug(name: str) -> str:
    return "-".join("".join(ch.lower() if ch.isalnum() else " " for ch in name).split())


def prepare_tag_suggestion(db, raw_name, raw_reason, selected_tag_ids):
    name = (raw_name or "").strip()
    reason = (raw_reason or "").strip()
    if not name:
        if reason:
            raise ValueError("Укажите название нового тега.")
        return selected_tag_ids, None, None

    name = validate_text(name, 2, 30, "новый тег")
    slug = make_tag_slug(name)
    if not slug:
        raise ValueError("Название тега должно содержать буквы или цифры.")

    existing_tag = db.execute("SELECT id,name FROM tags WHERE slug=?", (slug,)).fetchone()
    if existing_tag:
        if existing_tag["id"] not in selected_tag_ids:
            if len(selected_tag_ids) >= 5:
                raise ValueError("Для уже существующего тега освободите одно место: к вопросу можно привязать не более 5 тегов.")
            selected_tag_ids = [*selected_tag_ids, existing_tag["id"]]
        return selected_tag_ids, None, f"Тег «{existing_tag['name']}» уже есть — он будет привязан к вопросу."

    if len(selected_tag_ids) >= 5:
        raise ValueError("Оставьте свободное место для нового тега: к вопросу можно привязать не более 5 тегов.")
    reason = validate_text(reason, 5, 300, "пояснение к предложению")
    return selected_tag_ids, {"name": name, "slug": slug, "reason": reason}, None


def create_tag_request(db, question_id, requester_id, suggestion):
    if suggestion is None:
        return False
    duplicate = db.execute(
        "SELECT id FROM tag_requests WHERE question_id=? AND slug=? AND status='pending'",
        (question_id, suggestion["slug"]),
    ).fetchone()
    if duplicate:
        return False
    another_pending = db.execute(
        "SELECT id FROM tag_requests WHERE question_id=? AND status='pending' LIMIT 1", (question_id,)
    ).fetchone()
    if another_pending:
        raise ValueError("По этому вопросу уже есть предложение тега на рассмотрении.")
    db.execute(
        "INSERT INTO tag_requests(question_id,requester_id,name,slug,reason) VALUES(?,?,?,?,?)",
        (question_id, requester_id, suggestion["name"], suggestion["slug"], suggestion["reason"]),
    )
    return True


def attach_tag_to_question(db, question_id, tag_id):
    exists = db.execute(
        "SELECT 1 FROM question_tags WHERE question_id=? AND tag_id=?", (question_id, tag_id)
    ).fetchone()
    if exists:
        return False
    tag_count = db.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=?", (question_id,)).fetchone()[0]
    if tag_count >= 5:
        raise ValueError("У вопроса уже 5 тегов. Удалите один тег и повторите действие.")
    db.execute("INSERT INTO question_tags(question_id,tag_id) VALUES(?,?)", (question_id, tag_id))
    return True


def question_tags(db, question_id):
    return db.execute(
        "SELECT t.id,t.name,t.slug FROM tags t JOIN question_tags qt ON qt.tag_id=t.id "
        "WHERE qt.question_id=? ORDER BY t.name", (question_id,)
    ).fetchall()


def get_question_or_404(question_id: int):
    question = get_db().execute(
        "SELECT q.*,u.username "
        "FROM questions q JOIN users u ON u.id=q.user_id "
        "WHERE q.id=?", (question_id,)
    ).fetchone()
    if question is None:
        abort(404)
    if question["is_hidden"] and (current_user() is None or current_user()["role"] != "admin"):
        abort(404)
    return question


@app.get("/uploads/<filename>")
def post_image(filename):
    if Path(filename).name != filename:
        abort(404)
    image = get_db().execute(
        "SELECT q.is_hidden AS question_hidden,a.is_hidden AS answer_hidden,aq.is_hidden AS answer_question_hidden "
        "FROM post_images pi LEFT JOIN questions q ON q.id=pi.question_id "
        "LEFT JOIN answers a ON a.id=pi.answer_id "
        "LEFT JOIN questions aq ON aq.id=a.question_id WHERE pi.filename=?", (filename,)
    ).fetchone()
    if image is None:
        abort(404)
    if current_user() is None or current_user()["role"] != "admin":
        if image["question_hidden"] or image["answer_hidden"] or image["answer_question_hidden"]:
            abort(404)
    response = send_from_directory(UPLOAD_DIR, filename, conditional=True)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.get("/message-images/<filename>")
@login_required
def message_image(filename):
    if Path(filename).name != filename:
        abort(404)
    visible = get_db().execute(
        "SELECT 1 FROM message_images mi JOIN messages m ON m.id=mi.message_id "
        "JOIN conversations c ON c.id=m.conversation_id JOIN dm_invites i ON i.id=c.invite_id "
        "WHERE mi.filename=? AND (i.sender_id=? OR i.recipient_id=?)",
        (filename, current_user()["id"], current_user()["id"]),
    ).fetchone()
    if visible is None:
        abort(404)
    response = send_from_directory(UPLOAD_DIR, filename, conditional=True)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.route("/")
def index():
    db = get_db()
    search = request.args.get("q", "").strip()[:100]
    tags = db.execute("SELECT * FROM tags ORDER BY name").fetchall()
    available_slugs = {row["slug"] for row in tags}
    requested_tags = list(dict.fromkeys(
        value.strip()[:80] for value in request.args.getlist("tag") if value.strip()[:80]
    ))[:20]
    invalid_tag_filter = any(value not in available_slugs for value in requested_tags)
    selected_tags = [value for value in requested_tags if value in available_slugs]
    where = ["q.is_hidden=0"]
    if invalid_tag_filter:
        where.append("0")
    params = []
    if search:
        where.append("(q.title LIKE ? OR q.body LIKE ?)")
        params += [f"%{search}%", f"%{search}%"]
    for selected_tag in selected_tags:
        where.append("EXISTS (SELECT 1 FROM question_tags qt JOIN tags t ON t.id=qt.tag_id "
                     "WHERE qt.question_id=q.id AND t.slug=?)")
        params.append(selected_tag)
    questions = db.execute(
        "SELECT q.id,q.user_id,q.title,q.body,q.created_at,u.username,"
        "(SELECT COUNT(*) FROM answers a WHERE a.question_id=q.id AND a.is_hidden=0) AS answer_count,"
        "q.accepted_answer_id "
        "FROM questions q JOIN users u ON u.id=q.user_id WHERE "
        + " AND ".join(where) + " ORDER BY q.created_at DESC,q.id DESC LIMIT 100", params
    ).fetchall()
    tag_map = {}
    question_ids = [question["id"] for question in questions]
    if question_ids:
        placeholders = ",".join("?" for _ in question_ids)
        rows = db.execute(
            "SELECT qt.question_id,t.id,t.name,t.slug FROM question_tags qt "
            "JOIN tags t ON t.id=qt.tag_id WHERE qt.question_id IN (" + placeholders + ") ORDER BY t.name",
            question_ids,
        ).fetchall()
        for row in rows:
            tag_map.setdefault(row["question_id"], []).append(row)
    questions = [{**dict(question), "tags": tag_map.get(question["id"], [])} for question in questions]
    return render_template("index.html", questions=questions, tags=tags, search=search,
                           selected_tags=selected_tags)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        db = get_db()
        try:
            username = validate_text(request.form.get("username"), 3, 30, "имя пользователя")
            email = validate_text(request.form.get("email"), 5, 120, "почта").lower()
            password = request.form.get("password", "")
            if "@" not in email or "." not in email.split("@")[-1]:
                raise ValueError("Введите корректный адрес электронной почты.")
            if len(password) < 8:
                raise ValueError("Пароль должен содержать не менее 8 символов.")
            cur = db.execute(
                "INSERT INTO users(username,email,password_hash) VALUES(?,?,?)",
                (username, email, generate_password_hash(password)),
            )
            db.commit()
            session.clear()
            session["user_id"] = cur.lastrowid
            if app.config["PREVIEW_AUTH_ENABLED"]:
                g.preview_auth_token = make_preview_auth_token(cur.lastrowid)
                return redirect(url_for("index", welcome="registered"))
            flash("Аккаунт создан. Добро пожаловать на форум!", "success")
            return redirect(url_for("index"))
        except ValueError as exc:
            flash(str(exc), "error")
        except sqlite3.IntegrityError:
            flash("Такое имя пользователя или адрес почты уже зарегистрированы.", "error")
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        user = get_db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            if user["is_banned"]:
                flash("Ваш аккаунт заблокирован администратором.", "error")
                return render_template("login.html")
            session.clear()
            session["user_id"] = user["id"]
            next_url = request.args.get("next", "")
            if app.config["PREVIEW_AUTH_ENABLED"]:
                g.preview_auth_token = make_preview_auth_token(user["id"])
                if next_url.startswith("/") and not next_url.startswith("//"):
                    return redirect(append_preview_auth(next_url, g.preview_auth_token, "1"))
                return redirect(url_for("index", welcome="1"))
            flash(f"Вход выполнен: {user['username']}.", "success")
            return redirect(next_url if next_url.startswith("/") and not next_url.startswith("//") else url_for("index"))
        flash("Не удалось войти: проверьте имя пользователя и пароль.", "error")
    return render_template("login.html")


@app.post("/logout")
def logout():
    token = getattr(g, "preview_auth_token", None)
    if app.config["PREVIEW_AUTH_ENABLED"] and token:
        REVOKED_PREVIEW_TOKENS[token] = time.time()
    session.clear()
    g.preview_auth_token = None
    if app.config["PREVIEW_AUTH_ENABLED"]:
        return redirect(url_for("index", welcome="signed-out"))
    flash("Вы вышли из аккаунта.", "info")
    return redirect(url_for("index"))


@app.route("/ask", methods=["GET", "POST"])
@login_required
def ask():
    db = get_db()
    saved_image_names = []
    if request.method == "POST":
        try:
            title = validate_text(request.form.get("title"), 8, 120, "заголовок")
            body = validate_text(request.form.get("body"), 20, 5000, "описание")
            tag_ids = list(dict.fromkeys(int(x) for x in request.form.getlist("tags") if x.isdigit()))
            if len(tag_ids) > 5:
                raise ValueError("Можно выбрать не более 5 тегов.")
            if tag_ids:
                existing = db.execute(
                    f"SELECT COUNT(*) AS n FROM tags WHERE id IN ({','.join('?' for _ in tag_ids)})", tag_ids
                ).fetchone()["n"]
                if existing != len(tag_ids):
                    raise ValueError("Один из выбранных тегов не найден.")
            tag_ids, suggestion, suggestion_notice = prepare_tag_suggestion(
                db, request.form.get("suggested_tag"), request.form.get("tag_reason"), tag_ids
            )
            if not tag_ids and suggestion is None:
                raise ValueError("Выберите тег или предложите новый модератору.")
            uploads = read_image_uploads(request.files.getlist("images"))
            cur = db.execute("INSERT INTO questions(user_id,title,body) VALUES(?,?,?)",
                             (current_user()["id"], title, body))
            qid = cur.lastrowid
            db.executemany("INSERT INTO question_tags(question_id,tag_id) VALUES(?,?)",
                           [(qid, tid) for tid in tag_ids])
            request_created = create_tag_request(db, qid, current_user()["id"], suggestion)
            saved_image_names = save_post_images(db, uploads, question_id=qid)
            db.commit()
            flash("Вопрос опубликован.", "success")
            if suggestion_notice:
                flash(suggestion_notice, "info")
            elif suggestion and request_created:
                flash("Предложение нового тега отправлено модератору на проверку.", "info")
            elif suggestion:
                flash("Такое предложение для этого вопроса уже ожидает проверки.", "info")
            return redirect(url_for("question", question_id=qid))
        except (ValueError, sqlite3.IntegrityError, OSError) as exc:
            db.rollback()
            remove_uploaded_files(saved_image_names)
            flash(str(exc) or "Не удалось сохранить вопрос.", "error")
    selected_tag_ids = list(dict.fromkeys(
        int(value) for value in request.form.getlist("tags") if value.isdigit()
    ))
    return render_template(
        "ask.html",
        tags=db.execute("SELECT * FROM tags ORDER BY name").fetchall(),
        selected_tag_ids=selected_tag_ids,
        suggested_tag_value=request.form.get("suggested_tag", ""),
        tag_reason_value=request.form.get("tag_reason", ""),
    )


@app.route("/question/<int:question_id>", methods=["GET", "POST"])
def question(question_id):
    db = get_db()
    q = get_question_or_404(question_id)
    if current_user() and current_user()["id"] == q["user_id"]:
        mark_notifications_read(db, current_user()["id"], "answer", question_id)
    saved_image_names = []
    if request.method == "POST":
        if current_user() is None:
            flash("Войдите в аккаунт, чтобы добавить ответ.", "warning")
            return redirect(url_for("login"))
        try:
            body = validate_text(request.form.get("body"), 5, 3000, "ответ")
            uploads = read_image_uploads(request.files.getlist("images"))
            cur = db.execute("INSERT INTO answers(question_id,user_id,body) VALUES(?,?,?)",
                             (question_id, current_user()["id"], body))
            answer_id = cur.lastrowid
            saved_image_names = save_post_images(db, uploads, answer_id=answer_id)
            if not q["is_hidden"]:
                create_notification(
                    db, q["user_id"], "answer",
                    f"Новый ответ от {current_user()['username']} на ваш вопрос «{q['title']}».",
                    actor_id=current_user()["id"], question_id=question_id,
                )
            db.commit()
            flash("Ответ добавлен.", "success")
            return redirect(url_for("question", question_id=question_id) + f"#answer-{answer_id}")
        except (ValueError, sqlite3.IntegrityError, OSError) as exc:
            db.rollback()
            remove_uploaded_files(saved_image_names)
            flash(str(exc) or "Не удалось сохранить ответ.", "error")
    answer_rows = db.execute(
        "SELECT a.*,u.username "
        "FROM answers a JOIN users u ON u.id=a.user_id "
        "WHERE a.question_id=? AND a.is_hidden=0 ORDER BY (a.id=? ) DESC,a.created_at ASC",
        (question_id, q["accepted_answer_id"] or -1),
    ).fetchall()
    answer_images = {}
    answer_ids = [row["id"] for row in answer_rows]
    if answer_ids:
        placeholders = ",".join("?" for _ in answer_ids)
        rows = db.execute(
            "SELECT answer_id,filename FROM post_images WHERE answer_id IN (" + placeholders + ") ORDER BY position,id",
            answer_ids,
        ).fetchall()
        for row in rows:
            answer_images.setdefault(row["answer_id"], []).append(row)
    answers = [{**dict(row), "images": answer_images.get(row["id"], [])} for row in answer_rows]
    question_images = db.execute(
        "SELECT filename FROM post_images WHERE question_id=? ORDER BY position,id", (question_id,)
    ).fetchall()
    tag_requests = []
    if current_user() and (q["user_id"] == current_user()["id"] or current_user()["role"] == "admin"):
        tag_requests = db.execute(
            "SELECT tr.*,resolved.name AS resolved_tag_name FROM tag_requests tr "
            "LEFT JOIN tags resolved ON resolved.id=tr.resolved_tag_id "
            "WHERE tr.question_id=? ORDER BY tr.created_at DESC,tr.id DESC", (question_id,)
        ).fetchall()
    return render_template("question.html", q=q, tags=question_tags(db, question_id),
                           question_images=question_images, answers=answers,
                           tag_requests=tag_requests)


@app.route("/question/<int:question_id>/edit", methods=["GET", "POST"])
@login_required
def edit_question(question_id):
    db = get_db()
    q = get_question_or_404(question_id)
    if q["user_id"] != current_user()["id"] and current_user()["role"] != "admin":
        abort(403)
    saved_image_names = []
    if request.method == "POST":
        try:
            title = validate_text(request.form.get("title"), 8, 120, "заголовок")
            body = validate_text(request.form.get("body"), 20, 5000, "описание")
            tag_ids = list(dict.fromkeys(int(x) for x in request.form.getlist("tags") if x.isdigit()))
            if len(tag_ids) > 5:
                raise ValueError("Можно выбрать не более 5 тегов.")
            if tag_ids:
                existing = db.execute(
                    f"SELECT COUNT(*) AS n FROM tags WHERE id IN ({','.join('?' for _ in tag_ids)})", tag_ids
                ).fetchone()["n"]
                if existing != len(tag_ids):
                    raise ValueError("Один из выбранных тегов не найден.")
            tag_ids, suggestion, suggestion_notice = prepare_tag_suggestion(
                db, request.form.get("suggested_tag"), request.form.get("tag_reason"), tag_ids
            )
            pending_request = db.execute(
                "SELECT 1 FROM tag_requests WHERE question_id=? AND status='pending' LIMIT 1", (question_id,)
            ).fetchone()
            if pending_request and len(tag_ids) >= 5:
                raise ValueError("Оставьте свободное место для тега, который ожидает модерации.")
            if not tag_ids and suggestion is None and pending_request is None:
                raise ValueError("Выберите тег или предложите новый модератору.")
            uploads = read_image_uploads(request.files.getlist("images"))
            db.execute("UPDATE questions SET title=?,body=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                       (title, body, question_id))
            db.execute("DELETE FROM question_tags WHERE question_id=?", (question_id,))
            db.executemany("INSERT INTO question_tags(question_id,tag_id) VALUES(?,?)",
                           [(question_id, tid) for tid in tag_ids])
            request_created = create_tag_request(db, question_id, current_user()["id"], suggestion)
            saved_image_names = save_post_images(db, uploads, question_id=question_id)
            db.commit()
            flash("Вопрос обновлён.", "success")
            if suggestion_notice:
                flash(suggestion_notice, "info")
            elif suggestion and request_created:
                flash("Предложение нового тега отправлено модератору на проверку.", "info")
            elif suggestion:
                flash("Такое предложение для этого вопроса уже ожидает проверки.", "info")
            return redirect(url_for("question", question_id=question_id))
        except (ValueError, sqlite3.IntegrityError, OSError) as exc:
            db.rollback()
            remove_uploaded_files(saved_image_names)
            flash(str(exc) or "Не удалось сохранить изменения.", "error")
    existing_images = db.execute(
        "SELECT filename FROM post_images WHERE question_id=? ORDER BY position,id", (question_id,)
    ).fetchall()
    selected_tag_ids = (
        list(dict.fromkeys(int(value) for value in request.form.getlist("tags") if value.isdigit()))
        if request.method == "POST"
        else [t["id"] for t in question_tags(db, question_id)]
    )
    return render_template(
        "ask.html",
        tags=db.execute("SELECT * FROM tags ORDER BY name").fetchall(),
        q=q,
        selected_tag_ids=selected_tag_ids,
        existing_images=existing_images,
        suggested_tag_value=request.form.get("suggested_tag", ""),
        tag_reason_value=request.form.get("tag_reason", ""),
    )


@app.post("/question/<int:question_id>/delete")
@login_required
def delete_question(question_id):
    db = get_db()
    q = get_question_or_404(question_id)
    if q["user_id"] != current_user()["id"] and current_user()["role"] != "admin":
        abort(403)
    filenames = db.execute(
        "SELECT filename FROM post_images WHERE question_id=? OR answer_id IN "
        "(SELECT id FROM answers WHERE question_id=?)", (question_id, question_id)
    ).fetchall()
    db.execute("DELETE FROM questions WHERE id=?", (question_id,))
    db.commit()
    remove_uploaded_files([row["filename"] for row in filenames])
    flash("Вопрос удалён.", "info")
    return redirect(url_for("index"))


@app.post("/question/<int:question_id>/accept/<int:answer_id>")
@login_required
def accept_answer(question_id, answer_id):
    db = get_db()
    q = get_question_or_404(question_id)
    if q["user_id"] != current_user()["id"]:
        abort(403)
    answer = db.execute("SELECT * FROM answers WHERE id=? AND question_id=? AND is_hidden=0",
                        (answer_id, question_id)).fetchone()
    if answer is None:
        abort(404)
    old_answer_id = q["accepted_answer_id"]
    if old_answer_id == answer_id:
        db.execute("UPDATE questions SET accepted_answer_id=NULL WHERE id=?", (question_id,))
    else:
        db.execute("UPDATE questions SET accepted_answer_id=? WHERE id=?", (answer_id, question_id))
    db.commit()
    flash("Отметка полезного ответа обновлена.", "success")
    return redirect(url_for("question", question_id=question_id))


@app.post("/answer/<int:answer_id>/edit")
@login_required
def edit_answer(answer_id):
    db = get_db()
    answer = db.execute("SELECT * FROM answers WHERE id=?", (answer_id,)).fetchone()
    if answer is None:
        abort(404)
    if answer["user_id"] != current_user()["id"] and current_user()["role"] != "admin":
        abort(403)
    saved_image_names = []
    try:
        body = validate_text(request.form.get("body"), 5, 3000, "ответ")
        uploads = read_image_uploads(request.files.getlist("images"))
        db.execute("UPDATE answers SET body=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (body, answer_id))
        saved_image_names = save_post_images(db, uploads, answer_id=answer_id)
        db.commit()
        flash("Ответ обновлён.", "success")
    except (ValueError, sqlite3.IntegrityError, OSError) as exc:
        db.rollback()
        remove_uploaded_files(saved_image_names)
        flash(str(exc) or "Не удалось сохранить ответ.", "error")
    return redirect(url_for("question", question_id=answer["question_id"]))


@app.post("/answer/<int:answer_id>/delete")
@login_required
def delete_answer(answer_id):
    db = get_db()
    answer = db.execute("SELECT * FROM answers WHERE id=?", (answer_id,)).fetchone()
    if answer is None:
        abort(404)
    if answer["user_id"] != current_user()["id"] and current_user()["role"] != "admin":
        abort(403)
    filenames = db.execute("SELECT filename FROM post_images WHERE answer_id=?", (answer_id,)).fetchall()
    db.execute("UPDATE questions SET accepted_answer_id=NULL WHERE accepted_answer_id=?", (answer_id,))
    db.execute("DELETE FROM answers WHERE id=?", (answer_id,))
    clear_unavailable_answer_notifications(db, answer["question_id"])
    db.commit()
    remove_uploaded_files([row["filename"] for row in filenames])
    flash("Ответ удалён.", "info")
    return redirect(url_for("question", question_id=answer["question_id"]))


@app.route("/profile/<int:user_id>")
def profile(user_id):
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if user is None:
        abort(404)
    questions = db.execute("SELECT id,title,created_at FROM questions WHERE user_id=? AND is_hidden=0 "
                           "ORDER BY created_at DESC LIMIT 20", (user_id,)).fetchall()
    return render_template("profile.html", profile=user, questions=questions)


def conversations_for_user(db, uid):
    return db.execute(
        "SELECT c.id, "
        "CASE WHEN i.sender_id=? THEN recipient.id ELSE sender.id END AS other_id, "
        "CASE WHEN i.sender_id=? THEN recipient.username ELSE sender.username END AS other_name, "
        "(SELECT m.body FROM messages m WHERE m.conversation_id=c.id ORDER BY m.created_at DESC,m.id DESC LIMIT 1) AS last_body, "
        "(SELECT m.created_at FROM messages m WHERE m.conversation_id=c.id ORDER BY m.created_at DESC,m.id DESC LIMIT 1) AS last_at, "
        "(SELECT m.sender_id FROM messages m WHERE m.conversation_id=c.id ORDER BY m.created_at DESC,m.id DESC LIMIT 1) AS last_sender_id, "
        "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS message_count, "
        "(SELECT COUNT(*) FROM notifications n WHERE n.user_id=? AND n.kind='message' "
        "AND n.conversation_id=c.id AND n.is_read=0) AS unread_count "
        "FROM conversations c JOIN dm_invites i ON i.id=c.invite_id "
        "JOIN users sender ON sender.id=i.sender_id JOIN users recipient ON recipient.id=i.recipient_id "
        "WHERE i.sender_id=? OR i.recipient_id=? "
        "ORDER BY COALESCE((SELECT MAX(m.created_at) FROM messages m WHERE m.conversation_id=c.id),c.created_at) DESC,c.id DESC",
        (uid, uid, uid, uid, uid),
    ).fetchall()


@app.route("/messages")
@login_required
def messages_home():
    db = get_db()
    uid = current_user()["id"]
    # Keep the sender's outgoing section open on the first visit that acknowledges an
    # accepted/rejected invite; otherwise the notification would clear while its status is hidden.
    unread_outcome_invite_ids = {
        row["invite_id"] for row in db.execute(
            "SELECT DISTINCT n.invite_id FROM notifications n JOIN dm_invites i ON i.id=n.invite_id "
            "WHERE n.user_id=? AND n.kind='invite' AND n.is_read=0 AND i.sender_id=? "
            "AND i.status IN ('accepted','rejected')",
            (uid, uid),
        ).fetchall()
    }
    # The recipient's pending request stays unread until they respond. Once an invite is
    # accepted/rejected, its outcome is visible in this inbox and can be cleared.
    mark_resolved_invite_notifications_read(db, uid)
    incoming = db.execute("SELECT i.*,u.username AS sender_name FROM dm_invites i JOIN users u ON u.id=i.sender_id "
                          "WHERE i.recipient_id=? ORDER BY i.created_at DESC", (uid,)).fetchall()
    outgoing = db.execute("SELECT i.*,u.username AS recipient_name FROM dm_invites i JOIN users u ON u.id=i.recipient_id "
                          "WHERE i.sender_id=? ORDER BY i.created_at DESC", (uid,)).fetchall()
    conversations = conversations_for_user(db, uid)
    people = db.execute("SELECT id,username FROM users WHERE id<>? AND is_banned=0 ORDER BY username", (uid,)).fetchall()
    return render_template("messages.html", incoming=incoming, outgoing=outgoing,
                           conversations=conversations, people=people, active_conversation_id=None,
                           unread_outcome_invite_ids=unread_outcome_invite_ids)


@app.post("/invite")
@login_required
def create_invite():
    db = get_db()
    try:
        recipient_id = int(request.form.get("recipient_id", "0"))
        note = validate_text(request.form.get("note"), 1, 500, "сообщение-приглашение")
        if recipient_id == current_user()["id"]:
            raise ValueError("Нельзя отправить приглашение самому себе.")
        recipient = db.execute("SELECT id,is_banned FROM users WHERE id=?", (recipient_id,)).fetchone()
        if recipient is None:
            raise ValueError("Пользователь не найден.")
        if recipient["is_banned"]:
            raise ValueError("Пользователь недоступен для переписки.")
        invite_id = db.execute(
            "INSERT INTO dm_invites(sender_id,recipient_id,note,sender_accepted) VALUES(?,?,?,1)",
            (current_user()["id"], recipient_id, note),
        ).lastrowid
        create_notification(
            db, recipient_id, "invite",
            f"Приглашение в личный чат от {current_user()['username']}.",
            actor_id=current_user()["id"], invite_id=invite_id,
        )
        db.commit()
        flash("Приглашение отправлено. Чат откроется сразу после принятия получателем.", "success")
    except (ValueError, sqlite3.IntegrityError) as exc:
        db.rollback()
        flash(str(exc) or "У этого пользователя уже есть ожидающее приглашение.", "error")
    return redirect(url_for("messages_home"))


@app.post("/invite/<int:invite_id>/respond")
@login_required
def respond_invite(invite_id):
    db = get_db()
    invite = db.execute("SELECT * FROM dm_invites WHERE id=?", (invite_id,)).fetchone()
    if invite is None:
        abort(404)
    if invite["status"] != "pending":
        abort(403)
    choice = request.form.get("choice")
    if choice not in ("accepted", "rejected"):
        abort(400)

    uid = current_user()["id"]
    if uid != invite["recipient_id"] or invite["recipient_accepted"]:
        # Sending an invitation is already the sender's consent. Only the recipient
        # may answer it; they never need a second round-trip with the sender.
        abort(403)

    if choice == "accepted":
        updated = db.execute(
            "UPDATE dm_invites SET recipient_accepted=1,sender_accepted=1,status='accepted' "
            "WHERE id=? AND status='pending' AND recipient_accepted=0",
            (invite_id,),
        )
        if updated.rowcount != 1:
            db.rollback()
            abort(403)
        db.execute("INSERT OR IGNORE INTO conversations(invite_id) VALUES(?)", (invite_id,))
        conversation_id = db.execute(
            "SELECT id FROM conversations WHERE invite_id=?", (invite_id,)
        ).fetchone()["id"]
        db.execute(
            "UPDATE notifications SET is_read=1 WHERE user_id=? AND kind='invite' AND invite_id=?",
            (uid, invite_id),
        )
        create_notification(
            db, invite["sender_id"], "invite",
            f"{current_user()['username']} принял приглашение. Чат открыт.",
            actor_id=uid, invite_id=invite_id,
        )
        db.commit()
        flash("Вы приняли приглашение. Чат открыт.", "success")
        return redirect(url_for("conversation", conversation_id=conversation_id))

    updated = db.execute(
        "UPDATE dm_invites SET status='rejected' WHERE id=? AND status='pending' AND recipient_accepted=0",
        (invite_id,),
    )
    if updated.rowcount != 1:
        db.rollback()
        abort(403)
    db.execute(
        "UPDATE notifications SET is_read=1 WHERE user_id=? AND kind='invite' AND invite_id=?",
        (uid, invite_id),
    )
    create_notification(
        db, invite["sender_id"], "invite",
        f"{current_user()['username']} отклонил приглашение в личный чат.",
        actor_id=uid, invite_id=invite_id,
    )
    db.commit()
    flash("Приглашение отклонено.", "info")
    return redirect(url_for("messages_home"))


def conversation_for_user(conversation_id: int, user_id: int):
    return get_db().execute(
        "SELECT c.*,i.sender_id,i.recipient_id FROM conversations c JOIN dm_invites i ON i.id=c.invite_id "
        "WHERE c.id=? AND (i.sender_id=? OR i.recipient_id=?)", (conversation_id, user_id, user_id)
    ).fetchone()


@app.post("/conversation/<int:conversation_id>/delete")
@login_required
def delete_conversation(conversation_id):
    db = get_db()
    conv = conversation_for_user(conversation_id, current_user()["id"])
    if conv is None:
        abort(404)
    files_to_remove = [row["filename"] for row in db.execute(
        "SELECT filename FROM message_images WHERE message_id IN "
        "(SELECT id FROM messages WHERE conversation_id=?)", (conversation_id,)
    ).fetchall()]
    db.execute("DELETE FROM dm_invites WHERE id=?", (conv["invite_id"],))
    db.commit()
    remove_uploaded_files(files_to_remove)
    if app.config["PREVIEW_AUTH_ENABLED"]:
        return redirect(url_for("messages_home", welcome="chat-deleted"))
    flash("Чат удалён. Чтобы начать заново, отправьте новое приглашение.", "info")
    return redirect(url_for("messages_home"))


@app.get("/conversation/<int:conversation_id>/updates")
@login_required
def conversation_updates(conversation_id):
    db = get_db()
    conv = conversation_for_user(conversation_id, current_user()["id"])
    if conv is None:
        abort(404)
    try:
        after_id = max(0, int(request.args.get("after_id", "0")))
    except ValueError:
        after_id = 0
    rows = db.execute(
        "SELECT m.id,m.sender_id,m.body,m.created_at,u.username FROM messages m "
        "JOIN users u ON u.id=m.sender_id WHERE m.conversation_id=? AND m.id>? ORDER BY m.id ASC LIMIT 100",
        (conversation_id, after_id),
    ).fetchall()
    images_by_message = message_images_by_message(db, [row["id"] for row in rows])
    mark_notifications_read(db, current_user()["id"], "message", conversation_id)
    return jsonify({"messages": [
        {"id": row["id"], "sender_id": row["sender_id"], "username": row["username"],
         "body": row["body"], "created_at": row["created_at"],
         "mine": row["sender_id"] == current_user()["id"],
         "images": [{"url": url_for("message_image", filename=image["filename"])}
                    for image in images_by_message.get(row["id"], [])]}
        for row in rows
    ]})


@app.route("/conversation/<int:conversation_id>", methods=["GET", "POST"])
@login_required
def conversation(conversation_id):
    db = get_db()
    uid = current_user()["id"]
    conv = conversation_for_user(conversation_id, uid)
    if conv is None:
        abort(404)
    mark_resolved_invite_notifications_read(db, uid, conv["invite_id"])
    if request.method == "POST":
        saved_image_names = []
        try:
            uploads = read_image_uploads(request.files.getlist("images"))
            raw_body = (request.form.get("body") or "").strip()
            if raw_body:
                body = validate_text(raw_body, 1, 2000, "сообщение")
            elif uploads:
                body = "📷 Фото"
            else:
                raise ValueError("Напишите сообщение или прикрепите фото.")
            cursor = db.execute("INSERT INTO messages(conversation_id,sender_id,body) VALUES(?,?,?)",
                                (conversation_id, uid, body))
            message_id = cursor.lastrowid
            saved_image_names = save_message_images(db, uploads, message_id)
            other_user_id = conv["recipient_id"] if conv["sender_id"] == uid else conv["sender_id"]
            create_notification(
                db, other_user_id, "message", f"Новое сообщение от {current_user()['username']}.",
                actor_id=uid, conversation_id=conversation_id,
            )
            db.commit()
            row = db.execute("SELECT m.id,m.sender_id,m.body,m.created_at,u.username FROM messages m "
                             "JOIN users u ON u.id=m.sender_id WHERE m.id=?", (message_id,)).fetchone()
            image_rows = message_images_by_message(db, [message_id]).get(message_id, [])
            message_data = {"id": row["id"], "sender_id": row["sender_id"], "username": row["username"],
                            "body": row["body"], "created_at": row["created_at"], "mine": True,
                            "images": [{"url": url_for("message_image", filename=image["filename"])}
                                       for image in image_rows]}
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return jsonify(message_data), 201
            return redirect(url_for("conversation", conversation_id=conversation_id) + "#chat-bottom")
        except (ValueError, sqlite3.IntegrityError, OSError) as exc:
            db.rollback()
            remove_uploaded_files(saved_image_names)
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return jsonify({"error": str(exc) or "Не удалось отправить сообщение."}), 400
            flash(str(exc) or "Не удалось отправить сообщение.", "error")
    mark_notifications_read(db, uid, "message", conversation_id)
    other_id = conv["recipient_id"] if conv["sender_id"] == uid else conv["sender_id"]
    other = db.execute("SELECT id,username FROM users WHERE id=?", (other_id,)).fetchone()
    rows = db.execute("SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.sender_id "
                      "WHERE m.conversation_id=? ORDER BY m.created_at,m.id", (conversation_id,)).fetchall()
    images_by_message = message_images_by_message(db, [row["id"] for row in rows])
    messages = [{**dict(row), "images": images_by_message.get(row["id"], [])} for row in rows]
    conversations = conversations_for_user(db, uid)
    return render_template("conversation.html", conversation=conv, other=other, messages=messages,
                           conversations=conversations, active_conversation_id=conversation_id)


@app.get("/stats")
@admin_required
def stats():
    db = get_db()

    def count(sql):
        return db.execute(sql).fetchone()[0]

    metrics = [
        {"label": "Пользователи", "value": count("SELECT COUNT(*) FROM users WHERE role='user'")},
        {"label": "Опубликованные вопросы", "value": count("SELECT COUNT(*) FROM questions WHERE is_hidden=0")},
        {"label": "Скрытые вопросы", "value": count("SELECT COUNT(*) FROM questions WHERE is_hidden=1")},
        {"label": "Опубликованные ответы", "value": count("SELECT COUNT(*) FROM answers WHERE is_hidden=0")},
        {"label": "Решённые вопросы", "value": count("SELECT COUNT(*) FROM questions WHERE is_hidden=0 AND accepted_answer_id IS NOT NULL")},
        {"label": "Открытые вопросы", "value": count("SELECT COUNT(*) FROM questions WHERE is_hidden=0 AND accepted_answer_id IS NULL")},
        {"label": "Переписки", "value": count("SELECT COUNT(*) FROM conversations")},
        {"label": "Личные сообщения", "value": count("SELECT COUNT(*) FROM messages")},
        {"label": "Теги на модерации", "value": count("SELECT COUNT(*) FROM tag_requests WHERE status='pending'")},
    ]
    return render_template("stats.html", metrics=metrics)


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        success_message = "Изменение сохранено."
        files_to_remove = []
        try:
            if action == "hide_question":
                question_id = int(request.form.get("id", "0"))
                db.execute("UPDATE questions SET is_hidden=1 WHERE id=?", (question_id,))
                clear_unavailable_answer_notifications(db, question_id)
            elif action == "show_question":
                db.execute("UPDATE questions SET is_hidden=0 WHERE id=?", (int(request.form.get("id", "0")),))
            elif action in ("add_tag", "add_tags"):
                raw_names = request.form.get("names") or request.form.get("name", "")
                raw_names = raw_names.replace(";", "\n").replace(",", "\n")
                parts = [part.strip() for part in raw_names.splitlines() if part.strip()]
                if not parts:
                    raise ValueError("Введите хотя бы одно название тега.")
                if len(parts) > 25:
                    raise ValueError("Можно добавить не более 25 тегов за раз.")
                tag_pairs = []
                seen_slugs = set()
                for part in parts:
                    name = validate_text(part, 1, 30, "название тега")
                    slug = "-".join("".join(ch.lower() if ch.isalnum() else " " for ch in name).split())
                    if not slug:
                        raise ValueError("Название тега должно содержать буквы или цифры.")
                    if slug in seen_slugs:
                        continue
                    seen_slugs.add(slug)
                    exists = db.execute("SELECT 1 FROM tags WHERE slug=?", (slug,)).fetchone()
                    if exists is None:
                        tag_pairs.append((name, slug))
                db.executemany("INSERT INTO tags(name,slug) VALUES(?,?)", tag_pairs)
                success_message = f"Добавлено тегов: {len(tag_pairs)}." if tag_pairs else "Все указанные теги уже существуют."
            elif action in ("approve_tag_request", "merge_tag_request", "reject_tag_request"):
                request_id = int(request.form.get("request_id", "0"))
                tag_request = db.execute(
                    "SELECT * FROM tag_requests WHERE id=? AND status='pending'", (request_id,)
                ).fetchone()
                if tag_request is None:
                    raise ValueError("Предложение уже обработано или не найдено.")

                if action == "reject_tag_request":
                    review_note = (request.form.get("review_note") or "").strip()
                    if review_note:
                        review_note = validate_text(review_note, 1, 300, "причина отказа")
                    db.execute(
                        "UPDATE tag_requests SET status='rejected',reviewed_by=?,review_note=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
                        (current_user()["id"], review_note or None, request_id),
                    )
                    success_message = f"Предложение тега «{tag_request['name']}» отклонено."
                else:
                    if action == "approve_tag_request":
                        existing_tag = db.execute("SELECT id,name FROM tags WHERE slug=?", (tag_request["slug"],)).fetchone()
                        if existing_tag:
                            resolved_tag_id = existing_tag["id"]
                            resolved_tag_name = existing_tag["name"]
                            request_status = "merged"
                        else:
                            cursor = db.execute(
                                "INSERT INTO tags(name,slug) VALUES(?,?)", (tag_request["name"], tag_request["slug"])
                            )
                            resolved_tag_id = cursor.lastrowid
                            resolved_tag_name = tag_request["name"]
                            request_status = "approved"
                    else:
                        resolved_tag_id = int(request.form.get("target_tag_id", "0"))
                        existing_tag = db.execute("SELECT id,name FROM tags WHERE id=?", (resolved_tag_id,)).fetchone()
                        if existing_tag is None:
                            raise ValueError("Выберите существующий тег для объединения.")
                        resolved_tag_name = existing_tag["name"]
                        request_status = "merged"

                    attach_tag_to_question(db, tag_request["question_id"], resolved_tag_id)
                    db.execute(
                        "UPDATE tag_requests SET status=?,resolved_tag_id=?,reviewed_by=?,reviewed_at=CURRENT_TIMESTAMP "
                        "WHERE id=?",
                        (request_status, resolved_tag_id, current_user()["id"], request_id),
                    )
                    if request_status == "approved":
                        success_message = f"Тег «{resolved_tag_name}» добавлен и привязан к вопросу."
                    else:
                        success_message = f"Предложение объединено с тегом «{resolved_tag_name}»."
            elif action == "delete_tag":
                db.execute("DELETE FROM tags WHERE id=?", (int(request.form.get("id", "0")),))
            elif action in ("ban_user", "unban_user", "delete_user"):
                target_id = int(request.form.get("user_id", "0"))
                target = db.execute("SELECT id,username,role,is_banned FROM users WHERE id=?", (target_id,)).fetchone()
                if target is None:
                    raise ValueError("Пользователь не найден.")
                if target_id == current_user()["id"]:
                    raise ValueError("Нельзя заблокировать или удалить собственную учётную запись.")
                if target["role"] == "admin":
                    raise ValueError("Учётные записи администраторов защищены от блокировки и удаления.")

                if action == "ban_user":
                    db.execute("UPDATE users SET is_banned=1 WHERE id=?", (target_id,))
                    success_message = f"Пользователь «{target['username']}» заблокирован."
                elif action == "unban_user":
                    db.execute("UPDATE users SET is_banned=0 WHERE id=?", (target_id,))
                    success_message = f"Пользователь «{target['username']}» разблокирован."
                else:
                    # Сначала сохраняем имена файлов, чтобы удалить их после фиксации БД.
                    files_to_remove = [row["filename"] for row in db.execute(
                        "SELECT filename FROM post_images WHERE question_id IN "
                        "(SELECT id FROM questions WHERE user_id=?) OR answer_id IN "
                        "(SELECT id FROM answers WHERE user_id=?) OR answer_id IN "
                        "(SELECT a.id FROM answers a JOIN questions q ON q.id=a.question_id WHERE q.user_id=?)",
                        (target_id, target_id, target_id),
                    ).fetchall()]
                    files_to_remove += [row["filename"] for row in db.execute(
                        "SELECT mi.filename FROM message_images mi JOIN messages m ON m.id=mi.message_id "
                        "JOIN conversations c ON c.id=m.conversation_id JOIN dm_invites i ON i.id=c.invite_id "
                        "WHERE m.sender_id=? OR i.sender_id=? OR i.recipient_id=?",
                        (target_id, target_id, target_id),
                    ).fetchall()]
                    affected_answer_question_ids = [row["question_id"] for row in db.execute(
                        "SELECT DISTINCT question_id FROM answers WHERE user_id=?", (target_id,)
                    ).fetchall()]
                    # Удаляем связанные записи в порядке зависимостей, чтобы не оставить
                    # сообщения, оценки или публикации, ссылающиеся на удалённый аккаунт.
                    db.execute("DELETE FROM dm_invites WHERE sender_id=? OR recipient_id=?", (target_id, target_id))
                    db.execute("DELETE FROM messages WHERE sender_id=?", (target_id,))
                    db.execute("DELETE FROM answers WHERE user_id=?", (target_id,))
                    db.execute("DELETE FROM questions WHERE user_id=?", (target_id,))
                    db.execute("DELETE FROM users WHERE id=?", (target_id,))
                    for question_id in affected_answer_question_ids:
                        clear_unavailable_answer_notifications(db, question_id)
                    success_message = f"Пользователь «{target['username']}» и связанные с ним данные удалены."
            else:
                raise ValueError("Неизвестное действие администратора.")

            db.commit()
            remove_uploaded_files(files_to_remove)
            flash(success_message, "success")
        except ValueError as exc:
            db.rollback()
            flash(str(exc), "error")
        except sqlite3.IntegrityError:
            db.rollback()
            flash("Не удалось выполнить действие: проверьте данные и связанные записи.", "error")
        return redirect(url_for("admin"))

    users = db.execute(
        "SELECT id,username,email,role,is_banned,created_at FROM users "
        "ORDER BY CASE WHEN role='admin' THEN 0 ELSE 1 END, username COLLATE NOCASE"
    ).fetchall()
    questions = db.execute("SELECT q.id,q.title,q.is_hidden,u.username FROM questions q "
                           "JOIN users u ON u.id=q.user_id ORDER BY q.created_at DESC,q.id DESC LIMIT 100").fetchall()
    tags = db.execute("SELECT * FROM tags ORDER BY name").fetchall()
    pending_tag_requests = db.execute(
        "SELECT tr.id,tr.question_id,tr.name,tr.slug,tr.reason,tr.created_at,u.username AS requester_name,"
        "q.title AS question_title,(SELECT COUNT(*) FROM question_tags qt WHERE qt.question_id=q.id) AS tag_count "
        "FROM tag_requests tr JOIN users u ON u.id=tr.requester_id "
        "JOIN questions q ON q.id=tr.question_id WHERE tr.status='pending' "
        "ORDER BY tr.created_at ASC,tr.id ASC"
    ).fetchall()
    return render_template("admin.html", users=users, questions=questions, tags=tags,
                           pending_tag_requests=pending_tag_requests)


@app.route("/question/<int:question_id>/print")
def print_question(question_id):
    db = get_db()
    q = get_question_or_404(question_id)
    answer_rows = db.execute(
        "SELECT a.*,u.username FROM answers a JOIN users u ON u.id=a.user_id "
        "WHERE a.question_id=? AND a.is_hidden=0 "
        "ORDER BY (a.id=? ) DESC,a.created_at ASC", (question_id, q["accepted_answer_id"] or -1)
    ).fetchall()
    answer_images = {}
    answer_ids = [row["id"] for row in answer_rows]
    if answer_ids:
        placeholders = ",".join("?" for _ in answer_ids)
        rows = db.execute(
            "SELECT answer_id,filename FROM post_images WHERE answer_id IN (" + placeholders + ") ORDER BY position,id",
            answer_ids,
        ).fetchall()
        for row in rows:
            answer_images.setdefault(row["answer_id"], []).append(row)
    answers = [{**dict(row), "images": answer_images.get(row["id"], [])} for row in answer_rows]
    question_images = db.execute(
        "SELECT filename FROM post_images WHERE question_id=? ORDER BY position,id", (question_id,)
    ).fetchall()
    return render_template("Версия для печати.html", q=q, tags=question_tags(db, question_id),
                           question_images=question_images, answers=answers)


@app.errorhandler(403)
def forbidden(_error):
    return render_template("error.html", code=403, message="Недостаточно прав для этого действия."), 403


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="Страница или запись не найдена."), 404


@app.errorhandler(413)
def payload_too_large(_error):
    return render_template("error.html", code=413, message="Файл слишком большой. Уменьшите размер фото и попробуйте ещё раз."), 413


@app.errorhandler(400)
def bad_request(_error):
    return render_template("error.html", code=400, message="Запрос содержит некорректные данные."), 400


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)

import io
import os
import shutil
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from werkzeug.datastructures import MultiDict

TEMP_DB = Path(tempfile.gettempdir()) / "it_forum_unittest.sqlite3"
TEMP_UPLOAD_DIR = Path(tempfile.gettempdir()) / "it_forum_unittest_uploads"
if TEMP_DB.exists():
    TEMP_DB.unlink()
if TEMP_UPLOAD_DIR.exists():
    shutil.rmtree(TEMP_UPLOAD_DIR)
os.environ["IT_FORUM_DB"] = str(TEMP_DB)
os.environ["IT_FORUM_UPLOAD_DIR"] = str(TEMP_UPLOAD_DIR)
os.environ["IT_FORUM_SEED_DEMO"] = "1"
os.environ["IT_FORUM_PREVIEW_AUTH"] = "1"

import app as forum

forum.DB_PATH = TEMP_DB
forum.app.config["SESSION_COOKIE_SECURE"] = False
forum.init_db()


def make_user(client, username, email):
    return client.post("/register", data={
        "username": username,
        "email": email,
        "password": "TestPass123",
    }, follow_redirects=True)


def user_id(username):
    with forum.app.app_context():
        return forum.get_db().execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()[0]


def tag_id(slug="python"):
    with forum.app.app_context():
        return forum.get_db().execute("SELECT id FROM tags WHERE slug=?", (slug,)).fetchone()[0]


def tiny_png():
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff)

    header = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    pixel = bytes.fromhex("00 ffffffff")
    return bytes.fromhex("89504e470d0a1a0a") + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixel)) + chunk(b"IEND", b"")


class ForumIntegrationTests(unittest.TestCase):
    def test_demo_content_is_seeded_once_and_renders(self):
        demo_usernames = {"anna_dev", "sergey_db", "elena_ui", "dmitry_ops", "marina_qa", "roman_git"}
        sample_titles = {
            "Как запустить Flask и PostgreSQL через Docker Compose?",
            "Почему PostgreSQL игнорирует индекс в запросе?",
            "Как сделать адаптивную сетку карточек на CSS Grid?",
            "После настройки firewall перестал открываться SSH",
            "Как тестировать Flask API с временной базой SQLite?",
            "Как отменить последний коммит Git, сохранив изменения?",
            "FastAPI возвращает 422 при отправке JSON",
            "Почему SVG-иконка смещается внутри круглой кнопки?",
        }
        with forum.app.app_context():
            db = forum.get_db()
            self.assertTrue(demo_usernames.issubset({row[0] for row in db.execute(
                "SELECT username FROM users").fetchall()}))
            seeded = {row[0] for row in db.execute(
                "SELECT title FROM questions WHERE title IN (" + ",".join("?" for _ in sample_titles) + ")",
                tuple(sample_titles),
            ).fetchall()}
            self.assertEqual(seeded, sample_titles)
            self.assertGreater(db.execute("SELECT COUNT(*) FROM answers").fetchone()[0], 1)
            self.assertGreater(db.execute(
                "SELECT COUNT(*) FROM questions WHERE accepted_answer_id IS NOT NULL").fetchone()[0], 1)
            self.assertGreater(db.execute(
                "SELECT COUNT(*) FROM questions WHERE accepted_answer_id IS NULL AND id IN "
                "(SELECT question_id FROM question_tags)"
            ).fetchone()[0], 0)
            counts_before = tuple(db.execute(
                "SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM questions),"
                "(SELECT COUNT(*) FROM answers),(SELECT COUNT(*) FROM dm_invites),"
                "(SELECT COUNT(*) FROM conversations),(SELECT COUNT(*) FROM messages)"
            ).fetchone())

        forum.init_db()
        with forum.app.app_context():
            db = forum.get_db()
            counts_after = tuple(db.execute(
                "SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM questions),"
                "(SELECT COUNT(*) FROM answers),(SELECT COUNT(*) FROM dm_invites),"
                "(SELECT COUNT(*) FROM conversations),(SELECT COUNT(*) FROM messages)"
            ).fetchone())
            self.assertEqual(counts_after, counts_before)
            self.assertGreater(db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0], 0)

        page = forum.app.test_client().get("/").get_data(as_text=True)
        self.assertIn("Docker Compose", page)
        self.assertIn("CSS Grid", page)
        demo_client = forum.app.test_client()
        login = demo_client.post("/login", data={"username": "anna_dev", "password": "demo12345"}, follow_redirects=True)
        self.assertIn("Вход выполнен: anna_dev.", login.get_data(as_text=True))
        demo_messages = demo_client.get("/messages").get_data(as_text=True)
        self.assertIn("Ваши чаты", demo_messages)
        self.assertIn("sergey_db", demo_messages)

    def test_rank_and_vote_features_are_removed_from_schema_and_pages(self):
        with forum.app.app_context():
            db = forum.get_db()
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("ranks", tables)
            self.assertNotIn("votes", tables)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
            self.assertNotIn("rank_id", columns)
            self.assertNotIn("reputation", columns)
        detail = forum.app.test_client().get("/question/1").get_data(as_text=True)
        self.assertNotIn("Лайк", detail)
        self.assertNotIn("Дизлайк", detail)
        self.assertNotIn("rank-pill", detail)

    def test_stats_are_moderator_only_and_notification_page_is_removed(self):
        client = forum.app.test_client()
        home = client.get("/")
        home_html = home.get_data(as_text=True)
        self.assertEqual(home.status_code, 200)
        self.assertIn("question-tags question-tags-list", home_html)
        self.assertIn("# Python", home_html)
        self.assertNotIn("Открыть отдельно", home_html)
        self.assertNotIn("Практические ответы", home_html)
        self.assertNotIn("Статистика", home_html)
        self.assertNotIn("Уведомления", home_html)
        self.assertNotIn("notification-nav-link", home_html)
        self.assertEqual(client.get("/notifications").status_code, 404)
        detail = client.get("/question/1").get_data(as_text=True)
        self.assertIn("question-tags-detail", detail)
        self.assertLess(detail.index("question-body"), detail.index("question-tags-detail"))

        reader = forum.app.test_client()
        reader.post("/login", data={"username": "max", "password": "demo12345"}, follow_redirects=True)
        reader_detail = reader.get("/question/1").get_data(as_text=True)
        reader_home = reader.get("/").get_data(as_text=True)
        self.assertNotIn("Отправьте автору приглашение", reader_detail)
        self.assertNotIn("после обоих подтверждений", reader_detail)
        self.assertNotIn("Статистика", reader_home)
        self.assertEqual(reader.get("/stats").status_code, 403)

        moderator = forum.app.test_client()
        moderator.post("/login", data={"username": "moderator", "password": "moderator123"}, follow_redirects=True)
        moderator_home = moderator.get("/").get_data(as_text=True)
        self.assertIn('href="/stats', moderator_home)
        stats_page = moderator.get("/stats")
        self.assertEqual(stats_page.status_code, 200)
        self.assertIn("Статистика форума", stats_page.get_data(as_text=True))

    def test_create_question_answer_and_accept(self):
        author = forum.app.test_client()
        make_user(author, "author_one", "author1@example.test")
        response = author.post("/ask", data={
            "title": "Почему не запускается программа?",
            "body": "Опишите ошибку и шаги воспроизведения. Я ожидаю увидеть корректный результат.",
            "tags": [str(tag_id())],
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        with forum.app.app_context():
            q = forum.get_db().execute("SELECT id FROM questions WHERE title=?", ("Почему не запускается программа?",)).fetchone()
            qid = q["id"]

        responder = forum.app.test_client()
        responder.post("/login", data={"username": "max", "password": "demo12345"}, follow_redirects=True)
        response = responder.post(f"/question/{qid}", data={
            "body": "Проверьте traceback и убедитесь, что запускаете нужный файл из каталога проекта."
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        with forum.app.app_context():
            answer = forum.get_db().execute("SELECT id FROM answers WHERE question_id=? ORDER BY id DESC LIMIT 1", (qid,)).fetchone()
            aid = answer["id"]
            answer_notice = forum.get_db().execute(
                "SELECT kind,is_read,summary FROM notifications WHERE user_id=? AND question_id=? ORDER BY id DESC LIMIT 1",
                (user_id("author_one"), qid),
            ).fetchone()
            self.assertEqual(answer_notice["kind"], "answer")
            self.assertEqual(answer_notice["is_read"], 0)
            self.assertIn("Новый ответ от max", answer_notice["summary"])

        answer_badge_html = author.get("/").get_data(as_text=True)
        self.assertIn('aria-label="Вопросы — есть новые ответы"', answer_badge_html)
        self.assertIn("nav-unread-dot", answer_badge_html)
        self.assertNotIn("notification-nav-link", answer_badge_html)
        response = author.post(f"/question/{qid}/accept/{aid}", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("ПОЛЕЗНЫЙ ОТВЕТ", response.get_data(as_text=True))
        self.assertNotIn('aria-label="Вопросы — есть новые ответы"', response.get_data(as_text=True))
        with forum.app.app_context():
            self.assertEqual(forum.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND question_id=? AND kind='answer' AND is_read=0",
                (user_id("author_one"), qid),
            ).fetchone()[0], 0)


    def test_unread_answer_notices_clear_when_the_question_or_answers_disappear(self):
        author = forum.app.test_client()
        make_user(author, "notice_author", "notice-author@example.test")
        responder = forum.app.test_client()
        make_user(responder, "notice_responder", "notice-responder@example.test")

        hidden_question = author.post("/ask", data={
            "title": "Вопрос станет скрытым",
            "body": "Описание вопроса, на который сначала добавят ответ, а затем скроет модератор.",
            "tags": [str(tag_id())],
        }, follow_redirects=True)
        self.assertEqual(hidden_question.status_code, 200)
        with forum.app.app_context():
            hidden_qid = forum.get_db().execute(
                "SELECT id FROM questions WHERE title=?", ("Вопрос станет скрытым",)
            ).fetchone()["id"]
        self.assertEqual(responder.post(f"/question/{hidden_qid}", data={
            "body": "Ответ для проверки непрочитанного уведомления перед скрытием вопроса."
        }, follow_redirects=True).status_code, 200)
        with forum.app.app_context():
            db = forum.get_db()
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND kind='answer' "
                "AND question_id=? AND is_read=0", (user_id("notice_author"), hidden_qid),
            ).fetchone()[0], 1)

        moderator = forum.app.test_client()
        moderator.post("/login", data={"username": "moderator", "password": "moderator123"}, follow_redirects=True)
        self.assertEqual(moderator.post("/admin", data={
            "action": "hide_question", "id": str(hidden_qid),
        }, follow_redirects=True).status_code, 200)
        self.assertEqual(author.get(f"/question/{hidden_qid}").status_code, 404)
        self.assertEqual(moderator.post(f"/question/{hidden_qid}", data={
            "body": "Администраторский ответ на скрытый вопрос не должен создавать недоступное уведомление."
        }, follow_redirects=True).status_code, 200)
        with forum.app.app_context():
            self.assertEqual(forum.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND kind='answer' "
                "AND question_id=? AND is_read=0", (user_id("notice_author"), hidden_qid),
            ).fetchone()[0], 0)
        self.assertNotIn('aria-label="Вопросы — есть новые ответы"', author.get("/").get_data(as_text=True))

        deletable_question = author.post("/ask", data={
            "title": "Вопрос после удаления ответа",
            "body": "Описание вопроса, где ответ удалят после появления непрочитанного уведомления.",
            "tags": [str(tag_id())],
        }, follow_redirects=True)
        self.assertEqual(deletable_question.status_code, 200)
        with forum.app.app_context():
            deletable_qid = forum.get_db().execute(
                "SELECT id FROM questions WHERE title=?", ("Вопрос после удаления ответа",)
            ).fetchone()["id"]
        self.assertEqual(responder.post(f"/question/{deletable_qid}", data={
            "body": "Ответ, который удалим, чтобы проверить очистку устаревшего уведомления."
        }, follow_redirects=True).status_code, 200)
        with forum.app.app_context():
            answer_id = forum.get_db().execute(
                "SELECT id FROM answers WHERE question_id=?", (deletable_qid,)
            ).fetchone()["id"]
            self.assertEqual(forum.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND kind='answer' "
                "AND question_id=? AND is_read=0", (user_id("notice_author"), deletable_qid),
            ).fetchone()[0], 1)
        self.assertEqual(responder.post(f"/answer/{answer_id}/delete", follow_redirects=True).status_code, 200)
        with forum.app.app_context():
            self.assertEqual(forum.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND kind='answer' "
                "AND question_id=? AND is_read=0", (user_id("notice_author"), deletable_qid),
            ).fetchone()[0], 0)
        self.assertNotIn('aria-label="Вопросы — есть новые ответы"', author.get("/").get_data(as_text=True))

    def test_home_filter_supports_multiple_tags_at_once(self):
        client = forum.app.test_client()
        response = client.get("/?tag=python&tag=docker")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Как запустить Flask и PostgreSQL через Docker Compose?", html)
        self.assertNotIn("FastAPI возвращает 422 при отправке JSON", html)
        self.assertIn('name="tag" value="python" checked', html)
        self.assertIn('name="tag" value="docker" checked', html)
        self.assertIn("со всеми выбранными тегами", html)
        single_tag = client.get("/?tag=python").get_data(as_text=True)
        self.assertIn("FastAPI возвращает 422 при отправке JSON", single_tag)

    def test_invalid_login_shows_message(self):
        client = forum.app.test_client()
        response = client.post("/login", data={
            "username": "irina",
            "password": "wrong-password",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Не удалось войти", response.get_data(as_text=True))

    def test_successful_login_shows_confirmation_and_account(self):
        client = forum.app.test_client()
        response = client.post("/login", data={
            "username": "irina",
            "password": "demo12345",
        }, follow_redirects=True)
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Вход выполнен: irina.", html)
        self.assertIn("Сменить пользователя", html)
        self.assertIn("irina", html)

    def test_preview_login_persists_without_cookies(self):
        client = forum.app.test_client(use_cookies=False)
        response = client.post("/login", data={
            "username": "irina",
            "password": "demo12345",
        }, base_url="https://forum.test")
        self.assertEqual(response.status_code, 302)
        location = response.headers["Location"]
        query = parse_qs(urlsplit(location).query)
        token = query["auth"][0]
        self.assertEqual(query["welcome"], ["1"])

        home = client.get(location, base_url="https://forum.test")
        html = home.get_data(as_text=True)
        self.assertEqual(home.status_code, 200)
        self.assertIn("Вход выполнен: irina.", html)
        self.assertIn("Сменить пользователя", html)
        self.assertIn(f'name="auth" value="{token}"', html)

        filtered = client.get(f"/?q=&tag=python&auth={token}", base_url="https://forum.test")
        filtered_html = filtered.get_data(as_text=True)
        self.assertEqual(filtered.status_code, 200)
        self.assertIn("Сменить пользователя", filtered_html)
        ask = client.get(f"/ask?auth={token}", base_url="https://forum.test")
        self.assertEqual(ask.status_code, 200)
        logout = client.post(f"/logout?auth={token}", base_url="https://forum.test", follow_redirects=True)
        logged_out = logout.get_data(as_text=True)
        self.assertIn("Вы вышли из аккаунта.", logged_out)
        self.assertNotIn("Сменить пользователя", logged_out)
        self.assertEqual(client.get(f"/ask?auth={token}", base_url="https://forum.test").status_code, 302)

    def test_preview_session_cookie_supports_embedded_login(self):
        client = forum.app.test_client()
        previous_secure = forum.app.config["SESSION_COOKIE_SECURE"]
        forum.app.config["SESSION_COOKIE_SECURE"] = True
        try:
            response = client.post("/login", data={
                "username": "irina",
                "password": "demo12345",
            }, base_url="https://forum.test")
            cookie = response.headers.get("Set-Cookie", "")
            self.assertIn("SameSite=None", cookie)
            self.assertIn("Secure", cookie)
            self.assertIn("Partitioned", cookie)
            home = client.get(response.headers["Location"], base_url="https://forum.test").get_data(as_text=True)
            self.assertIn("Вход выполнен: irina.", home)
            self.assertIn("Сменить пользователя", home)
        finally:
            forum.app.config["SESSION_COOKIE_SECURE"] = previous_secure

    def test_invalid_question_input_shows_message(self):
        client = forum.app.test_client()
        make_user(client, "author_two", "author2@example.test")
        response = client.post("/ask", data={
            "title": "short",
            "body": "Описание достаточно длинное для прохождения минимального ограничения.",
            "tags": [str(tag_id())],
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("не менее 8 символов", response.get_data(as_text=True))

    def test_private_invite_requires_acceptance(self):
        sender = forum.app.test_client()
        make_user(sender, "sender_one", "sender@example.test")
        recipient = forum.app.test_client()
        make_user(recipient, "recipient_one", "recipient@example.test")
        recipient_id = user_id("recipient_one")

        response = sender.post("/invite", data={
            "recipient_id": str(recipient_id),
            "note": "Хочу уточнить детали вашего решения по Python.",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        with forum.app.app_context():
            invite = forum.get_db().execute("SELECT id,status FROM dm_invites WHERE sender_id=? AND recipient_id=?",
                                            (user_id("sender_one"), recipient_id)).fetchone()
            invite_id = invite["id"]
            self.assertEqual(invite["status"], "pending")
        pending_inbox = recipient.get("/messages").get_data(as_text=True)
        self.assertIn("sender_one", pending_inbox)
        self.assertIn("nav-unread-dot", pending_inbox)
        with forum.app.app_context():
            pending_notice = forum.get_db().execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=?",
                (recipient_id, invite_id),
            ).fetchone()
            self.assertEqual(pending_notice["is_read"], 0)
        self.assertEqual(sender.post(f"/invite/{invite_id}/respond", data={"choice": "accepted"}).status_code, 403)

        response = recipient.post(f"/invite/{invite_id}/respond", data={"choice": "accepted"}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        recipient_chat = response.get_data(as_text=True)
        self.assertIn("chat-composer", recipient_chat)
        with forum.app.app_context():
            invite_state = forum.get_db().execute("SELECT status,recipient_accepted,sender_accepted FROM dm_invites WHERE id=?",
                                                  (invite_id,)).fetchone()
            self.assertEqual(invite_state["status"], "accepted")
            self.assertEqual(invite_state["recipient_accepted"], 1)
            self.assertEqual(invite_state["sender_accepted"], 1)
            convo = forum.get_db().execute("SELECT id FROM conversations WHERE invite_id=?", (invite_id,)).fetchone()
            self.assertIsNotNone(convo)
            convo_id = convo["id"]
        recipient_page = recipient.get("/messages").get_data(as_text=True)
        self.assertIn("Ваши чаты", recipient_page)
        self.assertIn("sender_one", recipient_page)
        self.assertNotIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"', recipient_page)
        with forum.app.app_context():
            db = forum.get_db()
            recipient_notice = db.execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=?",
                (recipient_id, invite_id),
            ).fetchone()
            sender_notice = db.execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=? "
                "ORDER BY id DESC LIMIT 1", (user_id("sender_one"), invite_id),
            ).fetchone()
            self.assertEqual(recipient_notice["is_read"], 1)
            self.assertEqual(sender_notice["is_read"], 0)
        sender_home = sender.get("/").get_data(as_text=True)
        self.assertIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"', sender_home)
        sender_page = sender.get("/messages").get_data(as_text=True)
        self.assertIn("Чат открыт", sender_page)
        self.assertIn('<details class="sent-requests" open>', sender_page)
        self.assertNotIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"', sender_page)
        self.assertNotIn("nav-unread-dot", sender_page)
        with forum.app.app_context():
            sender_notice = forum.get_db().execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=? "
                "ORDER BY id DESC LIMIT 1", (user_id("sender_one"), invite_id),
            ).fetchone()
            self.assertEqual(sender_notice["is_read"], 1)
        self.assertNotIn("Нужно ваше подтверждение", sender_page)
        self.assertNotIn("Подтвердить чат", sender_page)
        self.assertEqual(sender.post(f"/invite/{invite_id}/respond", data={"choice": "accepted"}).status_code, 403)
        chats = sender.get("/messages")
        self.assertEqual(chats.status_code, 200)
        self.assertIn("Ваши чаты", chats.get_data(as_text=True))
        chat_page = sender.get(f"/conversation/{convo_id}")
        chat_html = chat_page.get_data(as_text=True)
        self.assertEqual(chat_page.status_code, 200)
        self.assertNotIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"', chat_html)
        self.assertIn("chat-composer", chat_html)
        self.assertIn("chat-messages", chat_html)
        self.assertIn("chat-user-link", chat_html)
        self.assertIn("chat-avatar-link", chat_html)
        self.assertIn("chat-profile-link", chat_html)
        self.assertIn('class="mobile-chat-back"', chat_html)
        self.assertIn('viewBox="0 0 24 24" aria-hidden="true"><path d="m14.5 5.5-6.5 6.5 6.5 6.5"', chat_html)
        response = sender.post(
            f"/conversation/{convo_id}",
            data={"body": "Здравствуйте, благодарю за ответ!"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["body"], "Здравствуйте, благодарю за ответ!")
        recipient_inbox = recipient.get("/messages").get_data(as_text=True)
        self.assertIn("messages-nav-link", recipient_inbox)
        self.assertIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"', recipient_inbox)
        self.assertIn("nav-unread-dot", recipient_inbox)
        self.assertIn("chat-list-unread", recipient_inbox)
        self.assertEqual(recipient.get("/notifications").status_code, 404)
        with forum.app.app_context():
            unread_before_open = forum.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND kind='message' AND conversation_id=? AND is_read=0",
                (recipient_id, convo_id),
            ).fetchone()[0]
        self.assertEqual(unread_before_open, 1)
        opened_chat = recipient.get(f"/conversation/{convo_id}")
        self.assertEqual(opened_chat.status_code, 200)
        opened_chat_html = opened_chat.get_data(as_text=True)
        self.assertIn("chat-composer", opened_chat_html)
        self.assertNotIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"', opened_chat_html)
        updates = recipient.get(f"/conversation/{convo_id}/updates?after_id=0")
        self.assertEqual(updates.status_code, 200)
        self.assertEqual(updates.json["messages"][0]["body"], "Здравствуйте, благодарю за ответ!")
        self.assertFalse(updates.json["messages"][0]["mine"])
        with forum.app.app_context():
            self.assertEqual(forum.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND kind='message' "
                "AND conversation_id=? AND is_read=0", (recipient_id, convo_id)
            ).fetchone()[0], 0)

        photo_response = sender.post(
            f"/conversation/{convo_id}",
            data=MultiDict([
                ("body", ""),
                ("images", (io.BytesIO(tiny_png()), "private-photo.png")),
            ]),
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(photo_response.status_code, 201)
        self.assertEqual(photo_response.json["body"], "📷 Фото")
        self.assertEqual(len(photo_response.json["images"]), 1)
        private_image_url = photo_response.json["images"][0]["url"]
        image_response = recipient.get(private_image_url)
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response.mimetype, "image/png")
        image_response.close()
        outsider = forum.app.test_client()
        make_user(outsider, "chat_outsider", "chat-outsider@example.test")
        self.assertEqual(outsider.get(private_image_url).status_code, 404)
        photo_updates = recipient.get(f"/conversation/{convo_id}/updates?after_id={response.json['id']}")
        self.assertEqual(len(photo_updates.json["messages"]), 1)
        self.assertEqual(len(photo_updates.json["messages"][0]["images"]), 1)
        saved_dm_image = urlsplit(private_image_url).path.rsplit("/", 1)[-1]
        history = recipient.get(f"/conversation/{convo_id}").get_data(as_text=True)
        self.assertIn("chat-message-images", history)
        self.assertIn(private_image_url, history)

        deleted = sender.post(f"/conversation/{convo_id}/delete", follow_redirects=True)
        self.assertEqual(deleted.status_code, 200)
        self.assertIn("Чат удалён. Чтобы начать переписку заново", deleted.get_data(as_text=True))
        with forum.app.app_context():
            self.assertIsNone(forum.get_db().execute("SELECT id FROM conversations WHERE id=?", (convo_id,)).fetchone())
            self.assertIsNone(forum.get_db().execute("SELECT id FROM dm_invites WHERE id=?", (invite_id,)).fetchone())
            self.assertEqual(forum.get_db().execute("SELECT COUNT(*) FROM messages WHERE conversation_id=?", (convo_id,)).fetchone()[0], 0)
            self.assertEqual(forum.get_db().execute(
                "SELECT COUNT(*) FROM message_images WHERE filename=?", (saved_dm_image,)
            ).fetchone()[0], 0)
        self.assertFalse((TEMP_UPLOAD_DIR / saved_dm_image).exists())
        self.assertEqual(recipient.get(private_image_url).status_code, 404)
        restarted = sender.post("/invite", data={
            "recipient_id": str(recipient_id),
            "note": "Хочу снова начать переписку.",
        }, follow_redirects=True)
        self.assertEqual(restarted.status_code, 200)
        with forum.app.app_context():
            new_invite = forum.get_db().execute(
                "SELECT id,status FROM dm_invites WHERE sender_id=? AND recipient_id=? ORDER BY id DESC LIMIT 1",
                (user_id("sender_one"), recipient_id),
            ).fetchone()
            self.assertIsNotNone(new_invite)
            self.assertEqual(new_invite["status"], "pending")
            new_invite_id = new_invite["id"]

        accepted_again = recipient.post(
            f"/invite/{new_invite_id}/respond", data={"choice": "accepted"}, follow_redirects=True
        )
        self.assertEqual(accepted_again.status_code, 200)
        with forum.app.app_context():
            new_conversation_id = forum.get_db().execute(
                "SELECT id FROM conversations WHERE invite_id=?", (new_invite_id,)
            ).fetchone()["id"]
            new_outcome = forum.get_db().execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=?",
                (user_id("sender_one"), new_invite_id),
            ).fetchone()
            self.assertEqual(new_outcome["is_read"], 0)
        direct_chat = sender.get(f"/conversation/{new_conversation_id}")
        self.assertEqual(direct_chat.status_code, 200)
        self.assertNotIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"',
                         direct_chat.get_data(as_text=True))
        with forum.app.app_context():
            self.assertEqual(forum.get_db().execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=?",
                (user_id("sender_one"), new_invite_id),
            ).fetchone()["is_read"], 1)

    def test_migrates_legacy_recipient_accepted_invite_to_open_chat(self):
        sender = forum.app.test_client()
        make_user(sender, "legacy_sender", "legacy-sender@example.test")
        recipient = forum.app.test_client()
        make_user(recipient, "legacy_recipient", "legacy-recipient@example.test")
        with forum.app.app_context():
            db = forum.get_db()
            invite_id = db.execute(
                "INSERT INTO dm_invites(sender_id,recipient_id,note,status,sender_accepted,recipient_accepted) "
                "VALUES(?,?,?,'pending',0,1)",
                (user_id("legacy_sender"), user_id("legacy_recipient"), "Ранее уже принятое приглашение."),
            ).lastrowid
            db.commit()

        forum.init_db()
        with forum.app.app_context():
            db = forum.get_db()
            invite = db.execute("SELECT status,sender_accepted,recipient_accepted FROM dm_invites WHERE id=?",
                                (invite_id,)).fetchone()
            self.assertEqual(invite["status"], "accepted")
            self.assertEqual(invite["sender_accepted"], 1)
            self.assertEqual(invite["recipient_accepted"], 1)
            conversation = db.execute("SELECT id FROM conversations WHERE invite_id=?", (invite_id,)).fetchone()
            self.assertIsNotNone(conversation)
            conversation_id = conversation["id"]
        self.assertEqual(sender.get(f"/conversation/{conversation_id}").status_code, 200)
        self.assertEqual(recipient.get(f"/conversation/{conversation_id}").status_code, 200)

    def test_invitation_can_be_rejected(self):
        sender = forum.app.test_client()
        make_user(sender, "sender_two", "sender2@example.test")
        recipient = forum.app.test_client()
        make_user(recipient, "recipient_two", "recipient2@example.test")
        recipient_id = user_id("recipient_two")
        sender.post("/invite", data={"recipient_id": str(recipient_id), "note": "Можно обсудить ваш ответ?"}, follow_redirects=True)
        with forum.app.app_context():
            invite_id = forum.get_db().execute("SELECT id FROM dm_invites WHERE sender_id=? AND recipient_id=?",
                                               (user_id("sender_two"), recipient_id)).fetchone()["id"]
        recipient_inbox = recipient.get("/messages").get_data(as_text=True)
        self.assertIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"', recipient_inbox)
        response = recipient.post(f"/invite/{invite_id}/respond", data={"choice": "rejected"}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"',
                         response.get_data(as_text=True))
        with forum.app.app_context():
            db = forum.get_db()
            status = db.execute("SELECT status FROM dm_invites WHERE id=?", (invite_id,)).fetchone()["status"]
            conversations = db.execute("SELECT COUNT(*) FROM conversations WHERE invite_id=?", (invite_id,)).fetchone()[0]
            recipient_notice = db.execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=?",
                (recipient_id, invite_id),
            ).fetchone()
            sender_notice = db.execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=?",
                (user_id("sender_two"), invite_id),
            ).fetchone()
        self.assertEqual(status, "rejected")
        self.assertEqual(conversations, 0)
        self.assertEqual(recipient_notice["is_read"], 1)
        self.assertEqual(sender_notice["is_read"], 0)
        self.assertIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"',
                      sender.get("/").get_data(as_text=True))
        sender_inbox = sender.get("/messages").get_data(as_text=True)
        self.assertIn("Отклонено", sender_inbox)
        self.assertIn('<details class="sent-requests" open>', sender_inbox)
        self.assertNotIn('aria-label="Личные сообщения — есть новые сообщения или приглашения"', sender_inbox)
        with forum.app.app_context():
            self.assertEqual(forum.get_db().execute(
                "SELECT is_read FROM notifications WHERE user_id=? AND kind='invite' AND invite_id=?",
                (user_id("sender_two"), invite_id),
            ).fetchone()["is_read"], 1)

    def test_admin_can_ban_and_unban_user(self):
        target = forum.app.test_client()
        make_user(target, "ban_target", "ban-target@example.test")
        target_id = user_id("ban_target")

        moderator = forum.app.test_client()
        moderator.post("/login", data={"username": "moderator", "password": "moderator123"}, follow_redirects=True)
        admin_page = moderator.get("/admin").get_data(as_text=True)
        self.assertIn("Пользователи", admin_page)
        self.assertIn("Заблокировать", admin_page)

        banned = moderator.post("/admin", data={"action": "ban_user", "user_id": str(target_id)}, follow_redirects=True)
        self.assertEqual(banned.status_code, 200)
        self.assertIn("Пользователь «ban_target» заблокирован.", banned.get_data(as_text=True))
        with forum.app.app_context():
            self.assertEqual(forum.get_db().execute("SELECT is_banned FROM users WHERE id=?", (target_id,)).fetchone()[0], 1)

        blocked_page = target.get("/ask", follow_redirects=True).get_data(as_text=True)
        self.assertIn("Ваш аккаунт заблокирован администратором.", blocked_page)
        rejected_login = target.post("/login", data={"username": "ban_target", "password": "TestPass123"}, follow_redirects=True)
        self.assertIn("Ваш аккаунт заблокирован администратором.", rejected_login.get_data(as_text=True))

        unbanned = moderator.post("/admin", data={"action": "unban_user", "user_id": str(target_id)}, follow_redirects=True)
        self.assertEqual(unbanned.status_code, 200)
        self.assertIn("Пользователь «ban_target» разблокирован.", unbanned.get_data(as_text=True))
        login_again = target.post("/login", data={"username": "ban_target", "password": "TestPass123"}, follow_redirects=True)
        self.assertIn("Сменить пользователя", login_again.get_data(as_text=True))

    def test_admin_can_delete_user_and_related_records(self):
        target = forum.app.test_client()
        make_user(target, "delete_target", "delete-target@example.test")
        target_id = user_id("delete_target")
        response = target.post("/ask", data={
            "title": "Вопрос пользователя для удаления",
            "body": "Это подробное описание вопроса для проверки полного удаления учётной записи.",
            "tags": [str(tag_id())],
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)

        with forum.app.app_context():
            db = forum.get_db()
            target_question_id = db.execute("SELECT id FROM questions WHERE user_id=? AND title=?",
                                            (target_id, "Вопрос пользователя для удаления")).fetchone()["id"]
            recipient_id = db.execute("SELECT id FROM users WHERE username='irina'").fetchone()["id"]
            other_question_id = db.execute(
                "INSERT INTO questions(user_id,title,body) VALUES(?,?,?)",
                (recipient_id, "Вопрос для проверки очистки уведомления",
                 "Подробное описание вопроса, на который ответит аккаунт перед удалением."),
            ).lastrowid
            db.execute("INSERT INTO answers(question_id,user_id,body) VALUES(?,?,?)",
                       (other_question_id, target_id, "Ответ удаляемого участника."))
            target_answer_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            forum.create_notification(
                db, recipient_id, "answer", "Новый ответ от delete_target.",
                actor_id=target_id, question_id=other_question_id,
            )
            cursor = db.execute(
                "INSERT INTO dm_invites(sender_id,recipient_id,note,status,sender_accepted,recipient_accepted) "
                "VALUES(?,?,?,'accepted',1,1)",
                (target_id, recipient_id, "Проверка удаления личной переписки."),
            )
            invite_id = cursor.lastrowid
            cursor = db.execute("INSERT INTO conversations(invite_id) VALUES(?)", (invite_id,))
            conversation_id = cursor.lastrowid
            message_id = db.execute("INSERT INTO messages(conversation_id,sender_id,body) VALUES(?,?,?)",
                                     (conversation_id, target_id, "Тестовое сообщение.")).lastrowid
            deleted_message_image = forum.save_message_images(db, [(tiny_png(), "png")], message_id)[0]
            db.commit()

        moderator = forum.app.test_client()
        moderator.post("/login", data={"username": "moderator", "password": "moderator123"}, follow_redirects=True)
        deleted = moderator.post("/admin", data={"action": "delete_user", "user_id": str(target_id)}, follow_redirects=True)
        self.assertEqual(deleted.status_code, 200)
        self.assertIn("Пользователь «delete_target» и связанные с ним данные удалены.", deleted.get_data(as_text=True))
        with forum.app.app_context():
            db = forum.get_db()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users WHERE id=?", (target_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM questions WHERE id=?", (target_question_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM answers WHERE id=?", (target_answer_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND kind='answer' "
                "AND question_id=? AND is_read=0", (recipient_id, other_question_id),
            ).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM dm_invites WHERE id=?", (invite_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM conversations WHERE id=?", (conversation_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE conversation_id=?", (conversation_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM message_images WHERE filename=?",
                                        (deleted_message_image,)).fetchone()[0], 0)
        self.assertFalse((TEMP_UPLOAD_DIR / deleted_message_image).exists())

        protected = moderator.post("/admin", data={"action": "delete_user", "user_id": str(user_id("moderator"))}, follow_redirects=True)
        self.assertIn("Нельзя заблокировать или удалить собственную учётную запись.", protected.get_data(as_text=True))

    def test_new_chat_menu_does_not_close_on_outside_click(self):
        client = forum.app.test_client()
        client.post("/login", data={"username": "irina", "password": "demo12345"}, follow_redirects=True)
        response = client.get("/messages")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('<details class="new-chat-details">', html)
        self.assertNotIn("newChatDetails", html)
        self.assertNotIn("document.addEventListener('click'", html)

    def test_admin_adds_multiple_tags_at_once(self):
        moderator = forum.app.test_client()
        moderator.post("/login", data={"username": "moderator", "password": "moderator123"}, follow_redirects=True)
        response = moderator.post("/admin", data={
            "action": "add_tags",
            "names": "Rust, Go\nSQLite; TypeScript",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Добавлено тегов: 4.", response.get_data(as_text=True))
        with forum.app.app_context():
            slugs = {row["slug"] for row in forum.get_db().execute(
                "SELECT slug FROM tags WHERE slug IN ('rust','go','sqlite','typescript')"
            ).fetchall()}
        self.assertEqual(slugs, {"rust", "go", "sqlite", "typescript"})

    def test_new_tag_request_publishes_immediately_then_approval_attaches_it(self):
        author = forum.app.test_client()
        make_user(author, "tag_suggester", "tag-suggester@example.test")
        title = "Как связать сервисы через GraphQL Federation?"
        response = author.post("/ask", data={
            "title": title,
            "body": "Нужно объединить несколько GraphQL-сервисов в одну схему и понять порядок настройки.",
            "suggested_tag": "GraphQL Federation",
            "tag_reason": "Для вопросов про композицию и маршрутизацию GraphQL-схем.",
        }, follow_redirects=True)
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Вопрос опубликован.", html)
        self.assertIn("Предложение нового тега отправлено модератору на проверку.", html)
        self.assertIn("На рассмотрении у модератора", html)

        with forum.app.app_context():
            db = forum.get_db()
            question = db.execute("SELECT id,is_hidden FROM questions WHERE title=?", (title,)).fetchone()
            self.assertIsNotNone(question)
            self.assertEqual(question["is_hidden"], 0)
            question_id = question["id"]
            tag_request = db.execute(
                "SELECT id,status,slug FROM tag_requests WHERE question_id=?", (question_id,)
            ).fetchone()
            self.assertEqual(tag_request["status"], "pending")
            request_id = tag_request["id"]
            self.assertEqual(tag_request["slug"], "graphql-federation")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=?", (question_id,)).fetchone()[0], 0)

        anonymous = forum.app.test_client()
        public_detail = anonymous.get(f"/question/{question_id}").get_data(as_text=True)
        self.assertNotIn("Предложения тегов", public_detail)
        self.assertNotIn("GraphQL Federation", anonymous.get("/?tag=graphql-federation").get_data(as_text=True))

        moderator = forum.app.test_client()
        moderator.post("/login", data={"username": "moderator", "password": "moderator123"}, follow_redirects=True)
        queue = moderator.get("/admin").get_data(as_text=True)
        self.assertIn("Предложения новых тегов", queue)
        self.assertIn("GraphQL Federation", queue)
        self.assertIn("композицию и маршрутизацию GraphQL-схем", queue)
        approved = moderator.post("/admin", data={
            "action": "approve_tag_request",
            "request_id": str(request_id),
        }, follow_redirects=True)
        self.assertEqual(approved.status_code, 200)
        self.assertIn("Тег «GraphQL Federation» добавлен и привязан к вопросу.", approved.get_data(as_text=True))

        with forum.app.app_context():
            db = forum.get_db()
            new_tag = db.execute("SELECT id FROM tags WHERE slug='graphql-federation'").fetchone()
            self.assertIsNotNone(new_tag)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM question_tags WHERE question_id=? AND tag_id=?",
                (question_id, new_tag["id"]),
            ).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT status FROM tag_requests WHERE id=?", (request_id,)).fetchone()[0], "approved")

        self.assertIn(title, anonymous.get("/?tag=graphql-federation").get_data(as_text=True))
        owner_detail = author.get(f"/question/{question_id}").get_data(as_text=True)
        self.assertIn("Добавлен и привязан", owner_detail)
        self.assertIn("# GraphQL Federation", owner_detail)

    def test_tag_request_can_be_merged_or_rejected_without_unpublishing_question(self):
        author = forum.app.test_client()
        make_user(author, "tag_merger", "tag-merger@example.test")
        merge_title = "Как объединить типы в Python 3.13?"
        merged_page = author.post("/ask", data={
            "title": merge_title,
            "body": "Хочу понять изменения типовой системы и найти материалы по новой версии Python.",
            "tags": [str(tag_id("python"))],
            "suggested_tag": "Python 3.13",
            "tag_reason": "Нужен тег для вопросов про нововведения этой версии.",
        }, follow_redirects=True)
        self.assertEqual(merged_page.status_code, 200)
        with forum.app.app_context():
            db = forum.get_db()
            merge_question_id = db.execute("SELECT id FROM questions WHERE title=?", (merge_title,)).fetchone()["id"]
            merge_request_id = db.execute("SELECT id FROM tag_requests WHERE question_id=?", (merge_question_id,)).fetchone()["id"]

        moderator = forum.app.test_client()
        moderator.post("/login", data={"username": "moderator", "password": "moderator123"}, follow_redirects=True)
        merged = moderator.post("/admin", data={
            "action": "merge_tag_request",
            "request_id": str(merge_request_id),
            "target_tag_id": str(tag_id("python")),
        }, follow_redirects=True)
        self.assertIn("Предложение объединено с тегом «Python».", merged.get_data(as_text=True))
        with forum.app.app_context():
            db = forum.get_db()
            self.assertEqual(db.execute("SELECT status FROM tag_requests WHERE id=?", (merge_request_id,)).fetchone()[0], "merged")
            self.assertIsNotNone(db.execute("SELECT 1 FROM question_tags WHERE question_id=? AND tag_id=?",
                                             (merge_question_id, tag_id("python"))).fetchone())
            self.assertIsNone(db.execute("SELECT id FROM tags WHERE slug='python-3-13'").fetchone())
        self.assertIn("Объединён с #Python", author.get(f"/question/{merge_question_id}").get_data(as_text=True))
        self.assertIn(merge_title, author.get("/?tag=python").get_data(as_text=True))

        reject_author = forum.app.test_client()
        make_user(reject_author, "tag_rejecter", "tag-rejecter@example.test")
        reject_title = "Как настроить неизвестную тестовую библиотеку?"
        rejected_page = reject_author.post("/ask", data={
            "title": reject_title,
            "body": "Проверяю, что отказ в новом теге не скрывает и не удаляет опубликованный вопрос.",
            "tags": [str(tag_id("python"))],
            "suggested_tag": "Temporary Framework X",
            "tag_reason": "Пока неизвестно, подходит ли тема форуму.",
        }, follow_redirects=True)
        self.assertEqual(rejected_page.status_code, 200)
        with forum.app.app_context():
            db = forum.get_db()
            reject_question_id = db.execute("SELECT id FROM questions WHERE title=?", (reject_title,)).fetchone()["id"]
            reject_request_id = db.execute("SELECT id FROM tag_requests WHERE question_id=?", (reject_question_id,)).fetchone()["id"]

        rejected = moderator.post("/admin", data={
            "action": "reject_tag_request",
            "request_id": str(reject_request_id),
            "review_note": "Тема слишком узкая для отдельного тега.",
        }, follow_redirects=True)
        self.assertIn("Предложение тега «Temporary Framework X» отклонено.", rejected.get_data(as_text=True))
        with forum.app.app_context():
            db = forum.get_db()
            question = db.execute("SELECT is_hidden FROM questions WHERE id=?", (reject_question_id,)).fetchone()
            self.assertIsNotNone(question)
            self.assertEqual(question["is_hidden"], 0)
            self.assertEqual(db.execute("SELECT status FROM tag_requests WHERE id=?", (reject_request_id,)).fetchone()[0], "rejected")
            self.assertIsNone(db.execute("SELECT id FROM tags WHERE slug='temporary-framework-x'").fetchone())
            self.assertIsNotNone(db.execute("SELECT 1 FROM question_tags WHERE question_id=? AND tag_id=?",
                                            (reject_question_id, tag_id("python"))).fetchone())
        reject_detail = reject_author.get(f"/question/{reject_question_id}")
        self.assertEqual(reject_detail.status_code, 200)
        self.assertIn("Отклонён: Тема слишком узкая для отдельного тега.", reject_detail.get_data(as_text=True))
        self.assertIn(reject_title, forum.app.test_client().get("/").get_data(as_text=True))

    def test_new_tag_requires_reason_and_room_for_moderated_tag(self):
        client = forum.app.test_client()
        make_user(client, "tag_validation", "tag-validation@example.test")
        missing_reason_title = "Предложение тега без пояснения"
        response = client.post("/ask", data={
            "title": missing_reason_title,
            "body": "Вопрос не должен публиковаться, если пояснение к предложенному тегу не заполнено.",
            "suggested_tag": "Cloud Observability",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("пояснение к предложению", response.get_data(as_text=True))
        with forum.app.app_context():
            self.assertIsNone(forum.get_db().execute("SELECT id FROM questions WHERE title=?", (missing_reason_title,)).fetchone())
            five_tags = [row["id"] for row in forum.get_db().execute("SELECT id FROM tags ORDER BY id LIMIT 5").fetchall()]

        full_question_title = "Пять тегов плюс предложение нового"
        response = client.post("/ask", data={
            "title": full_question_title,
            "body": "Для модерации нужно оставить место, чтобы после одобрения тег был привязан к вопросу.",
            "tags": [str(tag) for tag in five_tags],
            "suggested_tag": "Cloud Observability",
            "tag_reason": "Собирает вопросы о метриках и трассировках.",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Оставьте свободное место для нового тега", response.get_data(as_text=True))
        with forum.app.app_context():
            self.assertIsNone(forum.get_db().execute("SELECT id FROM questions WHERE title=?", (full_question_title,)).fetchone())

    def test_images_are_uploaded_for_questions_and_answers(self):
        author = forum.app.test_client()
        make_user(author, "image_author", "image-author@example.test")
        question_data = MultiDict([
            ("title", "Как отметить область на скриншоте?"),
            ("body", "На изображении показана ошибка и важный участок интерфейса."),
            ("tags", str(tag_id())),
            ("images", (io.BytesIO(tiny_png()), "screen-one.png")),
            ("images", (io.BytesIO(tiny_png()), "screen-two.png")),
        ])
        response = author.post("/ask", data=question_data, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("post-image", response.get_data(as_text=True))
        with forum.app.app_context():
            db = forum.get_db()
            question_id = db.execute("SELECT id FROM questions WHERE title=?", ("Как отметить область на скриншоте?",)).fetchone()["id"]
            question_image_count = db.execute("SELECT COUNT(*) FROM post_images WHERE question_id=?", (question_id,)).fetchone()[0]
            image_filename = db.execute("SELECT filename FROM post_images WHERE question_id=? ORDER BY position LIMIT 1", (question_id,)).fetchone()[0]
        self.assertEqual(question_image_count, 2)
        served_image = author.get(f"/uploads/{image_filename}")
        self.assertEqual(served_image.status_code, 200)
        self.assertEqual(served_image.mimetype, "image/png")
        served_image.close()

        responder = forum.app.test_client()
        responder.post("/login", data={"username": "max", "password": "demo12345"}, follow_redirects=True)
        answer_data = MultiDict([
            ("body", "На приложенном фрагменте отметил нужную строку."),
            ("images", (io.BytesIO(tiny_png()), "answer-mark.png")),
        ])
        answer_response = responder.post(f"/question/{question_id}", data=answer_data, follow_redirects=True)
        self.assertEqual(answer_response.status_code, 200)
        with forum.app.app_context():
            db = forum.get_db()
            answer_id = db.execute("SELECT id FROM answers WHERE question_id=? ORDER BY id DESC LIMIT 1", (question_id,)).fetchone()[0]
            answer_image_count = db.execute("SELECT COUNT(*) FROM post_images WHERE answer_id=?", (answer_id,)).fetchone()[0]
        self.assertEqual(answer_image_count, 1)
        detail = author.get(f"/question/{question_id}").get_data(as_text=True)
        self.assertEqual(detail.count('class="post-image"'), 3)
        self.assertIn('data-image-editor', detail)
        edit_page = responder.get(f"/question/{question_id}").get_data(as_text=True)
        self.assertIn('data-existing-count="1"', edit_page)
        edit_answer_data = MultiDict([
            ("body", "На приложенном фрагменте отметил нужную строку."),
            ("images", (io.BytesIO(tiny_png()), "answer-extra.png")),
        ])
        edited_answer = responder.post(f"/answer/{answer_id}/edit", data=edit_answer_data, follow_redirects=True)
        self.assertEqual(edited_answer.status_code, 200)
        with forum.app.app_context():
            self.assertEqual(forum.get_db().execute("SELECT COUNT(*) FROM post_images WHERE answer_id=?", (answer_id,)).fetchone()[0], 2)
        script_response = author.get("/static/image-editor.js")
        editor_script = script_response.get_data(as_text=True)
        script_response.close()
        self.assertIn("canvas.toBlob", editor_script)
        self.assertIn("pointermove", editor_script)
        self.assertIn("items.push(item);", editor_script)
        self.assertIn("input.files = transfer.files;", editor_script)

    def test_printable_question_and_admin_page(self):
        client = forum.app.test_client()
        self.assertEqual(client.get("/question/1/print").status_code, 200)
        admin = forum.app.test_client()
        admin.post("/login", data={"username": "moderator", "password": "moderator123"}, follow_redirects=True)
        response = admin.get("/admin")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Пользователи", html)
        self.assertIn('class="admin-section-title"', html)
        self.assertIn("Администратор защищён", html)

    def test_non_admin_cannot_open_admin_panel(self):
        client = forum.app.test_client()
        client.post("/login", data={"username": "irina", "password": "demo12345"}, follow_redirects=True)
        self.assertEqual(client.get("/admin").status_code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)

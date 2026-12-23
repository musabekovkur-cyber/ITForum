
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE CHECK(length(username) BETWEEN 3 AND 30),
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
    is_banned INTEGER NOT NULL DEFAULT 0 CHECK(is_banned IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE CHECK(length(name) BETWEEN 1 AND 30),
    slug TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL CHECK(length(title) BETWEEN 8 AND 120),
    body TEXT NOT NULL CHECK(length(body) BETWEEN 20 AND 5000),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT,
    is_hidden INTEGER NOT NULL DEFAULT 0 CHECK(is_hidden IN (0,1)),
    accepted_answer_id INTEGER REFERENCES answers(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS question_tags (
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY(question_id, tag_id)
);
CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL CHECK(length(body) BETWEEN 5 AND 3000),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT,
    is_hidden INTEGER NOT NULL DEFAULT 0 CHECK(is_hidden IN (0,1))
);
CREATE TABLE IF NOT EXISTS post_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER REFERENCES questions(id) ON DELETE CASCADE,
    answer_id INTEGER REFERENCES answers(id) ON DELETE CASCADE,
    filename TEXT NOT NULL UNIQUE,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK ((question_id IS NOT NULL AND answer_id IS NULL) OR
           (question_id IS NULL AND answer_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_post_images_question ON post_images(question_id,position,id);
CREATE INDEX IF NOT EXISTS idx_post_images_answer ON post_images(answer_id,position,id);
CREATE TABLE IF NOT EXISTS tag_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    requester_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK(length(name) BETWEEN 2 AND 30),
    slug TEXT NOT NULL CHECK(length(slug) BETWEEN 1 AND 80),
    reason TEXT NOT NULL CHECK(length(reason) BETWEEN 5 AND 300),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','merged','rejected')),
    resolved_tag_id INTEGER REFERENCES tags(id) ON DELETE SET NULL,
    reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    review_note TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tag_requests_status_created ON tag_requests(status,created_at,id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_pending_tag_request_question
ON tag_requests(question_id) WHERE status='pending';
CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_tag_request_question_slug
ON tag_requests(question_id,slug) WHERE status='pending';
CREATE TABLE IF NOT EXISTS dm_invites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id INTEGER NOT NULL REFERENCES users(id),
    recipient_id INTEGER NOT NULL REFERENCES users(id),
    note TEXT NOT NULL CHECK(length(note) BETWEEN 1 AND 500),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','accepted','rejected')),
    sender_accepted INTEGER NOT NULL DEFAULT 0 CHECK(sender_accepted IN (0,1)),
    recipient_accepted INTEGER NOT NULL DEFAULT 0 CHECK(recipient_accepted IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK(sender_id <> recipient_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_pending_invite
ON dm_invites(sender_id, recipient_id) WHERE status = 'pending';
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invite_id INTEGER NOT NULL UNIQUE REFERENCES dm_invites(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    sender_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 2000),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS message_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    filename TEXT NOT NULL UNIQUE,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_message_images_message ON message_images(message_id,position,id);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK(kind IN ('answer','message','invite')),
    question_id INTEGER REFERENCES questions(id) ON DELETE CASCADE,
    conversation_id INTEGER REFERENCES conversations(id) ON DELETE CASCADE,
    invite_id INTEGER REFERENCES dm_invites(id) ON DELETE CASCADE,
    summary TEXT NOT NULL CHECK(length(summary) BETWEEN 1 AND 500),
    is_read INTEGER NOT NULL DEFAULT 0 CHECK(is_read IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK ((kind='answer' AND question_id IS NOT NULL AND conversation_id IS NULL AND invite_id IS NULL) OR
           (kind='message' AND question_id IS NULL AND conversation_id IS NOT NULL AND invite_id IS NULL) OR
           (kind='invite' AND question_id IS NULL AND conversation_id IS NULL AND invite_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_notifications_user_read_created
ON notifications(user_id,is_read,created_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS idx_questions_created ON questions(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_answers_question ON answers(question_id, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, created_at);


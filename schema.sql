CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tx_type TEXT NOT NULL CHECK(tx_type IN ('INCOME', 'PROFIT', 'EXPENSE')),
    status TEXT NOT NULL DEFAULT 'APPROVED' CHECK(status IN ('PENDING', 'APPROVED')),
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    amount REAL NOT NULL CHECK(amount > 0),
    description TEXT,
    person_name TEXT NOT NULL,
    receipt_file TEXT,
    before_photo TEXT,
    after_photo TEXT,
    location_tag TEXT,
    month_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    approved_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_transactions_month_key ON transactions(month_key);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_type TEXT NOT NULL CHECK(action_type IN ('CREATE', 'EDIT', 'DELETE', 'APPROVE')),
    tx_id INTEGER,
    actor_user TEXT NOT NULL,
    details TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS villager_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tx_id INTEGER,
    villager_name TEXT NOT NULL,
    question TEXT NOT NULL,
    reply TEXT,
    replied_by TEXT,
    created_at TEXT NOT NULL,
    replied_at TEXT
);

CREATE TABLE IF NOT EXISTS announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Notice',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wish_banners (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    subtitle TEXT,
    media_type TEXT NOT NULL DEFAULT 'image' CHECK(media_type IN ('image', 'video')),
    media_ref TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);



    
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name VARCHAR(120) NOT NULL,
        email VARCHAR(180) NOT NULL UNIQUE,
        password VARCHAR(255 NOT NULL,
        role VARCHAR(32) NOT NULL DEFAULT 'VIEWER',
        created_at VARCHAR(32) NOT NULL
    )
    

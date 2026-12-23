import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal

from flask import g

from .config import (
    DB_PATH,
    DEFAULT_EVENT_NAME,
    DEFAULT_REMINDER_HOURS,
    HOLD_MINUTES,
)
from .utils import bounded_int, money_cents, utcnow


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=15)
        g.db.row_factory = sqlite3.Row
    return g.db


def init_db():
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.execute("BEGIN IMMEDIATE")
    db.execute("""
        CREATE TABLE IF NOT EXISTS tables (
            id INTEGER PRIMARY KEY,
            number INTEGER UNIQUE NOT NULL,
            status TEXT NOT NULL DEFAULT 'free',  -- free, held, booked
            held_at TEXT,
            registration_id INTEGER,
            pos_x REAL,  -- position on the floor plan in % (0-100), NULL = no floor plan marker
            pos_y REAL
        )
        """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS registrations (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            phone TEXT,
            table_id INTEGER NOT NULL,
            paypal_order_id TEXT,
            status TEXT NOT NULL DEFAULT 'pending',  -- pending, paid, cancelled
            created_at TEXT NOT NULL,
            price REAL,
            voucher_code TEXT,
            payment_method TEXT NOT NULL DEFAULT 'paypal'  -- paypal, sepa
        )
        """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS vouchers (
            id INTEGER PRIMARY KEY,
            code TEXT UNIQUE NOT NULL,
            max_uses INTEGER NOT NULL DEFAULT 1,
            used_count INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
        """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS faq (
            id INTEGER PRIMARY KEY,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """)
    db.execute(
        "INSERT OR IGNORE INTO settings (key, value) VALUES ('payment_methods', 'sepa')"
    )
    # Migration for existing databases with an older schema
    table_cols = [r[1] for r in db.execute("PRAGMA table_info(tables)").fetchall()]
    if "pos_x" not in table_cols:
        db.execute("ALTER TABLE tables ADD COLUMN pos_x REAL")
    if "pos_y" not in table_cols:
        db.execute("ALTER TABLE tables ADD COLUMN pos_y REAL")

    reg_cols = [r[1] for r in db.execute("PRAGMA table_info(registrations)").fetchall()]
    if "price" not in reg_cols:
        db.execute("ALTER TABLE registrations ADD COLUMN price REAL")
    if "voucher_code" not in reg_cols:
        db.execute("ALTER TABLE registrations ADD COLUMN voucher_code TEXT")
    if "payment_method" not in reg_cols:
        db.execute(
            "ALTER TABLE registrations ADD COLUMN payment_method TEXT NOT NULL DEFAULT 'paypal'"
        )
    if "reminder_sent" not in reg_cols:
        db.execute("ALTER TABLE registrations ADD COLUMN reminder_sent INTEGER NOT NULL DEFAULT 0")

    # Serialize schema upgrades across WSGI workers and preserve existing bookings.
    additions = {
        "expires_at": "TEXT",
        "create_attempted_at": "TEXT",
        "edit_version": "INTEGER NOT NULL DEFAULT 0",
        "owner_id": "TEXT",
        "create_request_id": "TEXT",
        "capture_request_id": "TEXT",
        "payment_reference": "TEXT",
        "payment_received_at": "TEXT",
        "payment_review": "INTEGER NOT NULL DEFAULT 0",
        "event_id": "INTEGER",
        "cancel_reason": "TEXT",
        "cancel_requested_at": "TEXT",
        "cancel_request_note": "TEXT",
        "cancel_declined_at": "TEXT",
    }
    for column, definition in additions.items():
        if column not in reg_cols:
            db.execute(f"ALTER TABLE registrations ADD COLUMN {column} {definition}")
    # Existing transfers must keep the reference already sent to the customer.
    db.execute(
        "UPDATE registrations SET payment_reference='FLOHMARKT-' || "
        "(SELECT number FROM tables WHERE tables.id=registrations.table_id) "
        "WHERE payment_method='sepa' AND payment_reference IS NULL"
    )
    db.execute("""
        CREATE TABLE IF NOT EXISTS payment_receipts (
            capture_id TEXT PRIMARY KEY,
            registration_id INTEGER NOT NULL,
            amount TEXT NOT NULL,
            currency TEXT NOT NULL,
            received_at TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS email_outbox (
            id INTEGER PRIMARY KEY,
            registration_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL DEFAULT 0,
            locked_until REAL NOT NULL DEFAULT 0,
            lease_token TEXT,
            sent_at TEXT,
            cancelled_at TEXT,
            last_error TEXT,
            UNIQUE(registration_id, kind)
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS registrations_paypal_order ON registrations(paypal_order_id)"
    )
    db.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            archived_at TEXT,
            snapshot TEXT  -- JSON copy of the content this event was run with
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS waitlist (
            id INTEGER PRIMARY KEY,
            event_id INTEGER NOT NULL,
            email TEXT NOT NULL COLLATE NOCASE,
            created_at TEXT NOT NULL,
            armed INTEGER NOT NULL DEFAULT 1,
            notified_at TEXT,
            notifications INTEGER NOT NULL DEFAULT 0,
            UNIQUE(event_id, email)
        )
    """)
    waitlist_cols = [r[1] for r in db.execute("PRAGMA table_info(waitlist)")]
    if "confirmed_at" not in waitlist_cols:
        db.execute("ALTER TABLE waitlist ADD COLUMN confirmed_at TEXT")
        db.execute("ALTER TABLE waitlist ADD COLUMN confirm_sent_at TEXT")
        db.execute("UPDATE waitlist SET confirmed_at=created_at")
    db.execute("""
        CREATE TABLE IF NOT EXISTS admin_sessions (
            token_hash TEXT PRIMARY KEY,
            password_key TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
    """)
    # Exactly one event is active at a time; everything booked belongs to it.
    # Older databases get that event retroactively so existing registrations
    # stay visible instead of disappearing behind the archive filter.
    active_event_row = db.execute("SELECT id FROM events WHERE archived_at IS NULL").fetchone()
    if active_event_row is None:
        oldest = db.execute("SELECT MIN(created_at) FROM registrations").fetchone()[0]
        db.execute(
            "INSERT INTO events (name, created_at) VALUES (?, ?)",
            (DEFAULT_EVENT_NAME, oldest or utcnow().isoformat()),
        )
        active_event_row = db.execute("SELECT id FROM events WHERE archived_at IS NULL").fetchone()
    db.execute("UPDATE registrations SET event_id=? WHERE event_id IS NULL", (active_event_row[0],))
    db.execute("CREATE INDEX IF NOT EXISTS registrations_event ON registrations(event_id)")

    migrate_event_configuration(db, active_event_row[0])

    # Seed a few placeholder FAQ entries on first run so the admin has
    # something concrete to edit/replace rather than an empty list; never
    # re-seeds once the admin has added or removed anything.
    faq_count = db.execute("SELECT COUNT(*) FROM faq").fetchone()[0]
    if faq_count == 0:
        placeholder_faq = [
            ("Muss ich meinen Tisch selbst aufbauen?", "<Bitte hier die Antwort eintragen>"),
            (
                "Was passiert, wenn ich nicht rechtzeitig bezahle?",
                "<Bitte hier die Antwort eintragen>",
            ),
            ("Kann ich meine Reservierung stornieren?", "<Bitte hier die Antwort eintragen>"),
        ]
        now_iso = utcnow().isoformat()
        for question, answer in placeholder_faq:
            db.execute(
                "INSERT INTO faq (question, answer, created_at) VALUES (?, ?, ?)",
                (question, answer, now_iso),
            )

    db.commit()
    db.close()


def migrate_event_configuration(db, event_id):
    """One-time import. Environment variables never override persisted settings."""
    event_cols = {r[1] for r in db.execute("PRAGMA table_info(events)")}
    for name, definition in {
        "sepa_hold_hours": "INTEGER",
        "payment_cutoff": "TEXT",
        "reminder_hours": f"INTEGER NOT NULL DEFAULT {DEFAULT_REMINDER_HOURS}",
    }.items():
        if name not in event_cols:
            db.execute(f"ALTER TABLE events ADD COLUMN {name} {definition}")
    db.execute("""CREATE TABLE IF NOT EXISTS tariffs (
        id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, name TEXT NOT NULL,
        amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
        visibility TEXT NOT NULL DEFAULT 'public', active INTEGER NOT NULL DEFAULT 1,
        all_tables INTEGER NOT NULL DEFAULT 1, UNIQUE(event_id, name))""")
    db.execute("""CREATE TABLE IF NOT EXISTS tariff_tables (
        tariff_id INTEGER NOT NULL, table_id INTEGER NOT NULL,
        PRIMARY KEY(tariff_id, table_id))""")
    cols = {r[1] for r in db.execute("PRAGMA table_info(tables)")}
    if "event_id" not in cols:
        db.execute("""CREATE TABLE tables_new (
            id INTEGER PRIMARY KEY, number INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'free',
            held_at TEXT, registration_id INTEGER, pos_x REAL, pos_y REAL,
            event_id INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1, tariff_id INTEGER,
            UNIQUE(event_id, number))""")
        db.execute(
            "INSERT INTO tables_new (id, number, status, held_at, registration_id, pos_x, pos_y, event_id) "
            "SELECT id, number, status, held_at, registration_id, pos_x, pos_y, ? FROM tables",
            (event_id,),
        )
        db.execute("DROP TABLE tables")
        db.execute("ALTER TABLE tables_new RENAME TO tables")
    for table, additions in {
        "vouchers": {"tariff_id": "INTEGER"},
        "registrations": {
            "tariff_id": "INTEGER",
            "tariff_name": "TEXT",
            "base_price_cents": "INTEGER",
            "price_cents": "INTEGER",
        },
    }.items():
        cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        for name, definition in additions.items():
            if name not in cols:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    if db.execute("SELECT 1 FROM settings WHERE key='event_configuration_v1'").fetchone():
        return
    existing = db.execute("SELECT COUNT(*) FROM tables").fetchone()[0] > 0
    legacy = existing or any(
        key in os.environ
        for key in ("PRICE", "PRICE_STANDARD", "PRICE_INTERNAL", "NUM_TABLES", "SEPA_HOLD_HOURS")
    )
    if legacy:
        standard = money_cents(os.environ.get("PRICE_STANDARD", os.environ.get("PRICE", "15")))
        internal = money_cents(os.environ.get("PRICE_INTERNAL", str(Decimal(standard) / 100)))
        hours = bounded_int(os.environ.get("SEPA_HOLD_HOURS", "48"), 1, 8760)
        db.execute("UPDATE events SET sepa_hold_hours=? WHERE id=?", (hours, event_id))
        standard_id = db.execute(
            "INSERT INTO tariffs(event_id,name,amount_cents) VALUES (?, 'Standard', ?)",
            (event_id, standard),
        ).lastrowid
        internal_id = db.execute(
            "INSERT INTO tariffs(event_id,name,amount_cents,visibility) VALUES (?, 'Intern', ?, 'code')",
            (event_id, internal),
        ).lastrowid
        count = bounded_int(os.environ.get("NUM_TABLES", "0" if existing else "30"), 0, 10000)
        for number in range(1, count + 1):
            db.execute(
                "INSERT OR IGNORE INTO tables(number,event_id) VALUES (?,?)", (number, event_id)
            )
        db.execute("UPDATE tables SET tariff_id=? WHERE event_id=?", (standard_id, event_id))
        db.execute("UPDATE vouchers SET tariff_id=?", (internal_id,))
        # Freeze legacy deadlines before the global configuration disappears.
        for row in db.execute(
            "SELECT id,created_at,payment_method FROM registrations WHERE expires_at IS NULL"
        ).fetchall():
            duration = (
                timedelta(hours=hours) if row[2] == "sepa" else timedelta(minutes=HOLD_MINUTES)
            )
            db.execute(
                "UPDATE registrations SET expires_at=? WHERE id=?",
                ((datetime.fromisoformat(row[1]) + duration).isoformat(), row[0]),
            )
        db.execute(
            "UPDATE registrations SET tariff_name=CASE WHEN voucher_code IS NULL THEN 'Standard' ELSE 'Intern' END, "
            "price_cents=CAST(ROUND(price*100) AS INTEGER), base_price_cents=?",
            (standard,),
        )
    db.execute("INSERT INTO settings(key,value) VALUES ('event_configuration_v1','1')")


def get_setting(db, key, default=None):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key, value):
    db.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    db.commit()


@contextmanager
def write_transaction(db):
    """Acquire the write lock before reading any state used by a state transition."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except Exception:
        db.rollback()
        raise

#!/usr/bin/env python3
"""Small, dependency-free REST API and static server for BloodLink."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "app"
DB_PATH = Path(os.environ.get("APP_DB_PATH", ROOT / "data" / "blood_match.db"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
COOKIE_NAME = "bloodlink_session"
SESSION_SECONDS = 60 * 60 * 24 * 7
PASSWORD_ITERATIONS = 310_000
MAX_BODY_BYTES = 16_384
BLOOD_GROUPS = {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}
URGENCY_LEVELS = {"routine", "urgent", "emergency"}
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_db() -> None:
    with connect_db() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('donor', 'recipient', 'both')),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS donors (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                blood_group TEXT NOT NULL,
                city TEXT NOT NULL,
                phone TEXT NOT NULL,
                sms_opt_in INTEGER NOT NULL DEFAULT 0 CHECK (sms_opt_in IN (0, 1)),
                available INTEGER NOT NULL DEFAULT 1 CHECK (available IN (0, 1)),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS blood_requests (
                id INTEGER PRIMARY KEY,
                tracking_code TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                blood_group TEXT NOT NULL,
                city TEXT NOT NULL,
                units INTEGER NOT NULL CHECK (units BETWEEN 1 AND 10),
                urgency TEXT NOT NULL CHECK (urgency IN ('routine', 'urgent', 'emergency')),
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'matched', 'fulfilled', 'cancelled')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY,
                request_id INTEGER NOT NULL REFERENCES blood_requests(id) ON DELETE CASCADE,
                donor_user_id INTEGER NOT NULL REFERENCES donors(user_id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS request_responses (
                id INTEGER PRIMARY KEY,
                request_id INTEGER NOT NULL REFERENCES blood_requests(id) ON DELETE CASCADE,
                donor_user_id INTEGER NOT NULL REFERENCES donors(user_id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                UNIQUE(request_id, donor_user_id)
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_donors_search
                ON donors(blood_group, city, available);
            CREATE INDEX IF NOT EXISTS idx_requests_owner
                ON blood_requests(user_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_notifications_request
                ON notifications(request_id);
            CREATE INDEX IF NOT EXISTS idx_responses_request
                ON request_responses(request_id);
            """
        )


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt.hex()}${derived.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, expected_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(derived.hex(), expected_hex)
    except (ValueError, TypeError):
        return False


def clean_text(value: Any, label: str, maximum: int, minimum: int = 1) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"{label} must be between {minimum} and {maximum} characters.")
    return value


def validate_blood_group(value: Any) -> str:
    group = clean_text(value, "Blood group", 3).upper()
    if group not in BLOOD_GROUPS:
        raise ValueError("Choose a valid blood group.")
    return group


def send_twilio_sms(phone: str, message: str) -> tuple[str, str]:
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    sender = os.environ.get("TWILIO_FROM_NUMBER", "").strip()
    if not (sid and token and sender):
        return "not_configured", "Twilio credentials are not configured."

    url = f"https://api.twilio.com/2010-04-01/Accounts/{urllib.parse.quote(sid)}/Messages.json"
    body = urllib.parse.urlencode(
        {"To": phone, "From": sender, "Body": message}
    ).encode("utf-8")
    credentials = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            response_body = json.loads(response.read(4096))
        return "sent", str(response_body.get("sid", "Message accepted by Twilio."))
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        reason = getattr(error, "reason", error)
        return "failed", f"Twilio delivery failed: {str(reason)[:180]}"


class APIError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


class BloodLinkHandler(BaseHTTPRequestHandler):
    server_version = "BloodLink/1.0"
    sys_version = ""

    def log_message(self, _format: str, *args: Any) -> None:
        # Avoid recording client IP addresses, query strings, or request bodies.
        path = urllib.parse.urlsplit(self.path).path
        print(f"{self.log_date_time_string()} {self.command} {path}")

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' https://cdn.jsdelivr.net; "
            "script-src 'self'; img-src 'self' data:; connect-src 'self'; "
            "base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
        )
        super().end_headers()

    def send_json(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def read_json(self) -> dict[str, Any]:
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, "Invalid content length.") from error
        if size <= 0 or size > MAX_BODY_BYTES:
            raise APIError(HTTPStatus.BAD_REQUEST, "Request body is empty or too large.")
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise APIError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Send data as JSON.")
        try:
            body = json.loads(self.rfile.read(size))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise APIError(HTTPStatus.BAD_REQUEST, "Request body must be valid JSON.") from error
        if not isinstance(body, dict):
            raise APIError(HTTPStatus.BAD_REQUEST, "Request body must be a JSON object.")
        return body

    def session_token(self) -> str | None:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = cookie.get(COOKIE_NAME)
        token = morsel.value if morsel else ""
        return token if re.fullmatch(r"[A-Za-z0-9_-]{32,100}", token) else None

    def current_user(self) -> sqlite3.Row:
        token = self.session_token()
        if not token:
            raise APIError(HTTPStatus.UNAUTHORIZED, "Sign in to continue.")
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        with connect_db() as db:
            row = db.execute(
                """
                SELECT users.id, users.full_name, users.email, users.role
                FROM sessions JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (token_hash, int(time.time())),
            ).fetchone()
        if row is None:
            raise APIError(HTTPStatus.UNAUTHORIZED, "Your session expired. Sign in again.")
        return row

    def set_session_cookie(self, token: str, max_age: int) -> None:
        secure = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
        flags = f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"
        if secure:
            flags += "; Secure"
        self.send_header("Set-Cookie", flags)

    def do_GET(self) -> None:
        try:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/api/health":
                self.send_json(HTTPStatus.OK, {"status": "ok"})
            elif parsed.path == "/api/me":
                user = self.current_user()
                with connect_db() as db:
                    donor = db.execute(
                        """SELECT blood_group, city, phone, sms_opt_in, available
                           FROM donors WHERE user_id = ?""",
                        (user["id"],),
                    ).fetchone()
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "user": {
                            "id": user["id"], "name": user["full_name"],
                            "email": user["email"], "role": user["role"],
                        },
                        "donor": dict(donor) if donor else None,
                    },
                )
            elif parsed.path == "/api/donors":
                self.list_donors(urllib.parse.parse_qs(parsed.query))
            elif parsed.path == "/api/matches":
                self.list_matches(self.current_user())
            elif parsed.path == "/api/requests":
                self.list_requests(self.current_user())
            elif parsed.path.startswith("/api/requests/"):
                self.get_request(parsed.path.rsplit("/", 1)[-1], self.current_user())
            elif parsed.path.startswith("/api/"):
                raise APIError(HTTPStatus.NOT_FOUND, "API endpoint not found.")
            else:
                self.serve_static(parsed.path)
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_POST(self) -> None:
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/register":
                self.register()
            elif path == "/api/login":
                self.login()
            elif path == "/api/logout":
                self.logout()
            elif path == "/api/requests":
                self.create_request(self.current_user())
            elif re.fullmatch(r"/api/requests/[0-9]+/respond", path):
                self.respond_to_request(path.split("/")[-2], self.current_user())
            else:
                raise APIError(HTTPStatus.NOT_FOUND, "API endpoint not found.")
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_PATCH(self) -> None:
        try:
            path = urllib.parse.urlsplit(self.path).path
            user = self.current_user()
            if path == "/api/donors/me":
                self.update_donor(user)
            elif path.startswith("/api/requests/"):
                self.update_request(path.rsplit("/", 1)[-1], user)
            else:
                raise APIError(HTTPStatus.NOT_FOUND, "API endpoint not found.")
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except (BrokenPipeError, ConnectionResetError):
            return

    def register(self) -> None:
        data = self.read_json()
        name = clean_text(data.get("name"), "Name", 100)
        email = clean_text(data.get("email"), "Email", 254).lower()
        if not EMAIL_RE.fullmatch(email):
            raise APIError(HTTPStatus.BAD_REQUEST, "Enter a valid email address.")
        password = data.get("password")
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise APIError(HTTPStatus.BAD_REQUEST, "Password must be 12-256 characters.")
        role = data.get("role", "recipient")
        if not isinstance(role, str) or role not in {"donor", "recipient", "both"}:
            raise APIError(HTTPStatus.BAD_REQUEST, "Choose donor, recipient, or both.")
        donor = data.get("donor")
        if role in {"donor", "both"}:
            if not isinstance(donor, dict):
                raise APIError(HTTPStatus.BAD_REQUEST, "Donor profile details are required.")
            try:
                donor = {
                    "blood_group": validate_blood_group(donor.get("blood_group")),
                    "city": clean_text(donor.get("city"), "City", 100),
                    "phone": clean_text(donor.get("phone"), "Phone number", 25),
                    "sms_opt_in": donor.get("sms_opt_in") is True,
                }
            except ValueError as error:
                raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
            if not re.fullmatch(r"\+?[0-9 ()-]{7,25}", donor["phone"]):
                raise APIError(HTTPStatus.BAD_REQUEST, "Enter a valid phone number.")

        try:
            with connect_db() as db:
                cursor = db.execute(
                    "INSERT INTO users (full_name, email, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
                    (name, email, hash_password(password), role, utc_now()),
                )
                user_id = cursor.lastrowid
                if donor:
                    db.execute(
                        """INSERT INTO donors
                           (user_id, blood_group, city, phone, sms_opt_in, created_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            user_id, donor["blood_group"], donor["city"], donor["phone"],
                            int(donor["sms_opt_in"]), utc_now(),
                        ),
                    )
        except sqlite3.IntegrityError as error:
            if "users.email" in str(error).lower() or "unique" in str(error).lower():
                raise APIError(HTTPStatus.CONFLICT, "An account with that email already exists.") from error
            raise
        token = secrets.token_urlsafe(32)
        with connect_db() as db:
            db.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (
                    hashlib.sha256(token.encode("ascii")).hexdigest(), user_id,
                    int(time.time()) + SESSION_SECONDS, utc_now(),
                ),
            )
        payload = json.dumps({"user": {"id": user_id, "name": name, "email": email, "role": role}}).encode()
        self.send_response(HTTPStatus.CREATED)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.set_session_cookie(token, SESSION_SECONDS)
        self.end_headers()
        self.wfile.write(payload)

    def login(self) -> None:
        data = self.read_json()
        email = clean_text(data.get("email"), "Email", 254).lower()
        password = data.get("password")
        if not isinstance(password, str) or len(password) > 256:
            raise APIError(HTTPStatus.BAD_REQUEST, "Enter your email and password.")
        with connect_db() as db:
            user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user is None or not verify_password(password, user["password_hash"]):
            raise APIError(HTTPStatus.UNAUTHORIZED, "Email or password is incorrect.")
        token = secrets.token_urlsafe(32)
        with connect_db() as db:
            db.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (
                    hashlib.sha256(token.encode("ascii")).hexdigest(), user["id"],
                    int(time.time()) + SESSION_SECONDS, utc_now(),
                ),
            )
        payload = json.dumps(
            {"user": {"id": user["id"], "name": user["full_name"], "email": user["email"], "role": user["role"]}}
        ).encode()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.set_session_cookie(token, SESSION_SECONDS)
        self.end_headers()
        self.wfile.write(payload)

    def logout(self) -> None:
        token = self.session_token()
        if token:
            with connect_db() as db:
                db.execute(
                    "DELETE FROM sessions WHERE token_hash = ?",
                    (hashlib.sha256(token.encode("ascii")).hexdigest(),),
                )
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Set-Cookie",
            f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0",
        )
        self.send_header("Content-Length", "15")
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    def list_donors(self, query: dict[str, list[str]]) -> None:
        # Login is required; contact details are never returned by this endpoint.
        self.current_user()
        blood_group = query.get("blood_group", [""])[0].strip().upper()
        city = query.get("city", [""])[0].strip()
        if blood_group and blood_group not in BLOOD_GROUPS:
            raise APIError(HTTPStatus.BAD_REQUEST, "Choose a valid blood group.")
        if len(city) > 100:
            raise APIError(HTTPStatus.BAD_REQUEST, "City must be 100 characters or fewer.")
        conditions = ["donors.available = 1"]
        params: list[Any] = []
        if blood_group:
            conditions.append("donors.blood_group = ?")
            params.append(blood_group)
        if city:
            conditions.append("donors.city LIKE ? ESCAPE '\\'")
            escaped = city.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%{escaped}%")
        sql = f"""
            SELECT users.full_name, donors.blood_group, donors.city
            FROM donors JOIN users ON users.id = donors.user_id
            WHERE {' AND '.join(conditions)}
            ORDER BY donors.city COLLATE NOCASE, users.full_name COLLATE NOCASE
            LIMIT 100
        """
        with connect_db() as db:
            rows = db.execute(sql, params).fetchall()
        self.send_json(
            HTTPStatus.OK,
            {"donors": [{"name": row["full_name"], "blood_group": row["blood_group"], "city": row["city"]} for row in rows]},
        )

    def create_request(self, user: sqlite3.Row) -> None:
        data = self.read_json()
        try:
            group = validate_blood_group(data.get("blood_group"))
            city = clean_text(data.get("city"), "City", 100)
            units = data.get("units", 1)
            if isinstance(units, bool) or not isinstance(units, int) or not 1 <= units <= 10:
                raise ValueError("Units must be a whole number between 1 and 10.")
            urgency = data.get("urgency", "urgent")
            if not isinstance(urgency, str) or urgency not in URGENCY_LEVELS:
                raise ValueError("Choose routine, urgent, or emergency.")
            notes = clean_text(data.get("notes", ""), "Notes", 500, minimum=0)
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error

        now = utc_now()
        tracking_code = uuid.uuid4().hex[:12].upper()
        with connect_db() as db:
            cursor = db.execute(
                """INSERT INTO blood_requests
                   (tracking_code, user_id, blood_group, city, units, urgency, notes, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (tracking_code, user["id"], group, city, units, urgency, notes, now, now),
            )
            request_id = cursor.lastrowid
            donors = db.execute(
                """SELECT user_id, phone FROM donors
                   WHERE blood_group = ? AND available = 1 AND sms_opt_in = 1
                   AND user_id != ? AND city = ? COLLATE NOCASE""",
                (group, user["id"], city),
            ).fetchall()

        message = (
            f"BloodLink: A {urgency} request for {group} blood ({units} unit(s)) "
            f"is open in {city}. Sign in to view the match and choose whether to share your contact. "
            "Do not reply to this message."
        )
        notifications: list[dict[str, str]] = []
        for donor in donors:
            status, detail = send_twilio_sms(donor["phone"], message)
            with connect_db() as db:
                db.execute(
                    """INSERT INTO notifications
                       (request_id, donor_user_id, status, detail, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (request_id, donor["user_id"], status, detail, utc_now()),
                )
            notifications.append({"status": status, "detail": detail})
        counts = {
            "matched_donors": len(donors),
            "sent": sum(item["status"] == "sent" for item in notifications),
            "failed": sum(item["status"] == "failed" for item in notifications),
            "not_configured": sum(item["status"] == "not_configured" for item in notifications),
        }
        self.send_json(
            HTTPStatus.CREATED,
            {
                "request": {
                    "id": request_id,
                    "tracking_code": tracking_code,
                    "blood_group": group,
                    "city": city,
                    "units": units,
                    "urgency": urgency,
                    "status": "open",
                    "created_at": now,
                },
                "notifications": counts,
            },
        )

    def list_requests(self, user: sqlite3.Row) -> None:
        with connect_db() as db:
            rows = db.execute(
                """SELECT requests.id, tracking_code, blood_group, city, units, urgency, status, created_at,
                          (SELECT COUNT(*) FROM request_responses
                           WHERE request_id = requests.id) AS response_count
                   FROM blood_requests AS requests
                   WHERE user_id = ? ORDER BY created_at DESC LIMIT 100""",
                (user["id"],),
            ).fetchall()
        self.send_json(HTTPStatus.OK, {"requests": [dict(row) for row in rows]})

    def list_matches(self, user: sqlite3.Row) -> None:
        with connect_db() as db:
            donor = db.execute(
                """SELECT blood_group, city FROM donors
                   WHERE user_id = ? AND available = 1""",
                (user["id"],),
            ).fetchone()
            if donor is None:
                raise APIError(HTTPStatus.FORBIDDEN, "An available donor profile is required to view matches.")
            rows = db.execute(
                """SELECT requests.id, requests.tracking_code, requests.blood_group, requests.city,
                          requests.units, requests.urgency, requests.created_at
                   FROM blood_requests AS requests
                   WHERE requests.status = 'open' AND requests.user_id != ?
                     AND requests.blood_group = ? AND requests.city = ? COLLATE NOCASE
                     AND NOT EXISTS (
                         SELECT 1 FROM request_responses
                         WHERE request_id = requests.id AND donor_user_id = ?
                     )
                   ORDER BY CASE requests.urgency
                       WHEN 'emergency' THEN 0 WHEN 'urgent' THEN 1 ELSE 2 END,
                       requests.created_at
                   LIMIT 100""",
                (user["id"], donor["blood_group"], donor["city"], user["id"]),
            ).fetchall()
        self.send_json(HTTPStatus.OK, {"matches": [dict(row) for row in rows]})

    def respond_to_request(self, raw_id: str, user: sqlite3.Row) -> None:
        request_id = int(raw_id)
        with connect_db() as db:
            donor = db.execute(
                """SELECT blood_group, city, available FROM donors WHERE user_id = ?""",
                (user["id"],),
            ).fetchone()
            if donor is None or not donor["available"]:
                raise APIError(HTTPStatus.FORBIDDEN, "An available donor profile is required to respond.")
            request = db.execute(
                """SELECT user_id FROM blood_requests
                   WHERE id = ? AND status = 'open' AND blood_group = ?
                     AND city = ? COLLATE NOCASE""",
                (request_id, donor["blood_group"], donor["city"]),
            ).fetchone()
            if request is None or request["user_id"] == user["id"]:
                raise APIError(HTTPStatus.NOT_FOUND, "Matching open request not found.")
            try:
                db.execute(
                    """INSERT INTO request_responses (request_id, donor_user_id, created_at)
                       VALUES (?, ?, ?)""",
                    (request_id, user["id"], utc_now()),
                )
            except sqlite3.IntegrityError as error:
                raise APIError(HTTPStatus.CONFLICT, "You have already responded to this request.") from error
        self.send_json(HTTPStatus.CREATED, {"status": "interest_shared"})

    def update_donor(self, user: sqlite3.Row) -> None:
        data = self.read_json()
        allowed = {"blood_group", "city", "phone", "sms_opt_in", "available"}
        if not data or data.keys() - allowed:
            raise APIError(HTTPStatus.BAD_REQUEST, "Provide one or more valid donor profile fields.")
        updates: dict[str, Any] = {}
        try:
            if "blood_group" in data:
                updates["blood_group"] = validate_blood_group(data["blood_group"])
            if "city" in data:
                updates["city"] = clean_text(data["city"], "City", 100)
            if "phone" in data:
                phone = clean_text(data["phone"], "Phone number", 25)
                if not re.fullmatch(r"\+?[0-9 ()-]{7,25}", phone):
                    raise ValueError("Enter a valid phone number.")
                updates["phone"] = phone
            for flag in ("sms_opt_in", "available"):
                if flag in data:
                    if not isinstance(data[flag], bool):
                        raise ValueError(f"{flag.replace('_', ' ').capitalize()} must be true or false.")
                    updates[flag] = int(data[flag])
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error

        assignments = ", ".join(f"{key} = ?" for key in updates)
        with connect_db() as db:
            cursor = db.execute(
                f"UPDATE donors SET {assignments} WHERE user_id = ?",
                (*updates.values(), user["id"]),
            )
        if cursor.rowcount == 0:
            raise APIError(HTTPStatus.NOT_FOUND, "No donor profile is registered for this account.")
        self.send_json(HTTPStatus.OK, {"status": "updated"})

    def update_request(self, raw_id: str, user: sqlite3.Row) -> None:
        if not raw_id.isdecimal():
            raise APIError(HTTPStatus.NOT_FOUND, "Request not found.")
        data = self.read_json()
        status = data.get("status")
        if not isinstance(status, str) or status not in {"fulfilled", "cancelled"}:
            raise APIError(HTTPStatus.BAD_REQUEST, "Request status must be fulfilled or cancelled.")
        with connect_db() as db:
            cursor = db.execute(
                """UPDATE blood_requests SET status = ?, updated_at = ?
                   WHERE id = ? AND user_id = ? AND status = 'open'""",
                (status, utc_now(), int(raw_id), user["id"]),
            )
            if cursor.rowcount == 0:
                existing = db.execute(
                    "SELECT status FROM blood_requests WHERE id = ? AND user_id = ?",
                    (int(raw_id), user["id"]),
                ).fetchone()
                if existing is None:
                    raise APIError(HTTPStatus.NOT_FOUND, "Request not found.")
                raise APIError(HTTPStatus.CONFLICT, "Only open requests can be closed.")
        self.send_json(HTTPStatus.OK, {"status": status})

    def get_request(self, raw_id: str, user: sqlite3.Row) -> None:
        if not raw_id.isdecimal():
            raise APIError(HTTPStatus.NOT_FOUND, "Request not found.")
        with connect_db() as db:
            row = db.execute(
                """SELECT id, tracking_code, blood_group, city, units, urgency, notes, status, created_at, updated_at
                   FROM blood_requests WHERE id = ? AND user_id = ?""",
                (int(raw_id), user["id"]),
            ).fetchone()
            if row is None:
                raise APIError(HTTPStatus.NOT_FOUND, "Request not found.")
            notification_rows = db.execute(
                """SELECT status, COUNT(*) AS count FROM notifications
                   WHERE request_id = ? GROUP BY status""",
                (row["id"],),
            ).fetchall()
            response_rows = db.execute(
                """SELECT users.full_name AS name, donors.phone AS phone, responses.created_at
                   FROM request_responses AS responses
                   JOIN users ON users.id = responses.donor_user_id
                   JOIN donors ON donors.user_id = responses.donor_user_id
                   WHERE responses.request_id = ? ORDER BY responses.created_at""",
                (row["id"],),
            ).fetchall()
        self.send_json(
            HTTPStatus.OK,
            {
                "request": dict(row),
                "notifications": {item["status"]: item["count"] for item in notification_rows},
                "responses": [dict(item) for item in response_rows],
            },
        )

    def serve_static(self, path: str) -> None:
        relative = "index.html" if path in {"", "/"} else path.lstrip("/")
        target = (STATIC_DIR / relative).resolve()
        if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
            target = STATIC_DIR / "index.html"
        try:
            content = target.read_bytes()
        except OSError:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            return
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
        }.get(target.suffix, "application/octet-stream")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def run() -> None:
    initialize_db()
    server = ThreadingHTTPServer((HOST, PORT), BloodLinkHandler)
    print(f"BloodLink listening on http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping BloodLink.")
    finally:
        server.server_close()


if __name__ == "__main__":
    run()

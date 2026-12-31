#!/usr/bin/env python3
"""Small, dependency-free REST API and static server for BloodLink.

BloodLink is a blood donation and emergency matching platform:

* Hospitals and blood banks register **in advance** with institutional
  credentials and must be approved by a platform administrator before they can
  submit emergency blood requests.
* Donors register their blood group, location and alert preferences.
* A verified hospital posts an emergency request; the platform matches donors
  by blood-group compatibility and proximity and can then dispatch SMS and
  automated voice (IVR) alerts through Twilio.

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import sys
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
from xml.sax.saxutils import escape as xml_escape


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "app"
DB_PATH = Path(os.environ.get("APP_DB_PATH", ROOT / "data" / "blood_match.db"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
COOKIE_NAME = "bloodlink_session"
SESSION_SECONDS = 60 * 60 * 24 * 7
PASSWORD_ITERATIONS = 310_000
MAX_BODY_BYTES = 32_768
SCHEMA_VERSION = 3

BLOOD_GROUPS = {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}
URGENCY_LEVELS = {"routine", "urgent", "emergency"}
REQUEST_STATUSES = {"open", "matched", "fulfilled", "cancelled"}
INSTITUTION_TYPES = {"hospital", "blood_bank"}
HOSPITAL_STATUSES = {"pending", "approved", "rejected"}
ALERT_CHANNELS = {"sms", "ivr"}
DEFAULT_RADIUS_KM = 25.0
MAX_RADIUS_KM = 500.0
DONATION_COOLDOWN_DAYS = 90
MAX_STOCK_UNITS = 999
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,40}$")
PHONE_RE = re.compile(r"\+?[0-9 ()-]{7,25}")

# --- Blood group compatibility ------------------------------------------------
# Donor group -> recipient groups that donor may donate to (red cells).
DONOR_TO_RECIPIENTS: dict[str, set[str]] = {
    "O-": {"O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"},
    "O+": {"O+", "A+", "B+", "AB+"},
    "A-": {"A-", "A+", "AB-", "AB+"},
    "A+": {"A+", "AB+"},
    "B-": {"B-", "B+", "AB-", "AB+"},
    "B+": {"B+", "AB+"},
    "AB-": {"AB-", "AB+"},
    "AB+": {"AB+"},
}

# Recipient group -> donor groups that can supply it (red cells).
# Negative groups are listed first, mirroring clinical priority.
COMPATIBLE_DONORS: dict[str, list[str]] = {
    recipient: [group for group in sorted(BLOOD_GROUPS, key=lambda g: (g.endswith("+"), g))
                if recipient in DONOR_TO_RECIPIENTS[group]]
    for recipient in sorted(BLOOD_GROUPS)
}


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
        version = db.execute("PRAGMA user_version").fetchone()[0]
        legacy = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
        ).fetchone()
        if legacy and 0 < version < SCHEMA_VERSION:
            raise RuntimeError(
                "The database at "
                f"{DB_PATH} was created with an older BloodLink schema. "
                "Back it up, remove the file, then start the server again."
            )
        # A v3 database always has blood_stock; the table below is additive, so
        # no data migration is required.
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('donor', 'hospital', 'admin')),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS donors (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                blood_group TEXT NOT NULL,
                city TEXT NOT NULL,
                phone TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                sms_opt_in INTEGER NOT NULL DEFAULT 0 CHECK (sms_opt_in IN (0, 1)),
                ivr_opt_in INTEGER NOT NULL DEFAULT 0 CHECK (ivr_opt_in IN (0, 1)),
                available INTEGER NOT NULL DEFAULT 1 CHECK (available IN (0, 1)),
                last_donation_date TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS hospitals (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
                institution_name TEXT NOT NULL,
                institution_type TEXT NOT NULL
                    CHECK (institution_type IN ('hospital', 'blood_bank')),
                license_number TEXT NOT NULL UNIQUE COLLATE NOCASE,
                contact_phone TEXT NOT NULL,
                address TEXT NOT NULL,
                city TEXT NOT NULL,
                state TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected')),
                decision_note TEXT NOT NULL DEFAULT '',
                verified_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                verified_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS blood_requests (
                id INTEGER PRIMARY KEY,
                tracking_code TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                hospital_id INTEGER NOT NULL REFERENCES hospitals(id) ON DELETE CASCADE,
                patient_name TEXT NOT NULL DEFAULT '',
                patient_age INTEGER,
                blood_group TEXT NOT NULL,
                city TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                radius_km REAL NOT NULL DEFAULT 25,
                units INTEGER NOT NULL CHECK (units BETWEEN 1 AND 10),
                urgency TEXT NOT NULL CHECK (urgency IN ('routine', 'urgent', 'emergency')),
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'matched', 'fulfilled', 'cancelled')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS request_responses (
                id INTEGER PRIMARY KEY,
                request_id INTEGER NOT NULL REFERENCES blood_requests(id) ON DELETE CASCADE,
                donor_user_id INTEGER NOT NULL REFERENCES donors(user_id) ON DELETE CASCADE,
                source TEXT NOT NULL DEFAULT 'portal' CHECK (source IN ('portal', 'ivr')),
                created_at TEXT NOT NULL,
                UNIQUE(request_id, donor_user_id)
            );
            CREATE TABLE IF NOT EXISTS alert_outcomes (
                id INTEGER PRIMARY KEY,
                request_id INTEGER NOT NULL REFERENCES blood_requests(id) ON DELETE CASCADE,
                donor_user_id INTEGER NOT NULL REFERENCES donors(user_id) ON DELETE CASCADE,
                channel TEXT NOT NULL CHECK (channel IN ('sms', 'ivr')),
                outcome TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS blood_stock (
                hospital_id INTEGER NOT NULL REFERENCES hospitals(id) ON DELETE CASCADE,
                blood_group TEXT NOT NULL,
                units_available INTEGER NOT NULL DEFAULT 0 CHECK (units_available >= 0),
                updated_at TEXT NOT NULL,
                PRIMARY KEY (hospital_id, blood_group)
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_donors_search
                ON donors(blood_group, city, available);
            CREATE INDEX IF NOT EXISTS idx_hospitals_status ON hospitals(status);
            CREATE INDEX IF NOT EXISTS idx_requests_owner
                ON blood_requests(user_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_responses_request
                ON request_responses(request_id);
            CREATE INDEX IF NOT EXISTS idx_alert_outcomes_request
                ON alert_outcomes(request_id, donor_user_id, channel);
            CREATE INDEX IF NOT EXISTS idx_blood_stock_group
                ON blood_stock(blood_group);
            """
        )
        db.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")


# --- Password hashing ---------------------------------------------------------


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


# --- Validation helpers -------------------------------------------------------


def clean_text(value: Any, label: str, maximum: int, minimum: int = 1) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"{label} must be between {minimum} and {maximum} characters.")
    return value


def validate_blood_group(value: Any, label: str = "Blood group") -> str:
    group = clean_text(value, label, 3).upper()
    if group not in BLOOD_GROUPS:
        raise ValueError(f"Choose a valid {label.lower()}.")
    return group


def clean_phone(value: Any, label: str = "Phone number") -> str:
    phone = clean_text(value, label, 25)
    if not PHONE_RE.fullmatch(phone):
        raise ValueError(f"Enter a valid {label.lower()}.")
    return phone


def parse_coordinate(value: Any, label: str, limit: float) -> float | None:
    """Parse a latitude, longitude, or radius from JSON or a query string."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number.")
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError as error:
            raise ValueError(f"{label} must be a number.") from error
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        raise ValueError(f"{label} must be a number.")
    if math.isnan(number) or not -limit <= number <= limit:
        raise ValueError(f"{label} must be between -{int(limit)} and {int(limit)}.")
    return number


def parse_optional_int(value: Any, label: str, minimum: int, maximum: int) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be a whole number.")
    if not minimum <= value <= maximum:
        raise ValueError(f"{label} must be between {minimum} and {maximum}.")
    return value


def parse_date(value: Any, label: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not DATE_RE.fullmatch(value.strip()):
        raise ValueError(f"{label} must use the YYYY-MM-DD format.")
    try:
        datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError as error:
        raise ValueError(f"{label} is not a real calendar date.") from error
    return value.strip()


def cooldown_remaining_days(last_donation_date: str | None) -> int:
    """Days left in the 90-day post-donation cooldown (0 when eligible)."""
    if not last_donation_date:
        return 0
    try:
        donated = datetime.strptime(last_donation_date, "%Y-%m-%d").date()
    except ValueError:
        return 0
    today = datetime.now(timezone.utc).date()
    elapsed = (today - donated).days
    if elapsed < 0:
        return DONATION_COOLDOWN_DAYS
    return max(0, DONATION_COOLDOWN_DAYS - elapsed)


def donor_eligible(last_donation_date: str | None) -> bool:
    return cooldown_remaining_days(last_donation_date) == 0


def haversine_km(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
    """Great-circle distance in kilometres between two WGS84 points."""
    radius = 6371.0088
    phi_a, phi_b = math.radians(lat_a), math.radians(lat_b)
    delta_phi = phi_b - phi_a
    delta_lambda = math.radians(lon_b - lon_a)
    h = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi_a) * math.cos(phi_b) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * radius * math.asin(min(1.0, math.sqrt(h)))


def donor_search_sql(groups: list[str]) -> str:
    placeholders = ", ".join("?" for _ in groups)
    return f"""
        SELECT donors.user_id, donors.blood_group, donors.city, donors.phone,
               donors.latitude, donors.longitude, donors.last_donation_date,
               donors.sms_opt_in, donors.ivr_opt_in, donors.available,
               users.full_name
        FROM donors JOIN users ON users.id = donors.user_id
        WHERE donors.available = 1
          AND donors.blood_group IN ({placeholders})
    """


def match_donors(
    db: sqlite3.Connection,
    *,
    blood_group: str,
    city: str,
    latitude: float | None = None,
    longitude: float | None = None,
    radius_km: float = DEFAULT_RADIUS_KM,
) -> list[dict[str, Any]]:
    """Return available donors compatible with ``blood_group`` near the site.

    A donor matches when their blood group is compatible and either the city
    names match, or both parties have coordinates and the great-circle
    distance is within ``radius_km``.
    """
    groups = COMPATIBLE_DONORS[blood_group]
    rows = db.execute(donor_search_sql(groups), groups).fetchall()
    wanted_city = city.strip().lower()
    matches: list[dict[str, Any]] = []
    for row in rows:
        if not donor_eligible(row["last_donation_date"]):
            # Inside the 90-day cooldown window: never matched or alerted.
            continue
        distance: float | None = None
        if (
            latitude is not None
            and longitude is not None
            and row["latitude"] is not None
            and row["longitude"] is not None
        ):
            distance = haversine_km(latitude, longitude, row["latitude"], row["longitude"])
        city_match = bool(wanted_city) and row["city"].strip().lower() == wanted_city
        proximity_match = distance is not None and distance <= radius_km
        if not (city_match or proximity_match):
            continue
        matches.append(
            {
                "user_id": row["user_id"],
                "name": row["full_name"],
                "blood_group": row["blood_group"],
                "city": row["city"],
                "phone": row["phone"],
                "sms_opt_in": bool(row["sms_opt_in"]),
                "ivr_opt_in": bool(row["ivr_opt_in"]),
                "distance_km": None if distance is None else round(distance, 1),
                "city_match": city_match,
            }
        )
    matches.sort(
        key=lambda donor: (
            donor["distance_km"] is None,
            donor["distance_km"] if donor["distance_km"] is not None else 0.0,
            donor["city"].lower(),
            donor["name"].lower(),
        )
    )
    return matches


# --- Twilio integration -------------------------------------------------------


def twilio_credentials() -> tuple[str, str, str]:
    return (
        os.environ.get("TWILIO_ACCOUNT_SID", "").strip(),
        os.environ.get("TWILIO_AUTH_TOKEN", "").strip(),
        os.environ.get("TWILIO_FROM_NUMBER", "").strip(),
    )


def twilio_configured() -> bool:
    return all(twilio_credentials())


def public_base_url() -> str:
    return os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")


def twilio_post(resource: str, payload: dict[str, str]) -> tuple[str, str]:
    sid, token, _sender = twilio_credentials()
    if not (sid and token):
        return "not_configured", "Twilio credentials are not configured."
    url = (
        "https://api.twilio.com/2010-04-01/Accounts/"
        f"{urllib.parse.quote(sid)}/{resource}.json"
    )
    body = urllib.parse.urlencode(payload).encode("utf-8")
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
        return "sent", str(response_body.get("sid", "Accepted by Twilio."))
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        reason = getattr(error, "reason", error)
        return "failed", f"Twilio request failed: {str(reason)[:180]}"


def send_twilio_sms(phone: str, message: str) -> tuple[str, str]:
    sid, token, sender = twilio_credentials()
    if not (sid and token and sender):
        return "not_configured", "Twilio credentials are not configured."
    return twilio_post("Messages", {"To": phone, "From": sender, "Body": message})


def send_twilio_call(phone: str, twiml_url: str) -> tuple[str, str]:
    sid, token, sender = twilio_credentials()
    if not (sid and token and sender):
        return "not_configured", "Twilio credentials are not configured."
    if not public_base_url():
        return (
            "not_configured",
            "PUBLIC_BASE_URL must be set so Twilio can reach the IVR webhook.",
        )
    return twilio_post("Calls", {"To": phone, "From": sender, "Url": twiml_url})


def twilio_signature_valid(url: str, params: dict[str, str], signature: str, token: str) -> bool:
    """Validate an X-Twilio-Signature header for a webhook request."""
    payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature or "")


def twiml_connect_gather(action_url: str, speech: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
        f'  <Gather numDigits="1" action="{xml_escape(action_url)}" method="POST" timeout="8">\n'
        f'    <Say voice="alice" language="en-IN">{xml_escape(speech)}</Say>\n'
        "  </Gather>\n"
        '  <Say voice="alice" language="en-IN">'
        "We did not receive a keypress. Thank you for your time.</Say>\n"
        "  <Hangup/>\n"
        "</Response>\n"
    )


def twiml_say(message: str, repeat_action: str | None = None) -> str:
    body = [f'    <Say voice="alice" language="en-IN">{xml_escape(message)}</Say>']
    if repeat_action:
        body.append(
            f'    <Redirect method="POST">{xml_escape(repeat_action)}</Redirect>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
        + "\n".join(body)
        + "\n    <Hangup/>\n</Response>\n"
    )


# --- Errors -------------------------------------------------------------------


class APIError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


class BloodLinkHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BloodLink/2.0"
    sys_version = ""

    # -- plumbing ---------------------------------------------------------

    _body_consumed = False

    def log_message(self, _format: str, *args: Any) -> None:
        # Never record client IP addresses, query strings, or request bodies.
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

    def drain_body(self) -> None:
        """Consume an unread request body so the connection stays in sync."""
        if self._body_consumed:
            return
        self._body_consumed = True
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if 0 < size <= MAX_BODY_BYTES:
            try:
                self.rfile.read(size)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def send_json(self, status: int, payload: dict[str, Any]) -> None:
        self.drain_body()
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def send_twiml(self, status: int, document: str) -> None:
        self.drain_body()
        encoded = document.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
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
        self._body_consumed = True
        try:
            body = json.loads(self.rfile.read(size))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise APIError(HTTPStatus.BAD_REQUEST, "Request body must be valid JSON.") from error
        if not isinstance(body, dict):
            raise APIError(HTTPStatus.BAD_REQUEST, "Request body must be a JSON object.")
        return body

    def read_form(self) -> tuple[dict[str, str], str]:
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, "Invalid content length.") from error
        if size < 0 or size > MAX_BODY_BYTES:
            raise APIError(HTTPStatus.BAD_REQUEST, "Request body is too large.")
        self._body_consumed = True
        raw = self.rfile.read(size).decode("utf-8", errors="replace") if size else ""
        pairs = urllib.parse.parse_qs(raw, keep_blank_values=True)
        return {key: values[0] for key, values in pairs.items()}, raw

    def request_url(self) -> str:
        """URL exactly as Twilio called it.

        Twilio signs the full URL including the query string, so the raw,
        still-encoded query must be preserved: ``self.path`` is kept as-is and
        only the scheme and host are resolved.
        """
        base = public_base_url()
        if base:
            return base + self.path
        scheme = self.headers.get("X-Forwarded-Proto", "http")
        host = self.headers.get("Host") or f"{HOST}:{PORT}"
        return f"{scheme}://{host}{self.path}"

    # -- sessions ---------------------------------------------------------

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

    def require_role(self, user: sqlite3.Row, *roles: str) -> None:
        if user["role"] not in roles:
            raise APIError(
                HTTPStatus.FORBIDDEN,
                "This action is not available for your account role.",
            )

    def set_session_cookie(self, token: str, max_age: int) -> None:
        secure = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
        flags = f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"
        if secure:
            flags += "; Secure"
        self.send_header("Set-Cookie", flags)

    def issue_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        with connect_db() as db:
            db.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at, created_at)"
                " VALUES (?, ?, ?, ?)",
                (
                    hashlib.sha256(token.encode("ascii")).hexdigest(),
                    user_id,
                    int(time.time()) + SESSION_SECONDS,
                    utc_now(),
                ),
            )
        return token

    # -- routing ----------------------------------------------------------

    def do_GET(self) -> None:
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path, query = parsed.path, urllib.parse.parse_qs(parsed.query)
            if path == "/api/health":
                self.send_json(HTTPStatus.OK, {"status": "ok"})
            elif path == "/api/me":
                self.get_me(self.current_user())
            elif path in {"/api/donors", "/api/donors/match"}:
                self.search_donors(self.current_user(), query)
            elif path == "/api/matches":
                self.list_matches(self.current_user())
            elif path == "/api/requests":
                self.list_requests(self.current_user())
            elif re.fullmatch(r"/api/requests/[0-9]+", path):
                self.get_request(path.rsplit("/", 1)[-1], self.current_user())
            elif path == "/api/hospitals/me":
                self.get_my_hospital(self.current_user())
            elif path == "/api/hospitals/stock":
                self.get_stock(self.current_user())
            elif path == "/api/admin/hospitals/pending":
                self.list_pending_hospitals(self.current_user())
            elif path == "/api/admin/hospitals":
                self.list_hospitals(self.current_user())
            elif path.startswith("/api/"):
                raise APIError(HTTPStatus.NOT_FOUND, "API endpoint not found.")
            else:
                self.serve_static(path)
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_POST(self) -> None:
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/register" or path == "/api/donors/register":
                self.register_donor()
            elif path == "/api/hospitals/register":
                self.register_hospital()
            elif path == "/api/login":
                self.login()
            elif path == "/api/logout":
                self.logout()
            elif path in {"/api/requests", "/api/requests/create"}:
                self.create_request(self.current_user())
            elif re.fullmatch(r"/api/requests/[0-9]+/respond", path):
                self.respond_to_request(path.split("/")[-2], self.current_user())
            elif path == "/api/alerts/send":
                self.send_alerts(self.current_user())
            elif path == "/api/hospitals/stock":
                self.update_stock(self.current_user())
            elif path == "/ivr/voice":
                self.ivr_voice()
            elif path == "/ivr/gather":
                self.ivr_gather()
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
            elif re.fullmatch(r"/api/admin/hospitals/[0-9]+/verify", path):
                self.verify_hospital(path.split("/")[-2], user)
            elif re.fullmatch(r"/api/requests/[0-9]+", path):
                self.update_request(path.rsplit("/", 1)[-1], user)
            else:
                raise APIError(HTTPStatus.NOT_FOUND, "API endpoint not found.")
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except (BrokenPipeError, ConnectionResetError):
            return

    # -- accounts ---------------------------------------------------------

    def get_me(self, user: sqlite3.Row) -> None:
        with connect_db() as db:
            donor = db.execute(
                """SELECT blood_group, city, phone, latitude, longitude,
                          sms_opt_in, ivr_opt_in, available, last_donation_date
                   FROM donors WHERE user_id = ?""",
                (user["id"],),
            ).fetchone()
            hospital = db.execute(
                """SELECT id, institution_name, institution_type, license_number,
                          contact_phone, address, city, state, latitude, longitude,
                          status, decision_note, verified_at
                   FROM hospitals WHERE user_id = ?""",
                (user["id"],),
            ).fetchone()
        self.send_json(
            HTTPStatus.OK,
            {
                "user": {
                    "id": user["id"],
                    "name": user["full_name"],
                    "email": user["email"],
                    "role": user["role"],
                },
                "donor": (
                    {
                        **dict(donor),
                        "cooldown_remaining_days": cooldown_remaining_days(
                            donor["last_donation_date"]
                        ),
                        "eligible": donor_eligible(donor["last_donation_date"]),
                    }
                    if donor
                    else None
                ),
                "hospital": dict(hospital) if hospital else None,
            },
        )

    def register_donor(self) -> None:
        data = self.read_json()
        role = data.get("role", "donor")
        if role != "donor":
            raise APIError(
                HTTPStatus.BAD_REQUEST,
                "Use /api/hospitals/register to register a hospital or blood bank.",
            )
        try:
            name = clean_text(data.get("name"), "Name", 100)
            email = clean_text(data.get("email"), "Email", 254).lower()
            blood_group = validate_blood_group(
                data.get("blood_group", (data.get("donor") or {}).get("blood_group"))
            )
            profile = data.get("donor") or {}
            city = clean_text(data.get("city", profile.get("city")), "City", 100)
            phone = clean_phone(data.get("phone", profile.get("phone")))
            latitude = parse_coordinate(
                data.get("latitude", profile.get("latitude")), "Latitude", 90.0
            )
            longitude = parse_coordinate(
                data.get("longitude", profile.get("longitude")), "Longitude", 180.0
            )
            last_donation_date = parse_date(
                data.get("last_donation_date", profile.get("last_donation_date")),
                "Last donation date",
            )
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
        if not EMAIL_RE.fullmatch(email):
            raise APIError(HTTPStatus.BAD_REQUEST, "Enter a valid email address.")
        password = data.get("password")
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise APIError(HTTPStatus.BAD_REQUEST, "Password must be 12-256 characters.")
        sms_opt_in = data.get("sms_opt_in", profile.get("sms_opt_in")) is True
        ivr_opt_in = data.get("ivr_opt_in", profile.get("ivr_opt_in")) is True

        try:
            with connect_db() as db:
                cursor = db.execute(
                    "INSERT INTO users (full_name, email, password_hash, role, created_at)"
                    " VALUES (?, ?, ?, 'donor', ?)",
                    (name, email, hash_password(password), utc_now()),
                )
                user_id = cursor.lastrowid
                db.execute(
                    """INSERT INTO donors
                       (user_id, blood_group, city, phone, latitude, longitude,
                        sms_opt_in, ivr_opt_in, last_donation_date, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        user_id,
                        blood_group,
                        city,
                        phone,
                        latitude,
                        longitude,
                        int(sms_opt_in),
                        int(ivr_opt_in),
                        last_donation_date,
                        utc_now(),
                    ),
                )
        except sqlite3.IntegrityError as error:
            if "unique" in str(error).lower():
                raise APIError(
                    HTTPStatus.CONFLICT, "An account with that email already exists."
                ) from error
            raise

        token = self.issue_session(user_id)
        payload = json.dumps(
            {"user": {"id": user_id, "name": name, "email": email, "role": "donor"}}
        ).encode()
        self.send_response(HTTPStatus.CREATED)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.set_session_cookie(token, SESSION_SECONDS)
        self.end_headers()
        self.wfile.write(payload)

    def register_hospital(self) -> None:
        data = self.read_json()
        try:
            name = clean_text(data.get("name"), "Contact person name", 100)
            email = clean_text(data.get("email"), "Email", 254).lower()
            institution_name = clean_text(
                data.get("institution_name"), "Institution name", 150
            )
            institution_type = clean_text(
                data.get("institution_type"), "Institution type", 20
            ).lower()
            if institution_type not in INSTITUTION_TYPES:
                raise ValueError("Institution type must be hospital or blood_bank.")
            license_number = clean_text(
                data.get("license_number"), "License or registration number", 60
            )
            contact_phone = clean_phone(data.get("contact_phone"), "Contact phone number")
            address = clean_text(data.get("address"), "Address", 250)
            city = clean_text(data.get("city"), "City", 100)
            state = clean_text(data.get("state"), "State", 100)
            latitude = parse_coordinate(data.get("latitude"), "Latitude", 90.0)
            longitude = parse_coordinate(data.get("longitude"), "Longitude", 180.0)
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
        if not EMAIL_RE.fullmatch(email):
            raise APIError(HTTPStatus.BAD_REQUEST, "Enter a valid email address.")
        password = data.get("password")
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise APIError(HTTPStatus.BAD_REQUEST, "Password must be 12-256 characters.")

        try:
            with connect_db() as db:
                cursor = db.execute(
                    "INSERT INTO users (full_name, email, password_hash, role, created_at)"
                    " VALUES (?, ?, ?, 'hospital', ?)",
                    (name, email, hash_password(password), utc_now()),
                )
                user_id = cursor.lastrowid
                db.execute(
                    """INSERT INTO hospitals
                       (user_id, institution_name, institution_type, license_number,
                        contact_phone, address, city, state, latitude, longitude,
                        status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
                    (
                        user_id,
                        institution_name,
                        institution_type,
                        license_number,
                        contact_phone,
                        address,
                        city,
                        state,
                        latitude,
                        longitude,
                        utc_now(),
                    ),
                )
        except sqlite3.IntegrityError as error:
            text = str(error).lower()
            if "hospitals.license_number" in text:
                raise APIError(
                    HTTPStatus.CONFLICT,
                    "A hospital with that license number is already registered.",
                ) from error
            if "unique" in text:
                raise APIError(
                    HTTPStatus.CONFLICT, "An account with that email already exists."
                ) from error
            raise

        token = self.issue_session(user_id)
        payload = json.dumps(
            {
                "user": {
                    "id": user_id,
                    "name": name,
                    "email": email,
                    "role": "hospital",
                },
                "hospital": {
                    "institution_name": institution_name,
                    "status": "pending",
                    "message": (
                        "Registration received. An administrator must verify your "
                        "credentials before you can submit emergency requests."
                    ),
                },
            }
        ).encode()
        self.send_response(HTTPStatus.CREATED)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.set_session_cookie(token, SESSION_SECONDS)
        self.end_headers()
        self.wfile.write(payload)

    def login(self) -> None:
        data = self.read_json()
        try:
            email = clean_text(data.get("email"), "Email", 254).lower()
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
        password = data.get("password")
        if not isinstance(password, str) or len(password) > 256:
            raise APIError(HTTPStatus.BAD_REQUEST, "Enter your email and password.")
        with connect_db() as db:
            user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user is None or not verify_password(password, user["password_hash"]):
            raise APIError(HTTPStatus.UNAUTHORIZED, "Email or password is incorrect.")
        token = self.issue_session(user["id"])
        payload = json.dumps(
            {
                "user": {
                    "id": user["id"],
                    "name": user["full_name"],
                    "email": user["email"],
                    "role": user["role"],
                }
            }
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
        self.send_header("Set-Cookie", f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")
        self.send_header("Content-Length", "15")
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    # -- donors -----------------------------------------------------------

    def search_donors(self, user: sqlite3.Row, query: dict[str, list[str]]) -> None:
        """Compatible donor search. Contact details are never returned."""
        blood_group = query.get("blood_group", [""])[0].strip().upper()
        city = query.get("city", [""])[0].strip()
        if not blood_group:
            raise APIError(HTTPStatus.BAD_REQUEST, "A required blood group is needed.")
        if blood_group not in BLOOD_GROUPS:
            raise APIError(HTTPStatus.BAD_REQUEST, "Choose a valid blood group.")
        if len(city) > 100:
            raise APIError(HTTPStatus.BAD_REQUEST, "City must be 100 characters or fewer.")
        try:
            latitude = parse_coordinate(query.get("latitude", [None])[0], "Latitude", 90.0)
            longitude = parse_coordinate(query.get("longitude", [None])[0], "Longitude", 180.0)
            radius_raw = query.get("radius_km", [None])[0]
            radius_km = (
                DEFAULT_RADIUS_KM
                if radius_raw in (None, "")
                else parse_coordinate(radius_raw, "Radius", MAX_RADIUS_KM)
            )
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
        if radius_km is None:
            radius_km = DEFAULT_RADIUS_KM
        if not (city or (latitude is not None and longitude is not None)):
            raise APIError(
                HTTPStatus.BAD_REQUEST,
                "Give a city, or a latitude and longitude, to search near a location.",
            )
        with connect_db() as db:
            matches = match_donors(
                db,
                blood_group=blood_group,
                city=city,
                latitude=latitude,
                longitude=longitude,
                radius_km=radius_km,
            )
        self.send_json(
            HTTPStatus.OK,
            {
                "required_group": blood_group,
                "compatible_donor_groups": COMPATIBLE_DONORS[blood_group],
                "note": (
                    f"Only available donors outside the {DONATION_COOLDOWN_DAYS}-day "
                    "post-donation cooldown are matched."
                ),
                "donors": [
                    {
                        "name": donor["name"],
                        "blood_group": donor["blood_group"],
                        "city": donor["city"],
                        "distance_km": donor["distance_km"],
                        "accepts_sms": donor["sms_opt_in"],
                        "accepts_ivr": donor["ivr_opt_in"],
                    }
                    for donor in matches
                ],
            },
        )

    def update_donor(self, user: sqlite3.Row) -> None:
        self.require_role(user, "donor")
        data = self.read_json()
        allowed = {
            "blood_group", "city", "phone", "latitude", "longitude",
            "sms_opt_in", "ivr_opt_in", "available", "last_donation_date",
        }
        if not data or data.keys() - allowed:
            raise APIError(
                HTTPStatus.BAD_REQUEST,
                "Provide one or more valid donor profile fields.",
            )
        updates: dict[str, Any] = {}
        try:
            if "blood_group" in data:
                updates["blood_group"] = validate_blood_group(data["blood_group"])
            if "city" in data:
                updates["city"] = clean_text(data["city"], "City", 100)
            if "phone" in data:
                updates["phone"] = clean_phone(data["phone"])
            if "latitude" in data:
                updates["latitude"] = parse_coordinate(data["latitude"], "Latitude", 90.0)
            if "longitude" in data:
                updates["longitude"] = parse_coordinate(data["longitude"], "Longitude", 180.0)
            if "last_donation_date" in data:
                updates["last_donation_date"] = parse_date(
                    data["last_donation_date"], "Last donation date"
                )
            for flag in ("sms_opt_in", "ivr_opt_in", "available"):
                if flag in data:
                    if not isinstance(data[flag], bool):
                        raise ValueError(
                            f"{flag.replace('_', ' ').capitalize()} must be true or false."
                        )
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

    def list_matches(self, user: sqlite3.Row) -> None:
        self.require_role(user, "donor")
        with connect_db() as db:
            donor = db.execute(
                """SELECT blood_group, city, latitude, longitude, last_donation_date
                   FROM donors WHERE user_id = ? AND available = 1""",
                (user["id"],),
            ).fetchone()
            if donor is None:
                raise APIError(
                    HTTPStatus.FORBIDDEN,
                    "An available donor profile is required to view matching requests.",
                )
            remaining = cooldown_remaining_days(donor["last_donation_date"])
            if remaining:
                raise APIError(
                    HTTPStatus.FORBIDDEN,
                    f"You are inside the {DONATION_COOLDOWN_DAYS}-day post-donation "
                    f"cooldown. {remaining} day(s) remaining before you can donate again.",
                )
            compatible_for_donor = sorted(
                group for group, donors in COMPATIBLE_DONORS.items() if donor["blood_group"] in donors
            )
            placeholders = ", ".join("?" for _ in compatible_for_donor)
            rows = db.execute(
                f"""
                SELECT requests.id, requests.tracking_code, requests.blood_group,
                       requests.city, requests.units, requests.urgency,
                       requests.latitude, requests.longitude, requests.radius_km,
                       requests.created_at, hospitals.institution_name
                FROM blood_requests AS requests
                JOIN hospitals ON hospitals.id = requests.hospital_id
                WHERE requests.status = 'open'
                  AND requests.blood_group IN ({placeholders})
                  AND NOT EXISTS (
                      SELECT 1 FROM request_responses
                      WHERE request_id = requests.id AND donor_user_id = ?
                  )
                ORDER BY CASE requests.urgency
                    WHEN 'emergency' THEN 0 WHEN 'urgent' THEN 1 ELSE 2 END,
                    requests.created_at
                LIMIT 200
                """,
                (*compatible_for_donor, user["id"]),
            ).fetchall()
        matches: list[dict[str, Any]] = []
        for row in rows:
            distance = None
            if (
                donor["latitude"] is not None
                and donor["longitude"] is not None
                and row["latitude"] is not None
                and row["longitude"] is not None
            ):
                distance = haversine_km(
                    donor["latitude"], donor["longitude"], row["latitude"], row["longitude"]
                )
            city_match = row["city"].strip().lower() == donor["city"].strip().lower()
            if not (city_match or (distance is not None and distance <= row["radius_km"])):
                continue
            item = dict(row)
            item["distance_km"] = None if distance is None else round(distance, 1)
            matches.append(item)
        self.send_json(HTTPStatus.OK, {"matches": matches})

    # -- hospitals and admin ----------------------------------------------

    def get_my_hospital(self, user: sqlite3.Row) -> None:
        self.require_role(user, "hospital", "admin")
        with connect_db() as db:
            row = db.execute(
                """SELECT id, institution_name, institution_type, license_number,
                          contact_phone, address, city, state, latitude, longitude,
                          status, decision_note, verified_at, created_at
                   FROM hospitals WHERE user_id = ?""",
                (user["id"],),
            ).fetchone()
        if row is None:
            raise APIError(HTTPStatus.NOT_FOUND, "No hospital registration for this account.")
        self.send_json(HTTPStatus.OK, {"hospital": dict(row)})

    def list_pending_hospitals(self, user: sqlite3.Row) -> None:
        self.require_role(user, "admin")
        self.list_hospitals(user, status="pending")

    def list_hospitals(self, user: sqlite3.Row, status: str | None = None) -> None:
        self.require_role(user, "admin")
        sql = """
            SELECT hospitals.id, hospitals.institution_name, hospitals.institution_type,
                   hospitals.license_number, hospitals.contact_phone, hospitals.address,
                   hospitals.city, hospitals.state, hospitals.status,
                   hospitals.decision_note, hospitals.created_at, hospitals.verified_at,
                   users.full_name AS contact_person, users.email AS contact_email
            FROM hospitals JOIN users ON users.id = hospitals.user_id
        """
        params: list[Any] = []
        if status:
            sql += " WHERE hospitals.status = ?"
            params.append(status)
        sql += " ORDER BY hospitals.created_at"
        with connect_db() as db:
            rows = db.execute(sql, params).fetchall()
        self.send_json(HTTPStatus.OK, {"hospitals": [dict(row) for row in rows]})

    def verify_hospital(self, raw_id: str, user: sqlite3.Row) -> None:
        self.require_role(user, "admin")
        data = self.read_json()
        decision = data.get("decision")
        if decision not in {"approve", "reject"}:
            raise APIError(HTTPStatus.BAD_REQUEST, "Decision must be approve or reject.")
        try:
            note = clean_text(data.get("note", ""), "Note", 300, minimum=0)
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
        status = "approved" if decision == "approve" else "rejected"
        with connect_db() as db:
            cursor = db.execute(
                """UPDATE hospitals
                   SET status = ?, decision_note = ?, verified_by = ?, verified_at = ?
                   WHERE id = ? AND status = 'pending'""",
                (status, note, user["id"], utc_now(), int(raw_id)),
            )
            if cursor.rowcount == 0:
                existing = db.execute(
                    "SELECT status FROM hospitals WHERE id = ?", (int(raw_id),)
                ).fetchone()
                if existing is None:
                    raise APIError(HTTPStatus.NOT_FOUND, "Hospital not found.")
                raise APIError(
                    HTTPStatus.CONFLICT,
                    f"This hospital registration is already {existing['status']}.",
                )
        self.send_json(HTTPStatus.OK, {"status": status, "note": note})

    # -- blood stock ------------------------------------------------------

    def verified_hospital(self, user: sqlite3.Row) -> sqlite3.Row:
        """Stock management is for admin-approved institutions only."""
        self.require_role(user, "hospital")
        return self.approved_hospital(user)

    def stock_rows(self, db: sqlite3.Connection, hospital_id: int) -> dict[str, int]:
        rows = db.execute(
            "SELECT blood_group, units_available FROM blood_stock WHERE hospital_id = ?",
            (hospital_id,),
        ).fetchall()
        stock = {group: 0 for group in sorted(BLOOD_GROUPS)}
        for row in rows:
            stock[row["blood_group"]] = row["units_available"]
        return stock

    def stock_units(self, db: sqlite3.Connection, hospital_id: int, group: str) -> int:
        row = db.execute(
            "SELECT units_available FROM blood_stock WHERE hospital_id = ? AND blood_group = ?",
            (hospital_id, group),
        ).fetchone()
        return row["units_available"] if row else 0

    def get_stock(self, user: sqlite3.Row) -> None:
        hospital = self.verified_hospital(user)
        with connect_db() as db:
            stock = self.stock_rows(db, hospital["id"])
            updated = db.execute(
                "SELECT MAX(updated_at) AS at FROM blood_stock WHERE hospital_id = ?",
                (hospital["id"],),
            ).fetchone()
        self.send_json(
            HTTPStatus.OK,
            {
                "hospital_id": hospital["id"],
                "institution_name": hospital["institution_name"],
                "stock": stock,
                "total_units": sum(stock.values()),
                "updated_at": updated["at"] if updated else None,
            },
        )

    def update_stock(self, user: sqlite3.Row) -> None:
        """Set or adjust available units per blood group.

        Send ``{"stock": {"O+": 4, "A-": 0}}`` to set absolute counts, or
        ``{"adjust": {"O+": -1}}`` to reserve/release relative to the current
        count. Negative results are refused.
        """
        hospital = self.verified_hospital(user)
        data = self.read_json()
        absolute = data.get("stock")
        relative = data.get("adjust")
        if absolute is None and relative is None:
            raise APIError(
                HTTPStatus.BAD_REQUEST,
                "Provide stock (absolute counts) or adjust (relative change).",
            )
        if absolute is not None and relative is not None:
            raise APIError(
                HTTPStatus.BAD_REQUEST, "Send either stock or adjust, not both."
            )

        changes: dict[str, int] = {}
        for group, value in (absolute or {}).items():
            try:
                key = validate_blood_group(group)
            except ValueError as error:
                raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
            if isinstance(value, bool) or not isinstance(value, int):
                raise APIError(
                    HTTPStatus.BAD_REQUEST, "Units must be whole numbers."
                )
            if not 0 <= value <= MAX_STOCK_UNITS:
                raise APIError(
                    HTTPStatus.BAD_REQUEST,
                    f"Units must be between 0 and {MAX_STOCK_UNITS}.",
                )
            changes[key] = value
        for group, value in (relative or {}).items():
            try:
                key = validate_blood_group(group)
            except ValueError as error:
                raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
            if isinstance(value, bool) or not isinstance(value, int):
                raise APIError(
                    HTTPStatus.BAD_REQUEST, "Adjustments must be whole numbers."
                )
            changes[key] = value
        if not changes:
            raise APIError(HTTPStatus.BAD_REQUEST, "No blood groups were provided.")

        with connect_db() as db:
            for key, value in changes.items():
                if absolute is None:
                    current = self.stock_units(db, hospital["id"], key)
                    target = current + value
                    if target < 0:
                        raise APIError(
                            HTTPStatus.CONFLICT,
                            f"{key} stock cannot go negative ({current} available, "
                            f"adjustment {value}).",
                        )
                    value = min(target, MAX_STOCK_UNITS)
                db.execute(
                    """INSERT INTO blood_stock (hospital_id, blood_group, units_available, updated_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(hospital_id, blood_group)
                       DO UPDATE SET units_available = excluded.units_available,
                                     updated_at = excluded.updated_at""",
                    (hospital["id"], key, value, utc_now()),
                )
            stock = self.stock_rows(db, hospital["id"])
            updated = db.execute(
                "SELECT MAX(updated_at) AS at FROM blood_stock WHERE hospital_id = ?",
                (hospital["id"],),
            ).fetchone()
        self.send_json(
            HTTPStatus.OK,
            {
                "hospital_id": hospital["id"],
                "stock": stock,
                "total_units": sum(stock.values()),
                "updated_at": updated["at"] if updated else None,
            },
        )

    # -- requests ---------------------------------------------------------

    def approved_hospital(self, user: sqlite3.Row) -> sqlite3.Row:
        with connect_db() as db:
            hospital = db.execute(
                "SELECT * FROM hospitals WHERE user_id = ?", (user["id"],)
            ).fetchone()
        if hospital is None:
            raise APIError(
                HTTPStatus.FORBIDDEN,
                "Register your hospital or blood bank before submitting requests.",
            )
        if hospital["status"] == "pending":
            raise APIError(
                HTTPStatus.FORBIDDEN,
                "Your hospital registration is awaiting administrator verification.",
            )
        if hospital["status"] == "rejected":
            raise APIError(
                HTTPStatus.FORBIDDEN,
                "Your hospital registration was rejected. Contact the platform administrator.",
            )
        return hospital

    def create_request(self, user: sqlite3.Row) -> None:
        self.require_role(user, "hospital")
        hospital = self.approved_hospital(user)
        data = self.read_json()
        try:
            group = validate_blood_group(data.get("blood_group"), "Required blood group")
            city = clean_text(data.get("city", hospital["city"]), "City", 100)
            units = data.get("units", 1)
            if isinstance(units, bool) or not isinstance(units, int) or not 1 <= units <= 10:
                raise ValueError("Units must be a whole number between 1 and 10.")
            urgency = data.get("urgency", "urgent")
            if not isinstance(urgency, str) or urgency not in URGENCY_LEVELS:
                raise ValueError("Choose routine, urgent, or emergency.")
            notes = clean_text(data.get("notes", ""), "Notes", 500, minimum=0)
            patient_name = clean_text(data.get("patient_name", ""), "Patient name", 100, minimum=0)
            patient_age = parse_optional_int(data.get("patient_age"), "Patient age", 0, 120)
            latitude = parse_coordinate(
                data.get("latitude", hospital["latitude"]), "Latitude", 90.0
            )
            longitude = parse_coordinate(
                data.get("longitude", hospital["longitude"]), "Longitude", 180.0
            )
            radius_raw = data.get("radius_km")
            radius_km = (
                DEFAULT_RADIUS_KM
                if radius_raw is None or radius_raw == ""
                else parse_coordinate(radius_raw, "Radius", MAX_RADIUS_KM)
            )
        except ValueError as error:
            raise APIError(HTTPStatus.BAD_REQUEST, str(error)) from error
        if radius_km is None:
            radius_km = DEFAULT_RADIUS_KM
        if latitude is not None and longitude is None or longitude is not None and latitude is None:
            raise APIError(
                HTTPStatus.BAD_REQUEST, "Give both latitude and longitude or neither."
            )

        now = utc_now()
        tracking_code = uuid.uuid4().hex[:12].upper()
        with connect_db() as db:
            cursor = db.execute(
                """INSERT INTO blood_requests
                   (tracking_code, user_id, hospital_id, patient_name, patient_age,
                    blood_group, city, latitude, longitude, radius_km, units, urgency,
                    notes, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    tracking_code, user["id"], hospital["id"], patient_name, patient_age,
                    group, city, latitude, longitude, radius_km, units, urgency, notes,
                    now, now,
                ),
            )
            request_id = cursor.lastrowid
            matched = match_donors(
                db,
                blood_group=group,
                city=city,
                latitude=latitude,
                longitude=longitude,
                radius_km=radius_km,
            )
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
                "matching": {
                    "compatible_donor_groups": COMPATIBLE_DONORS[group],
                    "matched_donors": len(matched),
                    "sms_ready": sum(1 for donor in matched if donor["sms_opt_in"]),
                    "ivr_ready": sum(1 for donor in matched if donor["ivr_opt_in"]),
                },
            },
        )

    def list_requests(self, user: sqlite3.Row) -> None:
        with connect_db() as db:
            rows = db.execute(
                """SELECT requests.id, requests.tracking_code, requests.blood_group,
                          requests.city, requests.units, requests.urgency, requests.status,
                          requests.created_at,
                          (SELECT COUNT(*) FROM request_responses
                           WHERE request_id = requests.id) AS response_count,
                          (SELECT COUNT(*) FROM alert_outcomes
                           WHERE request_id = requests.id) AS alert_count
                   FROM blood_requests AS requests
                   WHERE requests.user_id = ?
                   ORDER BY requests.created_at DESC LIMIT 100""",
                (user["id"],),
            ).fetchall()
        self.send_json(HTTPStatus.OK, {"requests": [dict(row) for row in rows]})

    def get_request(self, raw_id: str, user: sqlite3.Row) -> None:
        with connect_db() as db:
            row = db.execute(
                """SELECT requests.*, hospitals.institution_name
                   FROM blood_requests AS requests
                   JOIN hospitals ON hospitals.id = requests.hospital_id
                   WHERE requests.id = ? AND requests.user_id = ?""",
                (int(raw_id), user["id"]),
            ).fetchone()
            if row is None:
                raise APIError(HTTPStatus.NOT_FOUND, "Request not found.")
            alert_rows = db.execute(
                """SELECT channel, outcome, COUNT(*) AS count FROM alert_outcomes
                   WHERE request_id = ? GROUP BY channel, outcome""",
                (row["id"],),
            ).fetchall()
            response_rows = db.execute(
                """SELECT users.full_name AS name, donors.phone AS phone,
                          donors.blood_group AS blood_group, donors.city AS city,
                          responses.source AS source, responses.created_at
                   FROM request_responses AS responses
                   JOIN users ON users.id = responses.donor_user_id
                   JOIN donors ON donors.user_id = responses.donor_user_id
                   WHERE responses.request_id = ?
                   ORDER BY responses.created_at""",
                (row["id"],),
            ).fetchall()
        alerts: dict[str, dict[str, int]] = {}
        for item in alert_rows:
            alerts.setdefault(item["channel"], {})[item["outcome"]] = item["count"]
        request = dict(row)
        self.send_json(
            HTTPStatus.OK,
            {
                "request": request,
                "compatible_donor_groups": COMPATIBLE_DONORS[request["blood_group"]],
                "alerts": alerts,
                "responses": [dict(item) for item in response_rows],
            },
        )

    def update_request(self, raw_id: str, user: sqlite3.Row) -> None:
        if not raw_id.isdecimal():
            raise APIError(HTTPStatus.NOT_FOUND, "Request not found.")
        data = self.read_json()
        status = data.get("status")
        if status not in {"fulfilled", "cancelled"}:
            raise APIError(HTTPStatus.BAD_REQUEST, "Request status must be fulfilled or cancelled.")
        with connect_db() as db:
            cursor = db.execute(
                """UPDATE blood_requests SET status = ?, updated_at = ?
                   WHERE id = ? AND user_id = ? AND status IN ('open', 'matched')""",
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

    def respond_to_request(self, raw_id: str, user: sqlite3.Row) -> None:
        """A donor consents to share their contact details with the hospital."""
        self.require_role(user, "donor")
        self.read_json()
        request_id = int(raw_id)
        with connect_db() as db:
            donor = db.execute(
                """SELECT blood_group, city, available, last_donation_date
                   FROM donors WHERE user_id = ?""",
                (user["id"],),
            ).fetchone()
            if donor is None or not donor["available"]:
                raise APIError(
                    HTTPStatus.FORBIDDEN, "An available donor profile is required to respond."
                )
            remaining = cooldown_remaining_days(donor["last_donation_date"])
            if remaining:
                raise APIError(
                    HTTPStatus.FORBIDDEN,
                    f"You are inside the {DONATION_COOLDOWN_DAYS}-day post-donation "
                    f"cooldown. {remaining} day(s) remaining before you can donate again.",
                )
            request = db.execute(
                """SELECT blood_group, city, status FROM blood_requests WHERE id = ?""",
                (request_id,),
            ).fetchone()
            if request is None:
                raise APIError(HTTPStatus.NOT_FOUND, "Request not found.")
            if request["status"] != "open":
                raise APIError(HTTPStatus.CONFLICT, "This request is no longer open.")
            if donor["blood_group"] not in COMPATIBLE_DONORS[request["blood_group"]]:
                raise APIError(
                    HTTPStatus.FORBIDDEN,
                    "Your blood group is not compatible with this request.",
                )
            try:
                db.execute(
                    """INSERT INTO request_responses (request_id, donor_user_id, source, created_at)
                       VALUES (?, ?, 'portal', ?)""",
                    (request_id, user["id"], utc_now()),
                )
            except sqlite3.IntegrityError as error:
                raise APIError(
                    HTTPStatus.CONFLICT, "You have already responded to this request."
                ) from error
            db.execute(
                "UPDATE blood_requests SET status = 'matched', updated_at = ?"
                " WHERE id = ? AND status = 'open'",
                (utc_now(), request_id),
            )
            hospital = db.execute(
                "SELECT hospital_id FROM blood_requests WHERE id = ?", (request_id,)
            ).fetchone()
            reserved = self.reserve_unit(db, hospital["hospital_id"], request["blood_group"])
        payload: dict[str, Any] = {"status": "interest_shared"}
        if reserved is not None:
            payload["stock_reserved"] = {
                "blood_group": request["blood_group"],
                "units_available": reserved,
            }
        self.send_json(HTTPStatus.CREATED, payload)

    def reserve_unit(self, db: sqlite3.Connection, hospital_id: int, group: str) -> int | None:
        """Decrement the hospital's stock for a confirmed donor, never below zero.

        Returns the new count, or ``None`` when no stock row exists for that
        group (so institutions that do not track stock are unaffected).
        """
        row = db.execute(
            "SELECT units_available FROM blood_stock WHERE hospital_id = ? AND blood_group = ?",
            (hospital_id, group),
        ).fetchone()
        if row is None:
            return None
        new_count = max(0, row["units_available"] - 1)
        if new_count != row["units_available"]:
            db.execute(
                """UPDATE blood_stock SET units_available = ?, updated_at = ?
                   WHERE hospital_id = ? AND blood_group = ?""",
                (new_count, utc_now(), hospital_id, group),
            )
        return new_count

    # -- alerts -----------------------------------------------------------

    def send_alerts(self, user: sqlite3.Row) -> None:
        """Dispatch SMS and/or IVR alerts to matched donors for a request."""
        self.require_role(user, "hospital", "admin")
        data = self.read_json()
        if not data:
            raise APIError(HTTPStatus.BAD_REQUEST, "Provide a request_id to alert for.")
        raw_id = data.get("request_id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            raise APIError(HTTPStatus.BAD_REQUEST, "A numeric request_id is required.")
        channels = data.get("channels", ["sms", "ivr"])
        if not isinstance(channels, list) or not channels or any(
            channel not in ALERT_CHANNELS for channel in channels
        ):
            raise APIError(HTTPStatus.BAD_REQUEST, "Channels must be sms and/or ivr.")

        with connect_db() as db:
            request = db.execute(
                """SELECT requests.*, hospitals.institution_name
                   FROM blood_requests AS requests
                   JOIN hospitals ON hospitals.id = requests.hospital_id
                   WHERE requests.id = ?""",
                (raw_id,),
            ).fetchone()
            if request is None:
                raise APIError(HTTPStatus.NOT_FOUND, "Request not found.")
            if user["role"] != "admin" and request["user_id"] != user["id"]:
                raise APIError(HTTPStatus.FORBIDDEN, "You can only alert for your own requests.")
            if request["status"] != "open":
                raise APIError(HTTPStatus.CONFLICT, "Only open requests can be alerted.")
            matched = match_donors(
                db,
                blood_group=request["blood_group"],
                city=request["city"],
                latitude=request["latitude"],
                longitude=request["longitude"],
                radius_km=request["radius_km"],
            )
            already = {
                (row["donor_user_id"], row["channel"])
                for row in db.execute(
                    "SELECT donor_user_id, channel FROM alert_outcomes WHERE request_id = ?",
                    (raw_id,),
                ).fetchall()
            }

        message = (
            f"BloodLink: {request['urgency']} need for {request['blood_group']} blood "
            f"({request['units']} unit(s)) at {request['institution_name']}, {request['city']}. "
            "Open the BloodLink portal to respond. Do not reply to this message."
        )
        speech = (
            f"BloodLink emergency alert. {request['institution_name']} in "
            f"{request['city']} needs {request['blood_group']} blood. "
            "Press 1 if you can donate and share your contact number. "
            "Press 2 to decline."
        )
        counts: dict[str, dict[str, int]] = {
            channel: {"sent": 0, "failed": 0, "not_configured": 0, "skipped": 0}
            for channel in channels
        }
        results: list[dict[str, Any]] = []
        for donor in matched:
            for channel in channels:
                opted_in = donor["sms_opt_in"] if channel == "sms" else donor["ivr_opt_in"]
                if not opted_in or (donor["user_id"], channel) in already:
                    counts[channel]["skipped"] += 1
                    continue
                if channel == "sms":
                    status, detail = send_twilio_sms(donor["phone"], message)
                else:
                    status, detail = send_twilio_call(
                        donor["phone"],
                        f"{public_base_url()}/ivr/voice"
                        f"?request_id={request['id']}&donor={donor['user_id']}",
                    )
                counts[channel][status if status in counts[channel] else "failed"] += 1
                with connect_db() as db:
                    db.execute(
                        """INSERT INTO alert_outcomes
                           (request_id, donor_user_id, channel, outcome, detail, created_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (raw_id, donor["user_id"], channel, status, detail, utc_now()),
                    )
                results.append({"channel": channel, "outcome": status, "detail": detail})
        self.send_json(
            HTTPStatus.OK,
            {
                "request_id": raw_id,
                "matched_donors": len(matched),
                "channels": counts,
                "results": results,
            },
        )

    # -- Twilio IVR webhooks ----------------------------------------------

    def ivr_authorized(self, params: dict[str, str]) -> None:
        _sid, token, _sender = twilio_credentials()
        if not token:
            raise APIError(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "IVR is not configured. Set the Twilio environment variables.",
            )
        signature = self.headers.get("X-Twilio-Signature", "")
        if not twilio_signature_valid(self.request_url(), params, signature, token):
            raise APIError(HTTPStatus.FORBIDDEN, "Invalid Twilio signature.")

    def ivr_context(self, query: dict[str, list[str]]) -> tuple[sqlite3.Row, sqlite3.Row]:
        raw_request = query.get("request_id", [""])[0]
        raw_donor = query.get("donor", [""])[0]
        if not (raw_request.isdecimal() and raw_donor.isdecimal()):
            raise APIError(HTTPStatus.BAD_REQUEST, "Invalid IVR link.")
        with connect_db() as db:
            request = db.execute(
                """SELECT requests.id, requests.blood_group, requests.city, requests.urgency,
                          requests.units, requests.status, hospitals.institution_name
                   FROM blood_requests AS requests
                   JOIN hospitals ON hospitals.id = requests.hospital_id
                   WHERE requests.id = ?""",
                (int(raw_request),),
            ).fetchone()
            donor = db.execute(
                "SELECT user_id, phone FROM donors WHERE user_id = ?", (int(raw_donor),)
            ).fetchone()
        if request is None or donor is None:
            raise APIError(HTTPStatus.NOT_FOUND, "IVR target not found.")
        return request, donor

    def ivr_voice(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        params, _raw = self.read_form()
        # Twilio signs the full request URL (query string included) plus the
        # sorted POST parameters, so only the form fields are passed here.
        self.ivr_authorized(params)
        request, donor = self.ivr_context(query)
        action = (
            f"{public_base_url()}/ivr/gather?request_id={request['id']}&donor={donor['user_id']}"
        )
        if request["status"] != "open":
            self.send_twiml(
                HTTPStatus.OK,
                twiml_say("This blood request has already been closed. Thank you."),
            )
            return
        speech = (
            f"BloodLink emergency alert. {request['institution_name']} in "
            f"{request['city']} needs {request['blood_group']} blood. "
            "Press 1 if you can donate and share your contact number. "
            "Press 2 to decline."
        )
        self.send_twiml(HTTPStatus.OK, twiml_connect_gather(action, speech))

    def ivr_gather(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        params, _raw = self.read_form()
        # Only the form fields are signed; the query string is part of the URL.
        self.ivr_authorized(params)
        request, donor = self.ivr_context(query)
        digits = params.get("Digits", "")

        if digits == "1":
            with connect_db() as db:
                try:
                    db.execute(
                        """INSERT INTO request_responses
                           (request_id, donor_user_id, source, created_at)
                           VALUES (?, ?, 'ivr', ?)""",
                        (request["id"], donor["user_id"], utc_now()),
                    )
                    db.execute(
                        "UPDATE blood_requests SET status = 'matched', updated_at = ?"
                        " WHERE id = ? AND status = 'open'",
                        (utc_now(), request["id"]),
                    )
                except sqlite3.IntegrityError:
                    pass
                db.execute(
                    """INSERT INTO alert_outcomes
                       (request_id, donor_user_id, channel, outcome, detail, created_at)
                       VALUES (?, ?, 'ivr', 'accepted', 'Donor pressed 1 on the IVR call.', ?)""",
                    (request["id"], donor["user_id"], utc_now()),
                )
                row = db.execute(
                    "SELECT hospital_id FROM blood_requests WHERE id = ?", (request["id"],)
                ).fetchone()
                if row is not None:
                    self.reserve_unit(db, row["hospital_id"], request["blood_group"])
            self.send_twiml(
                HTTPStatus.OK,
                twiml_say(
                    "Thank you. Your contact number will be shared with the hospital. "
                    "Please wait for their call."
                ),
            )
        elif digits == "2":
            with connect_db() as db:
                db.execute(
                    """INSERT INTO alert_outcomes
                       (request_id, donor_user_id, channel, outcome, detail, created_at)
                       VALUES (?, ?, 'ivr', 'declined', 'Donor pressed 2 on the IVR call.', ?)""",
                    (request["id"], donor["user_id"], utc_now()),
                )
            self.send_twiml(
                HTTPStatus.OK,
                twiml_say("Thank you for letting us know. Your contact details stay private."),
            )
        else:
            self.send_twiml(
                HTTPStatus.OK,
                twiml_say(
                    "We did not receive a valid keypress. Thank you for your time."
                ),
            )

    # -- static -----------------------------------------------------------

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


# --- Admin bootstrap ----------------------------------------------------------


def ensure_admin(email: str, password: str, name: str = "Platform Administrator") -> str:
    email = email.strip().lower()
    if not EMAIL_RE.fullmatch(email):
        raise ValueError("Enter a valid administrator email address.")
    if not 12 <= len(password) <= 256:
        raise ValueError("The administrator password must be 12-256 characters.")
    initialize_db()
    with connect_db() as db:
        existing = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing is None:
            db.execute(
                "INSERT INTO users (full_name, email, password_hash, role, created_at)"
                " VALUES (?, ?, ?, 'admin', ?)",
                (name.strip() or "Platform Administrator", email, hash_password(password), utc_now()),
            )
            return "created"
        db.execute(
            "UPDATE users SET role = 'admin', password_hash = ?, full_name = ? WHERE id = ?",
            (hash_password(password), name.strip() or "Platform Administrator", existing["id"]),
        )
        return "updated"


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BloodLink server")
    subparsers = parser.add_subparsers(dest="command")
    admin_parser = subparsers.add_parser("create-admin", help="Create or update an administrator")
    admin_parser.add_argument("--email", required=True)
    admin_parser.add_argument("--password", required=True)
    admin_parser.add_argument("--name", default="Platform Administrator")
    arguments = parser.parse_args(argv)

    if arguments.command == "create-admin":
        try:
            outcome = ensure_admin(arguments.email, arguments.password, arguments.name)
        except ValueError as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1
        print(f"Administrator {arguments.email} {outcome}.")
        return 0

    initialize_db()
    bootstrap_email = os.environ.get("ADMIN_EMAIL", "").strip()
    bootstrap_password = os.environ.get("ADMIN_PASSWORD", "").strip()
    if bootstrap_email and bootstrap_password:
        try:
            print(f"Administrator {bootstrap_email} {ensure_admin(bootstrap_email, bootstrap_password)}.")
        except ValueError as error:
            print(f"Skipping administrator bootstrap: {error}", file=sys.stderr)

    server = ThreadingHTTPServer((HOST, PORT), BloodLinkHandler)
    print(f"BloodLink listening on http://{HOST}:{PORT}")
    print(
        "Alerts: SMS and IVR are "
        + ("configured." if twilio_configured() and public_base_url() else "not fully configured.")
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping BloodLink.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())

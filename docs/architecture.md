# Architecture

BloodLink is a single-process Python service: one HTTP server that serves the REST API, the Twilio IVR webhooks and the static front end, backed by a SQLite file.

It deliberately uses **only the Python standard library** — no Flask, no requests, no ORM. That keeps the container small, the dependency surface at zero, and the whole system auditable in one file.

---

## System context

```
                    ┌─────────────────────────────────────────────┐
                    │                BloodLink                    │
                    │                                             │
  Hospital staff ──▶│  app/index.html  +  app/app.js  (Bootstrap) │
  Donors         ──▶│          │  same-origin fetch, session cookie│
  Admin          ──▶│          ▼                                  │
                    │  server.py  ── ThreadingHTTPServer          │
                    │    ├── REST API      /api/*                 │
                    │    ├── IVR webhooks  /ivr/*                 │
                    │    └── Static files  /, /app.js, /styles.css│
                    │          │                                  │
                    │          ▼                                  │
                    │    SQLite  data/blood_match.db              │
                    └──────────┬──────────────────────────────────┘
                               │ HTTPS (outbound)
                               ▼
                    ┌─────────────────────────────────────────────┐
                    │  Twilio                                     │
                    │    ├── Programmable Messaging  (SMS)        │
                    │    └── Programmable Voice      (IVR call)   │
                    │            │  signed webhook back to /ivr/* │
                    └────────────┴─────────────────────────────────┘
```

---

## Layers inside `server.py`

| Section | Responsibility |
| --- | --- |
| Constants & config | Environment-driven settings, allowed values, compatibility tables |
| `initialize_db()` | Schema creation and `PRAGMA user_version` guard |
| Password hashing | PBKDF2-HMAC-SHA256 at 310,000 iterations with a per-user salt |
| Validation helpers | `clean_text`, `validate_blood_group`, `clean_phone`, `parse_coordinate`, `parse_date` |
| Matching engine | `COMPATIBLE_DONORS`, `match_donors`, `haversine_km` |
| Twilio integration | `send_twilio_sms`, `send_twilio_call`, `twilio_signature_valid`, TwiML builders |
| `BloodLinkHandler` | Routing in `do_GET` / `do_POST` / `do_PATCH`, one method per feature |
| `ensure_admin()` | Admin bootstrap used by both the CLI and `ADMIN_EMAIL`/`ADMIN_PASSWORD` |
| `run()` | Argument parsing, start-up checks, server loop |

### Request lifecycle

```
HTTP request
   │
   ├─ parse path + query
   ├─ dispatch on method and path pattern
   │     │
   │     ├─ current_user()            reads the session cookie, hashes it,
   │     │                             joins sessions × users, checks expiry
   │     ├─ require_role(...)         role gate (donor / hospital / admin)
   │     ├─ read_json()               size cap, content-type check, JSON object check
   │     ├─ feature logic             validation → SQL → response payload
   │     │
   │     ├─ APIError(status, message) ──▶ {"error": "..."}
   │     └─ success                  ──▶ JSON or TwiML
   │
   └─ end_headers() adds CSP, nosniff, referrer policy, frame deny
```

Every error path returns JSON of the form `{"error": "..."}` with an appropriate status code (400 validation, 401 unauthenticated, 403 role or verification, 404 missing, 409 conflict, 503 Twilio unconfigured).

---

## Identity and roles

| Role | Created by | Can do |
| --- | --- | --- |
| `donor` | `POST /api/register` | Own profile, donor search, matching requests, respond, receive alerts |
| `hospital` | `POST /api/hospitals/register` | Everything a donor cannot: request **only after admin approval** |
| `admin` | CLI / env bootstrap | Verification queue, approve/reject, dispatch alerts for any request |

A user row has exactly one role. There is no "recipient" role any more: the requirement is that **only verified institutions** can request donors, which removes the ability for an unverified member of the public to trigger a mass alert.

Session handling:

- Token: `secrets.token_urlsafe(32)`, stored only as a SHA-256 hash in `sessions.token_hash`.
- Cookie: `bloodlink_session`, `HttpOnly`, `SameSite=Strict`, `Path=/`, `Max-Age=604800` (7 days), `Secure` when `SESSION_COOKIE_SECURE=true`.
- Expiry is enforced in SQL (`expires_at > now`), not in the client.

---

## Onboarding gate (the core state machine)

```
 hospital registers
        │
        ▼
   ┌─────────┐   admin approves   ┌──────────┐
   │ pending │ ─────────────────▶ │ approved │ ──▶ may create requests + alerts
   └────┬────┘                    └──────────┘
        │   admin rejects
        ▼
   ┌──────────┐
   │ rejected │ ──▶ blocked with 403
   └──────────┘
```

Enforced in `approved_hospital()`, which every request-creating path calls. The check is server-side; the UI merely hides the form.

A verification decision is terminal: a second `PATCH /api/admin/hospitals/{id}/verify` returns `409` with the current status, so the audit record cannot be rewritten.

---

## Matching engine

Matching is a pure function over the database, `match_donors()`, and is used by three callers (search, request creation, alert dispatch) so all three agree.

1. **Compatibility.** `DONOR_TO_RECIPIENTS` maps each donor group to the recipient groups it can supply; `COMPATIBLE_DONORS` is its inverse, computed at import time with negative groups first.
2. **Eligibility.** `available = 1` and outside the 90-day cooldown (`donor_eligible`).
3. **Proximity.** A donor matches when the normalised city names match **or** both sides have coordinates and `haversine_km(...) <= radius_km`.
4. **Ordering.** Nearest first (donors with a known distance ahead of unknown), then city, then name.

Distance is computed in Python rather than SQL because SQLite has no trigonometry functions by default.

---

## Alert pipeline

```
POST /api/alerts/send  {request_id, channels:["sms","ivr"]}
        │
        ├─ role check: hospital (own request) or admin (any)
        ├─ request must be open
        ├─ recompute matches (same engine as above)
        ├─ for each matched donor × channel:
        │     ├─ skip if not opted in to that channel
        │     ├─ skip if already alerted on this request+channel (idempotent)
        │     ├─ SMS  → Twilio Messages API
        │     ├─ IVR  → Twilio Calls API, Url={PUBLIC_BASE_URL}/ivr/voice?request_id&donor
        │     └─ record outcome (sent / failed / not_configured) in alert_outcomes
        └─ respond with per-channel counts + per-attempt results
```

Nothing about a request depends on Twilio being reachable: the request row is committed first, and every notification attempt is recorded with its outcome. That is why the dashboard can show *"2 matching donors, SMS not configured"* instead of failing.

---

## IVR webhook sequence

```
Twilio                          server.py                    database
   │ Calls API creates call        │
   │ ── POST /ivr/voice ──────────▶│ verify X-Twilio-Signature
   │                               │ request + donor lookup
   │ ◀── TwiML <Gather> ───────────│ "press 1 … press 2 …"
   │                               │
   │ ── POST /ivr/gather Digits=1 ▶│ verify signature
   │                               │ INSERT request_responses (source='ivr')
   │                               │ UPDATE blood_requests → matched
   │                               │ INSERT alert_outcomes (outcome='accepted')
   │ ◀── TwiML <Say> Thank you ────│
```

Signature verification is `HMAC-SHA1(auth_token, full_url + sorted(params))`, base64 encoded, compared with `hmac.compare_digest`. The full URL must include the raw query string — decoding it breaks the signature.

---

## Threading and concurrency

`ThreadingHTTPServer` handles each connection in its own thread. Each database access opens a short-lived connection (`connect_db()`) with a 10-second timeout and `PRAGMA foreign_keys = ON`, so there is no shared connection to lock. SQLite serialises writes; the write volume here is tiny.

`protocol_version = "HTTP/1.1"` with explicit `Content-Length` on every response keeps keep-alive connections in sync, and `drain_body()` consumes unread request bodies before an error reply so a rejected POST cannot desynchronise the connection.

---

## Design decisions worth defending

| Decision | Why |
| --- | --- |
| No third-party packages | Zero supply-chain risk, tiny image, one auditable file |
| SQLite | Single-file, zero-config, perfect for a prototype that must run anywhere |
| Server-side pagination-free lists capped at 100–200 rows | Keeps queries bounded without an API surface nobody needs yet |
| Compatibility rules, not equality | A donor with O− can help any recipient — the naive filter would hide them |
| Cooldown as a matching filter, not a flag flip | A donor cannot "forget" to turn availability off after donating |
| Record-and-report alert outcomes | Operators need to know who was actually reached, not just who matched |
| Signature-verified webhooks | The IVR endpoints are public by nature; unsigned calls must be rejected |

---

## Known limitations

- No rate limiting or CAPTCHA on registration or login.
- Admin review uses a free-text note rather than a document upload with an audit trail.
- Lists are ordered and capped, not paginated.
- Single-node only: no horizontal scaling story, no background job queue for retries.
- Distance matching depends on coordinates being supplied; without them only city-name matching applies.

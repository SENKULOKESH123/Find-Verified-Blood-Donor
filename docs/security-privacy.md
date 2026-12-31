# Security & Privacy

BloodLink handles donor phone numbers and the location of emergencies. The design principle throughout is **collect the minimum, disclose only with explicit consent, and record who reached whom.**

This document is an honest account of what the code does and what it does not do. Do not present this prototype as a certified or clinically validated system.

---

## What the code enforces

### Donor contact details are never disclosed by search

`GET /api/donors` and `/api/donors/match` return `name`, `blood_group`, `city`, `distance_km`, `accepts_sms` and `accepts_ivr`. There is no code path that includes `phone` in a search result — the query selects it for matching purposes but the response builder does not emit it.

Contact details are shared with a hospital **only** when:

- the donor clicks *"I can help — share my contact"* in the portal (`source='portal'`), or
- the donor presses **1** on the automated call (`source='ivr'`).

### Explicit, per-channel consent

A donor opts in to SMS and to IVR **separately** (`sms_opt_in`, `ivr_opt_in`). The alert dispatcher skips any donor who has not opted in to the channel being used, and records that as `skipped` rather than contacting them.

### Only verified institutions can trigger a mass alert

This was the main change from v1. A member of the public used to be able to create a request and therefore trigger SMS to every matching donor. Now:

1. The hospital registers in advance (`POST /api/hospitals/register`) and the account starts `pending`.
2. An administrator reviews credentials and approves or rejects (`PATCH /api/admin/hospitals/{id}/verify`).
3. `approved_hospital()` is called on every request-creating path and returns `403` for `pending` and `rejected` accounts.

The UI hides the form for unapproved accounts, but the gate is server-side and independently tested.

### Session security

| Control | Implementation |
| --- | --- |
| Cookie | `bloodlink_session`, `HttpOnly`, `SameSite=Strict`, `Path=/`, `Max-Age=604800` |
| Transport | `Secure` flag added when `SESSION_COOKIE_SECURE=true`; must be set behind HTTPS |
| Storage | Only the SHA-256 of the token is stored; the raw cookie value never touches the database |
| Lifetime | 7 days, checked in SQL on every request |
| Revocation | `POST /api/logout` deletes the row; a stolen token then fails |
| Entropy | `secrets.token_urlsafe(32)` |

### Password storage

PBKDF2-HMAC-SHA256, 310,000 iterations, 16-byte random salt per user, stored as `pbkdf2_sha256$<iterations>$<salt>$<hash>`.

Verification compares with `hmac.compare_digest`, so timing does not leak. The iteration count is stored with the hash, which allows it to be raised later without invalidating existing passwords.

Password requirements: 12–256 characters.

### Twilio webhook authentication

`/ivr/voice` and `/ivr/gather` are public by necessity — Twilio has to reach them. Both verify the `X-Twilio-Signature` header:

```
signature = base64( HMAC-SHA1( auth_token, full_request_url + sorted(POST params key+value) ) )
```

compared with `hmac.compare_digest`. The URL used for verification includes the raw, still-encoded query string; decoding it would break the signature (this was a real bug the test suite caught).

- Invalid or missing signature → `403` and no database write.
- `TWILIO_AUTH_TOKEN` not set → `503`. The webhooks refuse to operate rather than trusting unsigned requests.

### Input validation

| Input | Control |
| --- | --- |
| Request body | `Content-Type: application/json` required, capped at 32 KB, must be a JSON object |
| Blood group | whitelist of the eight groups |
| Urgency | whitelist `routine` / `urgent` / `emergency` |
| Institution type | whitelist `hospital` / `blood_bank` |
| Decision | whitelist `approve` / `reject` |
| Units | integer 1–10, booleans rejected |
| Patient age | integer 0–120 |
| Coordinates | numeric, latitude ±90, longitude ±180, both-or-neither |
| Radius | numeric 1–500 |
| Dates | strict `YYYY-MM-DD` plus real-calendar validation (2026-02-30 rejected) |
| Phone | regex `\+?[0-9 ()-]{7,25}` |
| Email | regex, max 254 chars, lower-cased before storage |
| JSON types | `isinstance` checks reject lists and objects where a string or boolean is expected |

### SQL injection

Every query is parameterised. The one place SQL is assembled dynamically — `donor_search_sql()` — interpolates only the number of `?` placeholders, never user data. `update_donor()` builds its `SET` clause from keys validated against a fixed allow-list.

### Web hardening

`end_headers()` applies to every response:

```
X-Content-Type-Options: nosniff
Referrer-Policy: same-origin
X-Frame-Options: DENY
Content-Security-Policy: default-src 'self'; style-src 'self' https://cdn.jsdelivr.net;
    script-src 'self'; img-src 'self' data:; connect-src 'self';
    base-uri 'self'; form-action 'self'; frame-ancestors 'none'
```

### Logging hygiene

`log_message()` prints only the timestamp, method and **path** — never the client IP, the query string, or the request body. Session tokens, phone numbers and coordinates therefore do not end up in logs.

### Node traversal prevention

`serve_static()` resolves the requested path and rejects anything outside the `app/` directory, falling back to `index.html`.

### Data minimisation in messages

Outbound SMS carries only: blood group, urgency, units, hospital name and city. No patient name, no phone numbers, no medical details. The IVR script says the same. Request `notes` is explicitly labelled in the UI as a place not to put sensitive details.

---

## What this build does **not** claim

Be direct about these when presenting the project:

| Not done | Why it matters |
| --- | --- |
| **Identity verification** | Anyone can register as a donor with any blood group. Nobody checks a donor card, ID, or a recent test. |
| **Blood group verification** | The donor self-reports their group. A mis-typed group is a clinical risk. |
| **Eligibility screening** | The 90-day cooldown is a scheduling rule, not a medical clearance. It does not check haemoglobin, weight, age, medication or infection status. |
| **Clinical accreditation of hospitals** | An admin reviews a license number typed into a form. That is an administrative check, not a government registry lookup. |
| **Medical need verification** | A verified hospital can request blood for any stated reason; the platform does not audit that. |
| **Rate limiting / abuse protection** | Registration, login and alert dispatch have no throttling, CAPTCHA or lockout. |
| **Audit trail of admin actions** | `verified_by` and `verified_at` are recorded, but there is no append-only log of logins or reads. |
| **Encryption at rest** | The SQLite file is plaintext on disk. |
| **Backup and retention policy** | None. |
| **Document upload for registration** | The admin review is a free-text note, not a document inspection workflow. |

The UI states plainly: *"BloodLink helps people connect; it is not a medical service. In an emergency, contact your local emergency services and hospital first."* Keep that claim intact.

---

## Before handling real donor data

1. Serve over HTTPS and set `SESSION_COOKIE_SECURE=true`.
2. Move from SQLite to a managed database with encrypted storage, automated backups and a documented retention period.
3. Store Twilio credentials and the admin password in a secret manager; rotate them.
4. Set `PUBLIC_BASE_URL` to the public HTTPS origin; keep the Twilio auth token secret — it is the only thing standing between the IVR endpoints and forged responses.
5. Add rate limiting and lockout on registration, login and `/api/alerts/send`.
6. Add an append-only audit log for logins, searches, alerts and admin decisions.
7. Replace the free-text verification note with a document upload, review checklist and reviewer audit trail.
8. Add a data-retention job that anonymises or deletes donor records on request (and honour deletion requests).
9. Add monitoring and alerting on `failed` and `not_configured` alert outcomes.
10. Have a privacy notice and consent text reviewed before going live.

---

## Deployment-specific notes

- **`PUBLIC_BASE_URL` is required for IVR.** Without it, calls are reported `not_configured` while SMS still works. It must be an HTTPS origin Twilio can reach (deployed host or an ngrok tunnel).
- **Reverse proxies:** the signature is verified against `PUBLIC_BASE_URL + request path`, so a proxy that rewrites the path will break verification. Keep the path intact.
- **The admin bootstrap password** is read from `ADMIN_PASSWORD` at start-up if set. Prefer the one-off `python3 server.py create-admin` command and unset the environment variable afterwards.
- **Cookies and the preview host:** the session cookie is `SameSite=Strict` and host-bound. Workflow works within one origin.

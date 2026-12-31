# Data Model

SQLite, schema version 3 (`PRAGMA user_version = 3`). All timestamps are ISO-8601 UTC strings with second precision.

v3 is **additive** — a v2 database upgrades itself on start-up (the new `blood_stock` table is created with `CREATE TABLE IF NOT EXISTS` and no existing data is touched). A v1 database is still refused rather than migrated in place:

```
RuntimeError: The database at …/data/blood_match.db was created with an older
BloodLink schema. Back it up, remove the file, then start the server again.
```

---

## Entity relationship overview

```
users ──1:1──▶ donors                 (role = donor)
  │
  ├──1:1──▶ hospitals                 (role = hospital)
  │            │
  │            │ 1:N
  │            ▼
  └──────▶ blood_requests ──1:N──▶ request_responses ◀──N:1── donors
                     │                      │
                     └──1:N──▶ alert_outcomes ◀──N:1── donors

users ──1:N──▶ sessions
```

---

## `users`

One row per account. The single place identity and role live.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | INTEGER PK | |
| `full_name` | TEXT | contact person for hospitals |
| `email` | TEXT UNIQUE COLLATE NOCASE | login identifier |
| `password_hash` | TEXT | `pbkdf2_sha256$310000$<salt hex>$<hash hex>` |
| `role` | TEXT | `donor` · `hospital` · `admin` |
| `created_at` | TEXT | |

---

## `donors`

One row per donor account.

| Column | Type | Notes |
| --- | --- | --- |
| `user_id` | INTEGER PK → `users.id` | cascade delete |
| `blood_group` | TEXT | one of `A± B± AB± O±` |
| `city` | TEXT | matched case-insensitively |
| `phone` | TEXT | **never returned by search** |
| `latitude`, `longitude` | REAL NULL | optional; enables radius matching |
| `sms_opt_in` | INTEGER 0/1 | explicit consent for SMS |
| `ivr_opt_in` | INTEGER 0/1 | explicit consent for voice calls |
| `available` | INTEGER 0/1 | donor-controlled toggle |
| `last_donation_date` | TEXT NULL | `YYYY-MM-DD`; drives the 90-day cooldown |
| `created_at` | TEXT | |

Index: `idx_donors_search (blood_group, city, available)`.

**Eligibility is computed, not stored.** `cooldown_remaining_days(last_donation_date)` returns 0 when there is no date or the date is 90 or more days ago; otherwise it returns the days left. A donor is matched or called only when `available = 1` **and** the cooldown is 0.

---

## `hospitals`

One row per hospital or blood bank account — the onboarding and verification record.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | INTEGER PK | |
| `user_id` | INTEGER UNIQUE → `users.id` | cascade delete |
| `institution_name` | TEXT | |
| `institution_type` | TEXT | `hospital` · `blood_bank` |
| `license_number` | TEXT UNIQUE COLLATE NOCASE | unique across the platform |
| `contact_phone` | TEXT | |
| `address` | TEXT | |
| `city`, `state` | TEXT | |
| `latitude`, `longitude` | REAL NULL | default request location |
| `status` | TEXT | `pending` · `approved` · `rejected` |
| `decision_note` | TEXT | admin's reason, shown to the hospital |
| `verified_by` | INTEGER NULL → `users.id` | which admin decided |
| `verified_at` | TEXT NULL | |
| `created_at` | TEXT | |

Index: `idx_hospitals_status (status)`.

The table is the audit record of onboarding: who registered, which admin decided, when, and why.

---

## `blood_requests`

One row per emergency request.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | INTEGER PK | |
| `tracking_code` | TEXT UNIQUE | 12 uppercase hex chars, shown to the hospital |
| `user_id` | INTEGER → `users.id` | the requesting hospital's account |
| `hospital_id` | INTEGER → `hospitals.id` | |
| `patient_name` | TEXT | optional |
| `patient_age` | INTEGER NULL | 0–120 |
| `blood_group` | TEXT | group the patient needs |
| `city` | TEXT | |
| `latitude`, `longitude` | REAL NULL | site location for radius matching |
| `radius_km` | REAL | default 25, max 500 |
| `units` | INTEGER | 1–10 |
| `urgency` | TEXT | `routine` · `urgent` · `emergency` |
| `notes` | TEXT | free text, 500 chars max |
| `status` | TEXT | `open` · `matched` · `fulfilled` · `cancelled` |
| `created_at`, `updated_at` | TEXT | |

Index: `idx_requests_owner (user_id, created_at DESC)`.

Status only moves forward: `open → matched` (on the first donor response, portal or IVR), and `open|matched → fulfilled|cancelled` by the owning hospital.

---

## `request_responses`

The consent record. A row exists only when a donor explicitly agreed to share contact details.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | INTEGER PK | |
| `request_id` | INTEGER → `blood_requests.id` | cascade delete |
| `donor_user_id` | INTEGER → `donors.user_id` | cascade delete |
| `source` | TEXT | `portal` or `ivr` |
| `created_at` | TEXT | |
| — | UNIQUE(`request_id`, `donor_user_id`) | doubles as the dedup guard |

Index: `idx_responses_request (request_id)`.

---

## `alert_outcomes`

One row per notification attempt. This is what makes the alert pipeline auditable.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | INTEGER PK | |
| `request_id` | INTEGER → `blood_requests.id` | cascade delete |
| `donor_user_id` | INTEGER → `donors.user_id` | cascade delete |
| `channel` | TEXT | `sms` or `ivr` |
| `outcome` | TEXT | `sent` · `failed` · `not_configured` · `accepted` · `declined` |
| `detail` | TEXT | Twilio message SID, or the failure reason |
| `created_at` | TEXT | |

Index: `idx_alert_outcomes_request (request_id, donor_user_id, channel)`.

Existing rows are also the idempotency check: a donor already alerted on a channel for a request is skipped on any repeat dispatch.

`accepted` and `declined` are written by the IVR webhook when the donor presses 1 or 2.

---

## `blood_stock`

Units available per blood group at each institution. Drives the hospital dashboard's stock panel.

| Column | Type | Notes |
| --- | --- | --- |
| `hospital_id` | INTEGER → `hospitals.id` | cascade delete |
| `blood_group` | TEXT | one of the eight groups |
| `units_available` | INTEGER | `CHECK (units_available >= 0)` |
| `updated_at` | TEXT | |
| — | PRIMARY KEY(`hospital_id`, `blood_group`) | one row per group per institution |

Index: `idx_blood_stock_group (blood_group)`.

A row exists only once a hospital sets a count for that group. That is deliberate: a hospital that has never used stock tracking has no rows, so donor confirmations do not invent inventory for it. `reserve_unit()` returns `None` in that case and the confirmation response simply omits `stock_reserved`.

Reservation is a read-then-write inside the same connection with a floor of zero (`max(0, current - 1)`), so a repeated confirmation cannot push the count negative.

---

## `sessions`

| Column | Type | Notes |
| --- | --- | --- |
| `token_hash` | TEXT PK | SHA-256 of the cookie token; the raw token is never stored |
| `user_id` | INTEGER → `users.id` | cascade delete |
| `expires_at` | INTEGER | Unix seconds, 7 days from issue |
| `created_at` | TEXT | |

Logout deletes the row; expiry is evaluated in SQL, so a stolen expired token is useless.

---

## Why the shape is what it is

- **Donor and hospital data are separate tables keyed by `user_id`**, not columns on `users`. A donor has a blood group and a hospital has a license number; mixing them would leave half the columns null for every row.
- **Responses and alert outcomes are separate.** A donor can be alerted (outcome recorded) without responding, and can respond without ever being alerted (they found the request themselves in the portal). Collapsing the two would lose that distinction.
- **Hospital verification lives on the `hospitals` row** with `verified_by` and `verified_at`, so "who approved this and when" is answerable from the data.
- **`tracking_code` exists alongside `id`** so a hospital can quote a code internally without exposing a sequential identifier.
- **Cooldown is derived, not stored,** so it can never drift out of sync with the donation date.

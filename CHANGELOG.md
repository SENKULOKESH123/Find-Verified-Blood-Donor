# Changelog

All notable changes to BloodLink are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [semantic versioning](https://semver.org/).

## [2.1.0] — 2026-12-31

Closes the last open item from the requirement document: **real-time blood stock visibility**.

### Added

- **`blood_stock` table** — units available per blood group per institution (`hospital_id`, `blood_group`, `units_available`, `updated_at`, `CHECK (units_available >= 0)`). Schema version 3; the change is additive, so v2 databases upgrade themselves on start-up and no v1 refusal is triggered.
- **`GET /api/hospitals/stock`** — approved hospitals read their own stock; all eight groups are always returned, groups never set read `0`.
- **`POST /api/hospitals/stock`** — set absolute counts (`{"stock": {"O+": 5}}`) or adjust relatively (`{"adjust": {"O+": -1}}`). Integers 0–999, valid blood groups, exactly one of `stock` or `adjust`; an adjustment that would go below zero returns `409` with the current count.
- **Automatic reservation** — when a donor confirms by portal *or* by pressing 1 on the IVR call, one unit of the requested group is reserved from that hospital's stock, and the response reports `stock_reserved`. Stock never drops below zero, and a hospital that never tracked stock is unaffected.
- **Stock panel on the hospital dashboard** — eight numeric fields, a running total, and a save button.
- **6 new tests** covering set/adjust/read, validation and role guards, the pending-hospital block, reservation on confirmation, the zero floor, and the untracked-hospital case. **31 tests total.**

### Documentation

- `docs/api.md` — both stock endpoints with payloads and rules.
- `docs/data-model.md` — the `blood_stock` table and why a missing row is meaningful.
- `README.md` — the *Future enhancements* table now shows all three items complete, plus a **Coverage against the requirement document** matrix mapping every requirement to the code and the test that proves it, and an **Author** section.

---

## [2.0.0] — 2026-12-31

The version specified in the *Blood Donation & Emergency Matching Platform (BloodLink) — Documentation* requirement set.

### Added

- **Hospital registration as a mandatory prerequisite.** `POST /api/hospitals/register` collects institution name, type (`hospital` / `blood_bank`), license or registration number, contact phone, address, city, state and optional coordinates. The account starts as `pending`.
- **Administrator verification workflow.** `GET /api/admin/hospitals/pending`, `GET /api/admin/hospitals`, `PATCH /api/admin/hospitals/{id}/verify` with an `approve` / `reject` decision and an optional note. A decision is terminal; a repeat call returns `409`.
- **Role-based access control** with three roles: `donor`, `hospital`, `admin`. Pending and rejected hospitals are blocked with `403` on every request-creating path.
- **Administrator bootstrap** — `python3 server.py create-admin --email … --password …`, or `ADMIN_EMAIL` / `ADMIN_PASSWORD` on start-up.
- **Blood-group compatibility matching.** `O−` is the universal donor and `AB+` the universal recipient; matching uses a compatibility table rather than exact-group equality. Negative groups are prioritised first.
- **Proximity (radius) matching** using the haversine great-circle formula. A donor matches when the city matches **or** the distance is inside `radius_km`; results are ordered nearest first.
- **Automated voice (IVR) alerts** through Twilio Programmable Voice, alongside SMS. Pressing **1** records the donor's consent and shares their contact with the hospital; pressing **2** records a decline and keeps contact private.
- **Twilio webhooks** `POST /ivr/voice` and `POST /ivr/gather`, both protected by `X-Twilio-Signature` validation (HMAC-SHA1 over the full URL plus sorted POST parameters), returning `403` on a bad signature and `503` when Twilio is not configured.
- **Alert dispatch API** `POST /api/alerts/send` with per-channel, per-donor outcome recording (`sent`, `failed`, `not_configured`, `skipped`, `accepted`, `declined`) and idempotency — a donor already alerted on a channel for a request is skipped on repeat.
- **`alert_outcomes` table** so the alert pipeline is auditable per request.
- **90-day post-donation cooldown.** `last_donation_date` on the donor profile; donors inside the cooldown are not matched, not alerted and cannot respond.
- **Patient details on requests** — `patient_name`, `patient_age`, plus `latitude`, `longitude` and `radius_km`.
- **Separate SMS and IVR consent** flags on the donor profile.
- **Endpoint aliases matching the design document**: `/api/donors/register`, `/api/donors/match`, `/api/requests/create`.
- **Documentation set** in `docs/`: architecture, API reference, data model, workflow guide, security & privacy, deployment.
- **Postman collection** with 26 requests covering every endpoint, including the guard-rail error cases.
- **`LICENSE`** (MIT) and this changelog.
- **Expanded CI** — syntax checks, the full test suite, JavaScript syntax check, Docker build, and a Postman collection validation step.

### Changed

- **Breaking:** roles are now `donor` / `hospital` / `admin`. The previous `recipient` and `both` roles were removed because only verified institutions may request donors.
- **Breaking:** database schema version 2. A v1 database is refused on start-up with a clear message instead of being migrated silently — back it up, remove the file and restart.
- Donor search now requires a blood group **and** a city or coordinates, and returns `compatible_donor_groups` alongside the results.
- `GET /api/me` additionally returns the hospital registration and the donor's cooldown status (`cooldown_remaining_days`, `eligible`).
- Request creation returns a `matching` summary (`compatible_donor_groups`, `matched_donors`, `sms_ready`, `ivr_ready`) instead of dispatching alerts inline. Dispatch is now an explicit step.
- A donor response moves the request to `matched`.
- Test suite expanded from 12 to 25 tests.

### Fixed

- Twilio signature verification no longer double-decodes the query string, which had made every valid webhook look unsigned.
- Unread request bodies are drained before an error response, so a rejected `POST` cannot desynchronise an HTTP/1.1 keep-alive connection.
- A closed request now reports `409` rather than `404` when a donor tries to respond to it.
- Donor responses are validated against blood-group compatibility, not just city and group equality.

### Security

- Donor phone numbers remain absent from every search response; contact details are shared only after portal consent or an IVR keypress of 1.
- Webhook authentication added for the IVR endpoints.
- Body size cap raised from 16 KB to 32 KB to accommodate hospital registrations, still enforced.
- Logging continues to record only timestamp, method and path — no IP, query string or body.

## [1.0.0] — 2026-03-15

Initial release: a dependency-free Python REST API with SQLite, donor registration, private donor search, emergency request tracking and optional Twilio SMS alerts. Session-cookie authentication with PBKDF2 at 310,000 iterations. Docker image and GitHub Actions CI with 12 tests.

# BloodLink — Blood Donation & Emergency Matching Platform

[![CI](https://github.com/SENKULOKESH123/Find-Verified-Blood-Donor/actions/workflows/ci.yml/badge.svg)](https://github.com/SENKULOKESH123/Find-Verified-Blood-Donor/actions/workflows/ci.yml)
![Version](https://img.shields.io/badge/version-2.1.0-a6162d)
![Python](https://img.shields.io/badge/python-3.10%2B-3776ab)
![Dependencies](https://img.shields.io/badge/dependencies-none-2e7d32)
![License](https://img.shields.io/badge/license-MIT-blue)

A real-time emergency blood donor matching and alert system. Verified hospitals and blood banks post an emergency request; BloodLink matches compatible donors nearby and dispatches **SMS and automated voice (IVR) calls** through Twilio.

It runs on the Python standard library only — **no third-party Python packages** — with SQLite storage and a Bootstrap 5 front end.

**Achievement:** Top 14 Finalist — Startup Chhattisgarh

---

## Documentation

| Document | What it covers |
| --- | --- |
| **[docs/workflow-guide.md](docs/workflow-guide.md)** | Step-by-step walkthrough of the whole platform, with what to expect at each step. **Start here.** |
| [docs/architecture.md](docs/architecture.md) | System context, layers, request lifecycle, matching engine, alert pipeline, design decisions |
| [docs/api.md](docs/api.md) | Complete REST reference: every endpoint, field, response shape and status code |
| [docs/data-model.md](docs/data-model.md) | Schema, tables, constraints, indexes and why the shape is what it is |
| [docs/security-privacy.md](docs/security-privacy.md) | What the code enforces — and an honest list of what it does **not** claim |
| [docs/deployment.md](docs/deployment.md) | Local, Docker, Railway, VPS, IVR tunnelling, backups, upgrade from v1 |
| [postman/BloodLink.postman_collection.json](postman/BloodLink.postman_collection.json) | Importable collection: 26 requests covering every endpoint and the guard rails |
| [CHANGELOG.md](CHANGELOG.md) | Release history — v2.1.0 completes the requirement set |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Ground rules, layout, how to make a change |
| [LICENSE](LICENSE) | MIT |

---

## Key features

| Feature | Detail |
| --- | --- |
| **Hospital registration & onboarding** | Hospitals and blood banks register **in advance** with institutional details, contact information, license/registration number, address, city, state and optional coordinates. Registration is a mandatory prerequisite — never done during an emergency. |
| **Admin verification** | Platform administrators review credentials and approve or reject the registration once. Only pre-registered, admin-approved hospitals can submit emergency blood requests. |
| **Donor registration** | Donors register blood group, phone number, city, availability, optional coordinates, last donation date, and separate SMS / IVR consent. |
| **Blood-group compatibility matching** | Matching follows clinical compatibility rules (O− is the universal donor, AB+ the universal recipient), not exact-group equality. |
| **Proximity (radius) search** | Matches when the city matches **or** the great-circle distance is inside the request radius, using the haversine formula. |
| **SMS + IVR alerts** | Twilio Programmable Messaging sends SMS and Twilio Programmable Voice places automated calls: *press 1 to donate and share your number, press 2 to decline*. |
| **Consent-first contact sharing** | Donor phone numbers are never returned by search. Contact details are shared only after the donor presses 1 on the call or clicks "I can help" in the portal. |
| **90-day cooldown** | Donors inside the 90-day post-donation window are not matched, alerted, or allowed to respond. |
| **Role-based access** | Three roles: **donor**, **hospital**, **admin**. |
| **Blood stock dashboard** | Verified hospitals track units available per blood group. A donor confirmation reserves one unit automatically; stock never goes below zero. |
| **Responsive UI** | Bootstrap 5; donors and hospital staff can act quickly from a phone or desktop. |

---

## Roles

| Role | Responsibilities |
| --- | --- |
| **Hospital** | Completes mandatory one-time registration and admin verification **before** requesting donors. Once approved, submits emergency blood requests, dispatches alerts, and sees donors who agreed to share contact. |
| **Admin** | Reviews hospital registrations, verifies credentials, approves or rejects accounts, and monitors the queue. |
| **Donor** | Registers blood group and location, receives SMS/IVR alerts, and responds to coordinate donations. |

---

## Run locally

Requires Python 3.10+. No third-party Python packages.

```bash
# 1. Create the platform administrator (one-time)
python3 server.py create-admin --email admin@example.com --password "a-long-admin-password"

# 2. Start the server
python3 server.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The database is created at `data/blood_match.db`. Set `HOST`, `PORT`, or `APP_DB_PATH` to change the binding or data location.

Alternatively, bootstrap the administrator from the environment on start-up:

```bash
export ADMIN_EMAIL="admin@example.com"
export ADMIN_PASSWORD="a-long-admin-password"
python3 server.py
```

> **Upgrading an existing database:** this release uses schema version 2. A database created by an earlier BloodLink version is refused with a clear message so no donor data is silently corrupted. Back it up, remove `data/blood_match.db`, and restart.

Bootstrap 5.3 is loaded from jsDelivr. The page itself is served locally; an internet connection is needed to load Bootstrap's stylesheet.

---

## SMS and IVR configuration

Alerts are disabled until the Twilio environment variables are set:

```sh
export TWILIO_ACCOUNT_SID="your-account-sid"
export TWILIO_AUTH_TOKEN="your-auth-token"
export TWILIO_FROM_NUMBER="+15550000000"
export PUBLIC_BASE_URL="https://your-public-host"   # required for IVR
```

| Variable | Purpose |
| --- | --- |
| `TWILIO_ACCOUNT_SID` | Twilio account identifier |
| `TWILIO_AUTH_TOKEN` | Twilio auth token; also validates the `X-Twilio-Signature` header on IVR webhooks |
| `TWILIO_FROM_NUMBER` | The Twilio number used for SMS and outbound calls |
| `PUBLIC_BASE_URL` | Public HTTPS origin Twilio can reach, e.g. an ngrok tunnel or the deployed host. Required for IVR. |
| `SESSION_COOKIE_SECURE` | Set `true` behind HTTPS. Default `false` for local HTTP. |

Do not commit real credentials.

**Alert behaviour is deliberately defensive:**

- Requests are saved even when Twilio is not configured or delivery fails.
- Every notification outcome (`sent`, `failed`, `not_configured`, plus `skipped` when a donor did not opt in or was already alerted, and `accepted` / `declined` for IVR keypresses) is recorded and reported per request.
- Only donors who explicitly opted in to the given channel are contacted.
- SMS bodies contain only the blood group, urgency, units, hospital name and city — never patient names, phone numbers or medical details.
- Repeating an alert for the same request skips donors already alerted on that channel.

### IVR webhook flow

```
1. POST /api/alerts/send  → Twilio Calls API places the call
                            URL: {PUBLIC_BASE_URL}/ivr/voice?request_id={id}&donor={id}
2. POST /ivr/voice        → signed Twilio request; replies with TwiML <Gather numDigits="1">
                            "…press 1 if you can donate, press 2 to decline."
3. POST /ivr/gather       → press 1: donor is recorded as a response (source "ivr")
                            press 2: recorded as declined, contact stays private
```

Both webhook endpoints verify the `X-Twilio-Signature` header (HMAC-SHA1 over the full URL plus the sorted POST parameters) with `TWILIO_AUTH_TOKEN`, and return `403` when the signature does not match and `503` when Twilio is not configured.

---

## API

All API request bodies are JSON. Account endpoints set an HTTP-only, SameSite=Strict session cookie; every other endpoint requires an authenticated session.

### Accounts

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Basic liveness check |
| `POST` | `/api/register` | Register a donor (alias: `/api/donors/register`) |
| `POST` | `/api/hospitals/register` | Register a hospital or blood bank — status starts as `pending` |
| `POST` | `/api/login` | Sign in |
| `POST` | `/api/logout` | Revoke the current session |
| `GET` | `/api/me` | Current account, donor profile (with cooldown status) and hospital registration |

### Donors

| Method | Path | Purpose |
| --- | --- | --- |
| `PATCH` | `/api/donors/me` | Update blood group, city, phone, coordinates, availability, SMS/IVR consent, last donation date |
| `GET` | `/api/donors?blood_group=A%2B&city=Raipur` | Compatible donor search — never returns phone numbers |
| `GET` | `/api/donors/match?blood_group=A%2B&latitude=21.25&longitude=81.63&radius_km=25` | Alias of the same search, named as in the design document |
| `GET` | `/api/matches` | Open compatible requests for an available, eligible donor |
| `POST` | `/api/requests/{id}/respond` | Donor consents to share contact with the hospital |

### Hospitals and administrators

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/hospitals/me` | Own hospital registration and its verification status |
| `GET` | `/api/admin/hospitals/pending` | Hospitals awaiting verification (**admin**) |
| `GET` | `/api/admin/hospitals` | All hospital registrations (**admin**) |
| `PATCH` | `/api/admin/hospitals/{id}/verify` | Approve or reject a registration (**admin**) |

### Requests and alerts

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/requests` | Create an emergency request (**approved hospitals only**; alias `/api/requests/create`) and report matching |
| `GET` | `/api/requests` | List own requests with response and alert counts |
| `GET` | `/api/requests/{id}` | Own request with compatible groups, alert outcomes and donor responses |
| `PATCH` | `/api/requests/{id}` | Mark an open request fulfilled or cancelled |

Full reference with every field and response shape: **[docs/api.md](docs/api.md)**.
| `POST` | `/api/alerts/send` | Dispatch SMS and/or IVR alerts for a request |

### Blood-group compatibility

`O−` is the universal donor and `AB+` the universal recipient.

| Recipient needs | Compatible donor groups |
| --- | --- |
| `O−` | `O−` |
| `O+` | `O−`, `O+` |
| `A−` | `A−`, `O−` |
| `A+` | `A−`, `O−`, `A+`, `O+` |
| `B−` | `B−`, `O−` |
| `B+` | `B−`, `O−`, `B+`, `O+` |
| `AB−` | `A−`, `AB−`, `B−`, `O−` |
| `AB+` | all eight groups |

Negative groups are listed first, mirroring clinical priority.

---

## Privacy and safety

Donor search intentionally never returns phone numbers. Donor contact details are shared with a hospital only after the donor chooses "I can help" and confirms sharing, or presses 1 on the IVR call.

This build does not independently verify a donor's identity, blood group, donor eligibility, or the medical need; profiles should not be treated as verified clinical information. Hospital credentials are reviewed by an administrator, which is an administrative check, not a clinical accreditation. Confirm eligibility and coordinate donation with a licensed medical provider.

---

## Container and CI

```bash
docker build -t bloodlink .
docker run --rm -p 8000:8000 -v bloodlink-data:/app/data \
  -e SESSION_COOKIE_SECURE=true \
  -e ADMIN_EMAIL=admin@example.com -e ADMIN_PASSWORD=a-long-admin-password \
  bloodlink
```

GitHub Actions runs the unit/integration suite and checks Python/JavaScript syntax on pushes and pull requests. The container is ready for a container host such as Railway. Add the Twilio values and the administrator credentials through the host's secret settings; configure a persistent volume at `/app/data`.

---

## Tests

```bash
python3 -m unittest discover -s tests -v
```

31 tests cover registration, login and logout, role enforcement, hospital onboarding and admin approval/rejection, blood-group compatibility search, proximity search, distance maths, request lifecycle, donor responses, alert dispatch outcomes, the 90-day cooldown, and the Twilio IVR webhooks including signature validation. The suite uses a temporary SQLite database and never sends SMS or places a call. Blood stock, the 90-day cooldown and the IVR webhooks (including signature validation) are all covered.

---

## Production checklist

- Deploy behind HTTPS and set `SESSION_COOKIE_SECURE=true`.
- Move to a managed database with encrypted backups and a retention policy.
- Configure and rotate Twilio credentials through the hosting provider's secret manager.
- Set `PUBLIC_BASE_URL` to the public HTTPS origin so Twilio can reach the IVR webhooks.
- Add abuse/rate limiting, audit controls, monitoring, and an authorized operator workflow before using real donor data.
- Replace the prompt-based admin review with a document upload and audit trail.

---

## Author

**Senku Lokesh**
B.Tech Computer Science & Engineering, The ICFAI University, Raipur
Portfolio: <https://senkulokesh123.github.io/LOKESH123999.github.io/> · Email: lokeshsenku@gmail.com

**Achievement:** Top 14 Finalist — Startup Chhattisgarh

---

## Coverage against the requirement document

Every requirement in *"Blood Donation & Emergency Matching Platform (BloodLink) — Documentation"* is implemented and covered by a test.

### Key features

| Requirement | Where it lives | Tested by |
| --- | --- | --- |
| Emergency request creation — patient details, blood group, hospital location, urgency | `create_request()` · `POST /api/requests` | `test_request_creation_reports_compatible_matching`, `test_request_validation` |
| Blood group & location matching | `COMPATIBLE_DONORS` + `match_donors()` (haversine, `radius_km`) | `test_search_uses_blood_group_compatibility_and_never_exposes_phone`, `test_proximity_search_uses_coordinates_within_radius`, `test_haversine_distance` |
| Instant automated alerts — SMS **and** IVR | `send_alerts()` · `POST /api/alerts/send` · `/ivr/voice` · `/ivr/gather` | `test_alert_dispatch_reports_outcomes_and_skips_duplicates`, `test_ivr_webhook_prompts_and_records_donor_decision` |
| Responsive cross-device UI | `app/index.html` · `app/app.js` · `app/styles.css` (Bootstrap 5) | manual — `docs/workflow-guide.md` |
| REST API integration | all `/api/*` endpoints | the whole suite |
| Hospital registration & onboarding (prerequisite) | `register_hospital()` · `POST /api/hospitals/register` | `test_hospital_registration_is_pending_until_admin_approval` |
| Admin verification & approval | `verify_hospital()` · `PATCH /api/admin/hospitals/{id}/verify` | `test_hospital_registration_is_pending_until_admin_approval`, `test_rejected_hospital_cannot_request_donors`, `test_admin_verify_validation` |

### Role-based access (doc §2.1)

| Role | Enforced by |
| --- | --- |
| Hospital | `require_role(user, "hospital")` + `approved_hospital()` gate; `test_request_creation_*`, `test_rejected_hospital_*` |
| Admin | `require_role(user, "admin")`; `test_hospital_registration_is_pending_until_admin_approval` (donor gets 403) |
| Donor | `require_role(user, "donor")`; `test_incompatible_donor_cannot_respond`, `test_donation_*` |

### SDLC workflow (doc §4)

| Step | Implementation |
| --- | --- |
| 1. Hospital registration (one-time prerequisite) | `register_hospital()` — status starts `pending` |
| 2. Admin verification (one-time prerequisite) | `verify_hospital()` — `approve` / `reject`, terminal decision |
| 3. Donor registration | `register_donor()` — group, phone, city, availability, consent, coordinates, last donation date |
| 4. Emergency request | `create_request()` — verified hospitals only |
| 5. Matching logic | `match_donors()` — compatibility rules (O− universal donor) + proximity |
| 6. Notification dispatch | `send_alerts()` — Twilio SMS + IVR |
| 7. Confirmation | `respond_to_request()` (portal) and `/ivr/gather` press-1 (call) |

### Core API endpoints (doc §5)

| Documented endpoint | Implemented |
| --- | --- |
| `POST /api/hospitals/register` | ✅ |
| `GET /api/admin/hospitals/pending` | ✅ |
| `PATCH /api/admin/hospitals/{id}/verify` | ✅ |
| `POST /api/donors/register` | ✅ (alias of `POST /api/register`) |
| `GET /api/donors/match` | ✅ (alias of `GET /api/donors`) |
| `POST /api/requests/create` | ✅ (alias of `POST /api/requests`) |
| `POST /api/alerts/send` | ✅ |

### Future enhancements (doc §6)

| Enhancement | Status |
| --- | --- |
| Live availability toggle + **90-day cooldown tracking** | ✅ `last_donation_date`, `cooldown_remaining_days()`; `test_recent_donor_is_excluded_from_matching_until_cooldown_ends`, `test_cooldown_maths` |
| Map-based proximity search (radius, closest first) | ✅ haversine + `radius_km`, results ordered nearest-first |
| Hospital & blood bank dashboard — real-time stock visibility | ✅ **Complete.** `blood_stock` table (institution × blood group × units available), `GET`/`POST /api/hospitals/stock`, a stock panel on the hospital dashboard, and automatic one-unit reservation when a donor confirms (portal or IVR). `test_stock_set_adjust_and_read`, `test_confirmed_donor_reserves_one_stock_unit`, `test_stock_never_goes_below_zero_when_reserving` |

### Not claimed (see docs/security-privacy.md)

Identity, blood-group, eligibility and medical-need verification are **not** performed. The 90-day cooldown is a scheduling rule, not a medical clearance. An administrator's approval is an administrative credential check, not a clinical accreditation.

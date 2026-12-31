# API Reference

Base URL: `http://127.0.0.1:8000` locally, or your deployed origin.

All request and response bodies are JSON. Every `/api/*` endpoint except `/api/health`, `/api/register`, `/api/donors/register`, `/api/hospitals/register`, `/api/login` and `/api/logout` requires a valid `bloodlink_session` cookie.

Errors always take the form:

```json
{ "error": "Human-readable message." }
```

| Status | Meaning |
| --- | --- |
| 200 | Success |
| 201 | Created |
| 400 | Validation failed |
| 401 | Not signed in, or session expired |
| 403 | Wrong role, hospital not verified, donor in cooldown, incompatible blood group |
| 404 | Not found, or not owned by the caller |
| 409 | Conflict (duplicate email, duplicate license, already responded, already decided) |
| 413 / 415 | Body too large / not JSON |
| 503 | Twilio not configured for an IVR webhook |

---

## Blood group compatibility

`O−` is the universal donor; `AB+` the universal recipient.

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

---

## Accounts

### `GET /api/health`

Liveness check. No auth.

```json
{ "status": "ok" }
```

---

### `POST /api/register`

Alias: `POST /api/donors/register`. Registers a **donor** and signs them in.

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `name` | string | yes | 1–100 chars |
| `email` | string | yes | valid address, unique, case-insensitive |
| `password` | string | yes | 12–256 chars |
| `blood_group` | string | yes | one of the eight groups |
| `city` | string | yes | 1–100 chars |
| `phone` | string | yes | 7–25 chars, `+0-9 ()-` |
| `sms_opt_in` | boolean | no | default `false` |
| `ivr_opt_in` | boolean | no | default `false` |
| `latitude` | number | no | −90…90 |
| `longitude` | number | no | −180…180 |
| `last_donation_date` | string | no | `YYYY-MM-DD`; starts the 90-day cooldown |

`role` is optional and, if present, must be `"donor"`. Sending `"recipient"` returns `400` with guidance to use `/api/hospitals/register`.

```bash
curl -c cookies.txt -X POST http://127.0.0.1:8000/api/register \
  -H 'Content-Type: application/json' \
  -d '{"name":"Ananya Verma","email":"ananya@example.com","password":"a-long-password-1",
       "blood_group":"O-","city":"Raipur","phone":"+917710000010",
       "sms_opt_in":true,"ivr_opt_in":true,"latitude":21.25,"longitude":81.63}'
```

**201**

```json
{ "user": { "id": 3, "name": "Ananya Verma", "email": "ananya@example.com", "role": "donor" } }
```

Sets the session cookie.

---

### `POST /api/hospitals/register`

Registers a hospital or blood bank. The account is created immediately, but the institution starts as **`pending`** and cannot request donors until an admin approves it.

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `name` | string | yes | contact person |
| `email` | string | yes | unique |
| `password` | string | yes | 12–256 chars |
| `institution_name` | string | yes | 1–150 chars |
| `institution_type` | string | yes | `hospital` or `blood_bank` |
| `license_number` | string | yes | unique, case-insensitive |
| `contact_phone` | string | yes | 7–25 chars |
| `address` | string | yes | 1–250 chars |
| `city` | string | yes | 1–100 chars |
| `state` | string | yes | 1–100 chars |
| `latitude` | number | no | |
| `longitude` | number | no | |

**201**

```json
{
  "user": { "id": 2, "name": "Dr Rao", "email": "hospital@example.com", "role": "hospital" },
  "hospital": {
    "institution_name": "Raipur Apex Hospital",
    "status": "pending",
    "message": "Registration received. An administrator must verify your credentials before you can submit emergency requests."
  }
}
```

---

### `POST /api/login`

```json
{ "email": "admin@example.com", "password": "a-long-admin-password" }
```

**200** → `{ "user": { ... } }` and a fresh session cookie. **401** on bad credentials (the same message for unknown email and wrong password).

---

### `POST /api/logout`

Deletes the session row and clears the cookie. **200** `{"status":"ok"}`.

---

### `GET /api/me`

Returns the caller, plus their donor profile or hospital registration when they have one.

```json
{
  "user": { "id": 3, "name": "Ananya Verma", "email": "ananya@example.com", "role": "donor" },
  "donor": {
    "blood_group": "O-", "city": "Raipur", "phone": "+917710000010",
    "latitude": 21.25, "longitude": 81.63,
    "sms_opt_in": 1, "ivr_opt_in": 1, "available": 1,
    "last_donation_date": null,
    "cooldown_remaining_days": 0,
    "eligible": true
  },
  "hospital": null
}
```

For a hospital account the `hospital` object carries `institution_name`, `status`, `decision_note`, `verified_at`, address and coordinates.

---

## Donors

### `PATCH /api/donors/me`

Donors only. Any subset of:

`blood_group`, `city`, `phone`, `latitude`, `longitude`, `sms_opt_in`, `ivr_opt_in`, `available`, `last_donation_date`

`last_donation_date` accepts `YYYY-MM-DD` or `null`/`""` to clear it. Booleans must be real booleans. **200** `{"status":"updated"}`.

---

### `GET /api/donors` · `GET /api/donors/match`

Compatible donor search. **Phone numbers are never returned.**

Query parameters:

| Parameter | Required | Notes |
| --- | --- | --- |
| `blood_group` | yes | the group the patient needs |
| `city` | one of | 1–100 chars; exact match, case-insensitive |
| `latitude` + `longitude` | one of | both or neither |
| `radius_km` | no | 1–500, default 25; only used with coordinates |

At least a city or a coordinate pair is required.

```bash
curl -b cookies.txt 'http://127.0.0.1:8000/api/donors?blood_group=A%2B&city=Raipur'
curl -b cookies.txt 'http://127.0.0.1:8000/api/donors/match?blood_group=A%2B&latitude=21.2514&longitude=81.6296&radius_km=40'
```

**200**

```json
{
  "required_group": "A+",
  "compatible_donor_groups": ["A-", "O-", "A+", "O+"],
  "note": "Only available donors outside the 90-day post-donation cooldown are matched.",
  "donors": [
    {
      "name": "Ananya Verma",
      "blood_group": "O-",
      "city": "Raipur",
      "distance_km": 0.2,
      "accepts_sms": true,
      "accepts_ivr": true
    }
  ]
}
```

Results are ordered nearest-first.

---

### `GET /api/matches`

Donors only. Open requests the caller is compatible with, inside the request's city or radius, that they have not already answered.

**403** if the donor profile is unavailable or inside the 90-day cooldown.

```json
{
  "matches": [
    {
      "id": 1, "tracking_code": "6F18B3092E69", "blood_group": "A+",
      "city": "Raipur", "units": 2, "urgency": "emergency",
      "latitude": 21.2514, "longitude": 81.6296, "radius_km": 40.0,
      "created_at": "2026-12-31T04:58:01+00:00",
      "institution_name": "Raipur Apex Hospital",
      "distance_km": 0.2
    }
  ]
}
```

---

### `POST /api/requests/{id}/respond`

Donor consents to share their name and phone number with the hospital. Body `{}`.

Rules enforced: donor role, available profile, outside cooldown, request still open, donor's group compatible with the requested group.

**201** `{"status":"interest_shared"}`. Also moves the request from `open` to `matched`.
**409** if the donor already responded. **403** if incompatible, unavailable, or in cooldown.

---

## Hospitals and administrators

### `GET /api/hospitals/me`

Hospital (or admin) role. Returns the caller's own registration including `status` and `decision_note`.

### `GET /api/admin/hospitals/pending`

Admin only. Hospitals awaiting verification, oldest first.

### `GET /api/admin/hospitals`

Admin only. Every registration, with `contact_person` and `contact_email`.

### `PATCH /api/admin/hospitals/{id}/verify`

Admin only.

```json
{ "decision": "approve", "note": "License CG-4417 verified against the state registry." }
```

`decision` is `approve` or `reject`; `note` is 0–300 chars.

**200** `{"status":"approved","note":"…"}`.
**409** if the registration was already decided. **404** if the hospital does not exist.

---

## Requests and alerts

### `POST /api/requests`

Alias: `POST /api/requests/create`. **Approved hospitals only.**

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `blood_group` | string | yes | group the patient needs |
| `city` | string | no | defaults to the hospital's city |
| `units` | integer | no | 1–10, default 1 |
| `urgency` | string | no | `routine`, `urgent` (default), `emergency` |
| `patient_name` | string | no | 0–100 chars |
| `patient_age` | integer | no | 0–120 |
| `latitude`, `longitude` | number | no | both or neither; defaults to the hospital's coordinates |
| `radius_km` | number | no | 1–500, default 25 |
| `notes` | string | no | 0–500 chars |

**403** when the caller has no registration (`"Register your hospital …"`), is `pending` (`"…awaiting administrator verification."`), or was `rejected`.

**201**

```json
{
  "request": {
    "id": 1, "tracking_code": "6F18B3092E69", "blood_group": "A+",
    "city": "Raipur", "units": 2, "urgency": "emergency",
    "status": "open", "created_at": "2026-12-31T04:58:01+00:00"
  },
  "matching": {
    "compatible_donor_groups": ["A-", "O-", "A+", "O+"],
    "matched_donors": 2,
    "sms_ready": 2,
    "ivr_ready": 1
  }
}
```

No alerts are sent by this call — dispatch is an explicit, auditable step.

---

### `GET /api/requests`

The caller's own requests, newest first, with `response_count` and `alert_count`.

For a donor this returns whatever they own (normally an empty list); they use `/api/matches` instead.

---

### `GET /api/requests/{id}`

Owner only. Returns the request, the compatible groups, alert outcomes grouped by channel, and the donors who agreed to share contact.

```json
{
  "request": { "id": 1, "status": "matched", "institution_name": "Raipur Apex Hospital", "...": "..." },
  "compatible_donor_groups": ["A-", "O-", "A+", "O+"],
  "alerts": { "sms": { "not_configured": 2 }, "ivr": { "not_configured": 1 } },
  "responses": [
    {
      "name": "Ananya Verma", "phone": "+917710000010",
      "blood_group": "O-", "city": "Raipur",
      "source": "portal", "created_at": "2026-12-31T04:58:04+00:00"
    }
  ]
}
```

`source` is `portal` or `ivr`.

---

### `PATCH /api/requests/{id}`

Owner only. `{"status":"fulfilled"}` or `{"status":"cancelled"}`.

**409** if the request is no longer open. **400** for any other status value.

---

### `GET /api/hospitals/stock`

**Approved hospitals only.** Units available by blood group for the caller's institution.

```json
{
  "hospital_id": 1,
  "institution_name": "Raipur Apex Hospital",
  "stock": { "A+": 2, "A-": 0, "AB+": 0, "AB-": 0, "B+": 3, "B-": 0, "O+": 4, "O-": 0 },
  "total_units": 9,
  "updated_at": "2026-12-31T05:40:12+00:00"
}
```

All eight groups are always present; groups that were never set read `0`.

---

### `POST /api/hospitals/stock`

**Approved hospitals only.** Set absolute counts, or adjust relative to the current count. Send exactly one of `stock` or `adjust`.

```json
{ "stock": { "O+": 5, "A-": 2 } }
```

```json
{ "adjust": { "O+": -1, "B+": 3 } }
```

| Rule | Behaviour |
| --- | --- |
| Units must be integers 0–999 | Booleans and non-integers → `400` |
| Blood group must be one of the eight | otherwise → `400` |
| `stock` and `adjust` together | `400` |
| `adjust` driving a count below zero | `409` with the current count in the message |
| Response | same shape as `GET`, with the full stock map after the change |

**Automatic reservation:** when a donor confirms — by clicking *"I can help"* or by pressing **1** on the IVR call — one unit of the requested blood group is reserved from that hospital's stock. The response includes `"stock_reserved": {"blood_group": "A+", "units_available": 1}`. A hospital that has never tracked stock is unaffected, and a count of `0` never goes negative.

---

### `POST /api/alerts/send`

Hospital (own request) or admin (any request).

```json
{ "request_id": 1, "channels": ["sms", "ivr"] }
```

`channels` defaults to both. Each matched donor is contacted on a channel only if they opted in, and only once per request and channel.

**200**

```json
{
  "request_id": 1,
  "matched_donors": 2,
  "channels": {
    "sms": { "sent": 0, "failed": 0, "not_configured": 2, "skipped": 0 },
    "ivr": { "sent": 0, "failed": 0, "not_configured": 1, "skipped": 1 }
  },
  "results": [
    { "channel": "sms", "outcome": "not_configured", "detail": "Twilio credentials are not configured." }
  ]
}
```

`skipped` means the donor did not opt in to that channel or was already alerted.

---

## Twilio IVR webhooks

Both endpoints are public by nature and are therefore signature-verified. They are not part of the cookie-authenticated API.

### `POST /ivr/voice?request_id={id}&donor={id}`

Called by Twilio when the donor answers.

Verifies `X-Twilio-Signature`, then replies with:

```xml
<Response>
  <Gather numDigits="1" action="https://host/ivr/gather?request_id=1&amp;donor=3" method="POST" timeout="8">
    <Say voice="alice" language="en-IN">
      BloodLink emergency alert. Raipur Apex Hospital in Raipur needs A+ blood.
      Press 1 if you can donate and share your contact number. Press 2 to decline.
    </Say>
  </Gather>
  <Say voice="alice" language="en-IN">We did not receive a keypress. Thank you for your time.</Say>
  <Hangup/>
</Response>
```

If the request is already closed it says so and hangs up.

### `POST /ivr/gather?request_id={id}&donor={id}`

Form-encoded body from Twilio includes `Digits`.

| `Digits` | Effect |
| --- | --- |
| `1` | Records a `request_responses` row with `source='ivr'`, moves the request to `matched`, logs `alert_outcomes.outcome='accepted'`, and confirms the donor's number will be shared |
| `2` | Logs `alert_outcomes.outcome='declined'`; contact details stay private |
| anything else | Thanks the donor and hangs up |

**403** on an invalid signature. **503** when `TWILIO_AUTH_TOKEN` is not set.

---

## Status codes by scenario

| Scenario | Status |
| --- | --- |
| Registering with an existing email | 409 |
| Registering with an existing license number | 409 |
| Signing in with wrong credentials | 401 |
| Donor searching without signing in | 401 |
| Donor role calling `/api/admin/*` | 403 |
| Pending or rejected hospital creating a request | 403 |
| Incompatible donor responding | 403 |
| Donor inside the 90-day cooldown | 403 |
| Responding twice to the same request | 409 |
| Approving an already-decided registration | 409 |
| Closing a request twice | 409 |
| Unsigned or badly signed IVR webhook | 403 |

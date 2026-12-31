# End-to-End Workflow Guide

A click-by-click walkthrough of the whole platform: from an empty database to a hospital calling a donor who presses 1.

Follow this order. Each step states what you should see.

---

## 0. Start the server and create the administrator

```bash
python3 server.py create-admin --email admin@example.com --password "a-long-admin-password"
python3 server.py
```

Open <http://127.0.0.1:8000>.

✔ You should see the landing page with **Register your hospital** and **Become a donor** buttons.

---

## 1. Hospital registers (prerequisite — before any emergency)

The requirement: *hospitals and blood banks must register through the portal in advance as a mandatory prerequisite before requesting donors — not at the time of an emergency blood request.*

Click **Register your hospital** (in the hero or the *For hospitals* section).

1. The auth dialog opens on **Create account** with the role set to **Hospital or blood bank**.
2. Fill in:
   - Full name — the contact person, e.g. `Dr Rao`
   - Email — `hospital@demo.test`
   - Password — at least 12 characters
   - I'm here as a — **Hospital or blood bank**
   - Institution name — `Raipur Apex Hospital`
   - Institution type — **Hospital** (or **Blood bank**)
   - License / registration number — `CG-HOSP-4417`
   - Contact phone — `+917710000001`
   - Address — `12 Jail Road`
   - City — `Raipur`
   - State — `Chhattisgarh`
3. Submit.

✔ You are signed in (the dashboard appears) and the status banner reads:

> **Raipur Apex Hospital is awaiting administrator verification.**
> Requests stay locked until an administrator approves your credentials.

✔ The **Emergency blood request** form is **not visible**.

> Optional: set the hospital's latitude and longitude later through the API. Coordinates let BloodLink match donors by distance instead of city name only.

---

## 2. Pending hospitals cannot request donors

If you try to submit a request while pending — through the UI or directly — the server refuses:

```bash
curl -b hospital.cookies -X POST http://127.0.0.1:8000/api/requests \
  -H 'Content-Type: application/json' \
  -d '{"blood_group":"A+","city":"Raipur"}'
```

```json
{ "error": "Your hospital registration is awaiting administrator verification." }
```

HTTP **403**. This is the safeguard that stops an unverified member of the public from triggering a mass alert.

---

## 3. Admin signs in and verifies the hospital

Sign out, then sign in as `admin@example.com`.

✔ The dashboard title reads **Verification queue** and the *Hospital verification queue* panel lists `Raipur Apex Hospital` with a `pending` chip and its license number, city, contact person and email.

1. Click **Approve**.
2. A prompt asks for an optional note — enter `License CG-HOSP-4417 verified against the state registry.`

✔ The hospital disappears from the pending queue.

Behind the scenes:

```http
PATCH /api/admin/hospitals/1/verify
{ "decision": "approve", "note": "License CG-HOSP-4417 verified against the state registry." }
```

Approve or Reject is a **one-time decision** — a second call returns `409`, so the record cannot be quietly rewritten.

---

## 4. Hospitals register donors

Donors register through **Become a donor**.

Fill in blood group, city, phone number, and tick the alert consents:

- ☑ *I agree to receive SMS alerts about matching blood requests*
- ☑ *I agree to receive automated voice (IVR) calls*

The two consents are independent — a donor can accept SMS and refuse calls.

Register at least two donors in the same city as the hospital with **different** blood groups so you can see compatibility work. For example:

| Donor | Blood group | City | SMS | IVR |
| --- | --- | --- | --- | --- |
| Ananya Verma | `O−` | Raipur | ✔ | ✔ |
| Rohit Sahu | `A+` | Raipur | ✔ | ✗ |
| Meera Nair | `B+` | Bhilai | ✔ | ✔ |

`O−` matters: it is the universal donor and can be matched to any recipient.

---

## 5. The hospital returns and creates an emergency request

Sign out and sign back in as `hospital@demo.test`.

✔ The status banner is now green: **Raipur Apex Hospital is verified.**
✔ The **Emergency blood request** form is visible, with the city and coordinates pre-filled from the hospital record.

Fill in:

| Field | Value |
| --- | --- |
| Blood group needed | `A+` |
| City or area | `Raipur` |
| Units needed | `2` |
| Urgency | `Emergency` |
| Patient name | `Demo Patient` |
| Patient age | `34` |
| Search radius (km) | `40` |

Submit.

✔ The message reads:

> Request 6F18B3092E69 created. **2** compatible donor(s) matched (**2** accept SMS, **1** accept IVR). Dispatch alerts from the list below.

### Why those two donors?

`A+` recipients can receive from `A−`, `O−`, `A+`, `O+`.

- **Ananya (O−, Raipur)** — compatible, same city → matched
- **Rohit (A+, Raipur)** — compatible, same city → matched
- **Meera (B+, Bhilai)** — `B+` cannot donate to an `A+` recipient → correctly excluded

---

## 6. Dispatch the alerts

In the request card, click **Send SMS + IVR alerts**.

✔ A dialog reports the outcome per channel, for example:

```
Matched donors: 2
SMS — sent 0, failed 0, not configured 2, skipped 0
IVR — sent 0, failed 0, not configured 1, skipped 1
```

- **`skipped` for IVR (1)** — Rohit did not consent to voice calls, so he is not called. Consent is respected.
- **`not_configured`** — Twilio is not configured in this environment (see step 9 to enable it).
- Repeating the dispatch skips donors already alerted on that channel, so nobody is spammed twice.

Click **View responses** at any point to see the compatible group list and the alert outcomes stored for the request.

---

## 7. The donor sees the match and consents

Sign out and sign in as `ananya@demo.test`.

✔ Under *Matching blood requests* the card reads:

> `2 unit(s) · Raipur · 0.2 km` — Raipur Apex Hospital · emergency · Tracking 6F18B3092E69

Click **I can help — share my contact** and confirm the consent prompt.

✔ The card disappears from her match list (she has already answered).

---

## 8. The hospital sees the donor's contact details

Back as `hospital@demo.test`, click **View responses**.

✔

> **Donors who agreed to share contact details**
> Ananya Verma · O- · Raipur · +917710000010 (via portal)
>
> **Alert outcomes**
> SMS: not_configured 2
> IVR: not_configured 1

The request status has moved from `open` to **`matched`**.

This is the core privacy property: **Ananya's phone number only became visible because she chose to share it.** Searching for donors never reveals a number.

---

## 9. Enabling real SMS and voice calls

Set the Twilio environment variables and a public HTTPS origin, then restart:

```bash
export TWILIO_ACCOUNT_SID="…"
export TWILIO_AUTH_TOKEN="…"
export TWILIO_FROM_NUMBER="+15550000000"
export PUBLIC_BASE_URL="https://your-public-host"
python3 server.py
```

Create a fresh request and dispatch again. Now:

- **SMS** — the donor receives: *"BloodLink: emergency need for A+ blood (2 unit(s)) at Raipur Apex Hospital, Raipur. Open the BloodLink portal to respond. Do not reply to this message."*
- **IVR** — the donor's phone rings, and an automated voice says: *"BloodLink emergency alert. Raipur Apex Hospital in Raipur needs A+ blood. Press 1 if you can donate and share your contact number. Press 2 to decline."*

| Key pressed | What happens |
| --- | --- |
| **1** | The donor is recorded as a response with source `ivr`, the request becomes `matched`, the hospital sees their phone number, and `accepted` is logged |
| **2** | Recorded as `declined`; their number stays private |
| nothing / other | "We did not receive a valid keypress." and the call ends |

Every webhook call must carry a valid `X-Twilio-Signature`; unsigned requests are rejected with `403`.

---

## 10. The 90-day cooldown

Sign in as a donor, open **Donor profile**, set **Last donation date** to a date within the last 90 days, and save.

✔ The match list is replaced with:

> You are inside the 90-day post-donation cooldown (80 day(s) remaining). You cannot be matched until it ends.

And on the server side, that donor:

- is **excluded** from `matched_donors` when a hospital creates a request
- is **never alerted** (SMS or IVR)
- gets `403` if they try to view matches or respond

Set the date to more than 90 days ago and everything resumes.

A donor can also clear the date or switch off **I am currently available to donate** at any time.

---

## 11. Closing a request

As the hospital, use **Mark fulfilled** or **Cancel** on the request card.

✔ The status changes and the buttons disappear. Only open or matched requests can be closed; a second close attempt returns `409`.

---

## 12. Searching the donor directory

Any signed-in account can use **Find a donor**:

- **Blood group needed** is required — it is the recipient group, and the search applies compatibility rules
- **City or area** matches exactly (case-insensitive)
- **Latitude / Longitude** plus **Radius** adds distance matching; search works on `city match OR distance ≤ radius`

✔ Above the results:

> Compatible donor groups for A+: A-, O-, A+, O+. Phone numbers are never shown.

Each result shows name, blood group, city, distance when known, and which alert channels the donor accepts.

---

## Quick checklist for a demo

- [ ] Admin created and signed in
- [ ] Hospital registered → `pending` banner visible, request form hidden
- [ ] Request while pending → refused (403)
- [ ] Admin approves with a note
- [ ] Hospital banner turns green, request form appears
- [ ] Two compatible donors + one incompatible donor registered
- [ ] Request created → matching count excludes the incompatible donor
- [ ] Alerts dispatched → `skipped` for a non-consenting channel
- [ ] Donor sees the match with a distance, consents
- [ ] Hospital sees the phone number, status `matched`
- [ ] Cooldown date set → donor excluded and blocked
- [ ] Request marked fulfilled
- [ ] Donor search never shows a phone number

---

## Reset the demo

```bash
# stop the server, then
rm -f data/blood_match.db
python3 server.py create-admin --email admin@example.com --password "a-long-admin-password"
python3 server.py
```

`data/` is git-ignored, so the database never leaves your machine.

# Contributing to BloodLink

Thanks for wanting to help. BloodLink coordinates real blood donations, so correctness and privacy matter more than feature count.

---

## Ground rules

1. **No third-party Python packages.** The project depends only on the standard library. This keeps the container small and the code auditable. Open an issue before proposing a dependency.
2. **Never expose a donor phone number** in any response except `GET /api/requests/{id}` to the request's own hospital, after that donor consented.
3. **Never trigger an alert without explicit opt-in** for that channel.
4. **Validate on the server.** Hiding a form field is not access control.
5. **Keep the disclaimer intact** — BloodLink helps people connect; it is not a medical service.

---

## Setting up

```bash
git clone https://github.com/SENKULOKESH123/Find-Verified-Blood-Donor.git
cd Find-Verified-Blood-Donor

# tests (uses a temporary database, never sends SMS or places calls)
python3 -m unittest discover -s tests -v

# run it
python3 server.py create-admin --email admin@example.com --password "a-long-admin-password"
python3 server.py
```

Requires Python 3.10+. Node.js is only needed for the JavaScript syntax check that CI runs.

---

## Layout

```
server.py                 the whole API: routing, auth, matching, Twilio, IVR webhooks
app/index.html            single-page front end
app/app.js                client logic: auth, role panels, search, requests, alerts
app/styles.css            styling layered on Bootstrap 5
tests/test_server.py      the test suite
docs/                     architecture, API reference, data model, workflow, security, deployment
postman/                  ready-to-import API collection
.github/workflows/ci.yml  CI pipeline
```

Everything the server does lives in `server.py` on purpose. Keep it that way unless there is a strong reason to split it.

---

## Making a change

1. Open an issue describing the problem, or pick an existing one.
2. Branch: `git checkout -b feature/short-description` or `fix/short-description`.
3. Write the test first if it is a bug fix.
4. Update the docs in `docs/` — an API change that is not in `docs/api.md` is not finished.
5. Add a `CHANGELOG.md` entry under *Unreleased*.
6. Make sure the suite is green and the syntax checks pass.

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile server.py tests/test_server.py
node --check app/app.js
docker build -t bloodlink .
```

7. Commit with a conventional message and open a pull request.

---

## Commit style

```
feat: add distance filter to donor search
fix: reject responses inside the 90-day cooldown
docs: document the IVR webhook flow
test: cover hospital rejection path
refactor: extract matching engine into match_donors()
```

Present tense, imperative mood, one logical change per commit.

---

## What a good pull request looks like

- A short description of the problem and the change.
- The test that proves it, for a bug fix.
- Any API change shown as a before/after request and response.
- Notes on privacy impact: does this touch phone numbers, consent, or alerts?
- `CHANGELOG.md` updated.

---

## Where help is most useful

| Area | Ideas |
| --- | --- |
| Tests | Rate limiting, session expiry, concurrent alert dispatch |
| Accessibility | The front end uses real form labels and `aria-live`; audit with a screen reader |
| Documentation | Diagrams, a demo script, translations |
| Privacy | Review `docs/security-privacy.md` against the code and correct anything the code does not do |
| Operations | A background worker so `/api/alerts/send` does not block on Twilio |
| Product | Document upload for hospital verification instead of a free-text note |

---

## Reporting a security issue

Do not open a public issue for a vulnerability that could expose donor contact details. Email **lokeshsenku@gmail.com** with the details and allow time for a fix before disclosing.

---

## Code of conduct

Be respectful and constructive. This project is used to coordinate help for people in medical emergencies.

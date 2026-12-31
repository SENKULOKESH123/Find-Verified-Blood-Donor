# Deployment

BloodLink ships as a single Python process plus a SQLite file. That makes it easy to deploy almost anywhere — but read the persistence and HTTPS notes before pointing real users at it.

---

## 0. Prerequisites

| Requirement | Notes |
| --- | --- |
| Python 3.10+ | No third-party Python packages |
| An administrator account | Create it once, before anyone can approve hospitals |
| Twilio account | Optional. Without it, alerts are recorded as `not_configured` |
| HTTPS origin | Required for production; `PUBLIC_BASE_URL` is required for IVR |

---

## 1. Local development

```bash
git clone https://github.com/SENKULOKESH123/Find-Verified-Blood-Donor.git
cd Find-Verified-Blood-Donor

# create the platform administrator (one time)
python3 server.py create-admin --email admin@example.com --password "a-long-admin-password"

# start
python3 server.py
```

Open <http://127.0.0.1:8000>.

The database is created automatically at `data/blood_match.db`.

**Environment variables**

| Variable | Default | Purpose |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | bind address; use `0.0.0.0` inside a container |
| `PORT` | `8000` | bind port |
| `APP_DB_PATH` | `data/blood_match.db` | SQLite file location |
| `SESSION_COOKIE_SECURE` | `false` | set `true` behind HTTPS |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | unset | optional admin bootstrap on start-up |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | unset | enables SMS |
| `PUBLIC_BASE_URL` | unset | public HTTPS origin; **required for IVR** |

---

## 2. Testing IVR locally with a tunnel

Twilio must be able to reach your machine to fetch the TwiML.

```bash
# terminal 1
python3 server.py

# terminal 2
ngrok http 8000
# copy the https://…ngrok-free.app URL

# terminal 3
export TWILIO_ACCOUNT_SID="…"
export TWILIO_AUTH_TOKEN="…"
export TWILIO_FROM_NUMBER="+15550000000"
export PUBLIC_BASE_URL="https://…ngrok-free.app"
python3 server.py          # restart so the env vars are picked up
```

Then from a verified hospital account, create a request and press **Send SMS + IVR alerts**. Twilio calls the donor, fetches `<Gather>` from `/ivr/voice`, and posts `Digits` back to `/ivr/gather`.

If the twilio console logs `403`, the signature did not match — check `TWILIO_AUTH_TOKEN` and confirm the tunnel URL is exactly `PUBLIC_BASE_URL` (no trailing slash, no path rewriting).

---

## 3. Docker

```bash
docker build -t bloodlink .

docker run --rm -p 8000:8000 \
  -v bloodlink-data:/app/data \
  -e SESSION_COOKIE_SECURE=true \
  -e ADMIN_EMAIL=admin@example.com \
  -e ADMIN_PASSWORD=a-long-admin-password \
  bloodlink
```

The image:

- is based on `python:3.12-slim`
- runs as a non-root user (`bloodlink`, uid 10001)
- defaults `HOST=0.0.0.0`, `APP_DB_PATH=/app/data/blood_match.db`, `SESSION_COOKIE_SECURE=true`
- declares `VOLUME ["/app/data"]` — **you must attach a persistent volume or the database is lost on redeploy**

To create the admin inside a running container instead of via env vars:

```bash
docker exec -it <container> python server.py create-admin \
  --email admin@example.com --password "a-long-admin-password"
```

---

## 4. Railway (recommended hosting path)

The container is ready for Railway with a persistent volume.

1. Create a project from the GitHub repository; Railway detects the `Dockerfile`.
2. **Add a volume** mounted at `/app/data`. Without it, every deploy resets the database.
3. Add these variables under *Variables* (use *Reference* / secret values):

   | Variable | Value |
   | --- | --- |
   | `SESSION_COOKIE_SECURE` | `true` |
   | `ADMIN_EMAIL` | your admin email |
   | `ADMIN_PASSWORD` | a long admin password |
   | `PUBLIC_BASE_URL` | `https://<your-service>.up.railway.app` |
   | `TWILIO_ACCOUNT_SID` | from Twilio console |
   | `TWILIO_AUTH_TOKEN` | from Twilio console |
   | `TWILIO_FROM_NUMBER` | your Twilio number, E.164 |

4. Deploy. `PORT` is provided by the platform.
5. Open the service URL, sign in as the admin, and approve the first hospital registration.
6. In the Twilio console, confirm the number can make calls and send SMS to your region.

> A deployment workflow is not enabled in `.github/workflows` by default — CI only runs tests. Add a deploy job once the host and its token (`RAILWAY_TOKEN`) are chosen.

---

## 5. Any other container host

The same image works on Fly.io, Render, a VPS with Docker, or Kubernetes. The only requirements:

1. Port `8000` (or `$PORT`) reachable.
2. A persistent volume at `/app/data`.
3. `PUBLIC_BASE_URL` set to the public HTTPS origin.
4. `SESSION_COOKIE_SECURE=true`.

For a VPS without a container, run it behind nginx or Caddy, and use a systemd unit:

```ini
[Unit]
Description=BloodLink
After=network.target

[Service]
WorkingDirectory=/opt/bloodlink
Environment=HOST=127.0.0.1
Environment=PORT=8000
Environment=APP_DB_PATH=/var/lib/bloodlink/blood_match.db
Environment=SESSION_COOKIE_SECURE=true
Environment=PUBLIC_BASE_URL=https://bloodlink.example.com
ExecStart=/usr/bin/python3 /opt/bloodlink/server.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

---

## 6. Post-deploy checklist

- [ ] `/api/health` returns `{"status":"ok"}`
- [ ] The site loads and Bootstrap styling renders
- [ ] Admin can sign in and sees the verification queue
- [ ] A test hospital registers and appears as `pending`
- [ ] The test hospital is **blocked** from creating a request (403) while pending
- [ ] Admin approves it; the hospital can then create a request
- [ ] A donor registers, appears in search **without a phone number in the response**
- [ ] Creating a request reports the expected number of matched donors
- [ ] `Send SMS + IVR alerts` reports `sent` when Twilio is configured
- [ ] The donor presses 1 on the call and the hospital sees their phone number
- [ ] A donor inside the 90-day cooldown is excluded from matching
- [ ] The data volume survives a redeploy
- [ ] Logs contain no phone numbers or session tokens

---

## 7. Backup and restore

SQLite is a single file, so backup is a copy — but copy it consistently.

```bash
# consistent snapshot while the server is running
sqlite3 /path/to/blood_match.db ".backup '/backups/blood_match-$(date +%F).db'"

# restore
docker compose down
cp /backups/blood_match-2026-12-31.db /path/to/blood_match.db
docker compose up -d
```

Retention of donor data is your responsibility; see `docs/security-privacy.md`.

---

## 8. Upgrading from BloodLink v1

**v2.1.0 is schema version 3, and the upgrade from v2 is automatic** — the `blood_stock` table is additive (`CREATE TABLE IF NOT EXISTS`), so a running v2 instance simply gains stock tracking on restart with no data migration.

A **v1** database is still refused:

```
RuntimeError: The database at …/data/blood_match.db was created with an older
BloodLink schema. Back it up, remove the file, then start the server again.
```

That is deliberate: v1 roles (`donor` / `recipient` / `both`) have no equivalent in v2, and silently discarding the data would be worse than stopping.

Steps:

1. Back up `blood_match.db`.
2. Remove (or move) the file.
3. Start the server — a fresh v2 schema is created.
4. Create the administrator.
5. If you need the old donor records, import them with a script that inserts into `users` (role `donor`) and `donors` with the new columns defaulted.

---

## 9. Scaling notes (not needed at prototype scale)

- `ThreadingHTTPServer` handles one thread per connection. Behind a reverse proxy with modest traffic this is fine.
- SQLite serialises writes; if the write rate becomes a problem, the connection helpers in `server.py` are the only place to change to move to Postgres.
- Alert dispatch is synchronous. If Twilio latency becomes visible to users, move `/api/alerts/send` onto a background worker — the `alert_outcomes` rows already give you the job state.

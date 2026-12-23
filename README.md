# BloodLink — Blood Donation & Emergency Matching

A responsive blood donor directory and request tracker. It includes a Python REST API, SQLite storage, donor registration, private donor search, request tracking, and optional SMS alerts through Twilio.

## Run locally

Requires Python 3.10+ and no third-party Python packages.

```bash
python3 server.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The database is created at `data/blood_match.db`. Set `HOST`, `PORT`, or `APP_DB_PATH` to change the server binding or data location.

Bootstrap 5.3 is loaded from jsDelivr. The page itself is served locally; an internet connection is needed to load Bootstrap's stylesheet. If a deployment must be fully offline, vendor the Bootstrap distribution locally and update the link in `app/index.html` and the content security policy in `server.py`.

## SMS configuration

SMS is disabled until all three Twilio environment variables are set:

```sh
export TWILIO_ACCOUNT_SID="your-account-sid"
export TWILIO_AUTH_TOKEN="your-auth-token"
export TWILIO_FROM_NUMBER="+15550000000"
python3 server.py
```

Do not commit real credentials. Only donors who explicitly opted in are notified. Requests are saved even when Twilio is not configured or delivery fails; the API records and reports each notification outcome. SMS contains only the blood group, urgency, requested units, and city. Do not put patient names, phone numbers, or sensitive medical details in request notes.

Set `SESSION_COOKIE_SECURE=true` behind HTTPS in production. The default is `false` for local HTTP development. Back up the SQLite database securely and use HTTPS, a managed secret store, and a production-grade database before handling real donor or patient data.

## API

All API request bodies are JSON. Account endpoints set an HTTP-only, SameSite=Strict session cookie; donor search and request data require an authenticated session.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Basic liveness check |
| `POST` | `/api/register` | Register recipient, donor, or both |
| `POST` | `/api/login` | Sign in |
| `POST` | `/api/logout` | Revoke current session |
| `GET` | `/api/me` | Current account |
| `GET` | `/api/donors?blood_group=O%2B&city=Chennai` | Search available donor profiles |
| `PATCH` | `/api/donors/me` | Update own donor profile, availability, or SMS consent |
| `GET` | `/api/matches` | View open requests matching an available donor's profile |
| `POST` | `/api/requests/{id}/respond` | Share donor contact details with the request owner |
| `POST` | `/api/requests` | Create request and alert matching opted-in donors |
| `GET` | `/api/requests` | List current user's requests |
| `GET` | `/api/requests/{id}` | View own request and notification outcomes |
| `PATCH` | `/api/requests/{id}` | Mark an open request fulfilled or cancelled |

Donor search intentionally never returns phone numbers. Donor contact details are shared with a requester only after the donor chooses “I can help” and confirms sharing. This MVP does not independently verify identity, blood group, donor eligibility, or medical need; profiles should not be treated as verified clinical information. Confirm eligibility and coordinate donation with a licensed medical provider.

## Container and CI

Build and run the container with a persistent data volume:

```bash
docker build -t bloodlink .
docker run --rm -p 8000:8000 -v bloodlink-data:/app/data \
  -e SESSION_COOKIE_SECURE=true bloodlink
```

GitHub Actions runs the unit/integration suite and checks Python/JavaScript syntax on pushes and pull requests. The container is ready for a container host such as Railway. Add the Twilio values through the host's secret settings; configure a persistent volume at `/app/data`. A deployment workflow is not enabled until a hosting account and deployment credentials are selected.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The test suite uses a temporary SQLite database and does not send SMS.

## Production checklist

- Deploy behind HTTPS and set `SESSION_COOKIE_SECURE=true`.
- Move to a managed database with encrypted backups and a retention policy.
- Configure and rotate Twilio credentials through the hosting provider's secret manager.
- Add verified contact flows, abuse/rate limiting, audit controls, monitoring, and an authorized operator workflow before using real donor data.
- Configure a deployment workflow for the chosen host after its account and secrets are available.

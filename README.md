# Undo

Undo gets back money sent to the wrong UPI number or UPI ID. It runs inside a payment app (the **partner**, such as Paytm or a bank). The user describes the mistake in one sentence. Undo finds the slip in their payments and proposes a plan: a UPI collect request asking the recipient to return the money, a UPI dispute, a reminder, and an escalation to the recipient's bank. If that fails too, it drafts an RBI Ombudsman complaint and a legal notice for the user to send. **Nothing happens until the user taps approve.**

- `docs/partner-api.md`: the integration contract for payment apps.
- Built for the Paytm Build for India AI Hackathon (Track 3: Autonomous AI Teammates); the sandbox payment app powers the live demo.

## Run it locally (sandbox)

You need Python 3.11+ and Node 20+. The sandbox includes a simulated payment app, so nothing external is needed.

```bash
# 1. Web app
cd frontend
npm install
npm run build

# 2. API (serves the web app too)
cd ../backend
python -m venv .venv
source .venv/bin/activate            # Windows Git Bash: source .venv/Scripts/activate
pip install -r requirements.txt
UNDO_SANDBOX=1 UNDO_FOLLOWUP_SECONDS=60 python -m uvicorn undo.app:app --port 8000
```

- **http://localhost:8000/demo** is the presenter view: the user's phone, the recipient's phone, push notifications and the audit log, side by side.
- **http://localhost:8000/ops** is the ops console for the partner's support staff: case queue, needs-attention list, notes, retries, closing cases, fraud reports and webhook redelivery. On a sandbox server you can sign in as an admin or an agent.
- **http://localhost:8000/** is the user's screen on its own. On a sandbox server you can open it as Priya. On a phone on the same Wi-Fi, use `http://<laptop-ip>:8000/`. It's installable as an app.

The demo data is a ₹5,000 rent payment to `98xxxx4512`, whose last two digits are swapped from the landlord's `98xxxx4521`.

## How it fits together

```
partner app ──(signed user token)──▶ Undo web app ──▶ Undo API ──▶ case engine
                                                          │            │
              partner servers ◀──(signed calls)── partner adapter ◀────┘  (only after approval)
              partner servers ──(signed events)──▶ /v1/events
              partner servers ◀──(signed webhooks)── worker (timers + webhook outbox)
```

| Part | Where |
| --- | --- |
| Slip finder: plain code, never the model | `backend/undo/slip.py` |
| Agent (LangGraph): understand, find, explain, hand off fraud | `backend/undo/agent.py` |
| Language model: offline templates or Amazon Bedrock; any digit it writes is rejected | `backend/undo/llm.py` |
| Case engine: approvals, actions, follow-ups, closing | `backend/undo/engine.py` |
| Partner contract, HTTP adapter, sandbox payment app | `backend/undo/partners/` |
| Durable timers and the signed webhook outbox | `backend/undo/runtime.py`, `backend/undo/worker.py` |
| Database tables and migrations | `backend/undo/models.py`, `backend/migrations/` |
| Ops console backend: queue, notes, retries, closing, fraud, webhooks | `backend/undo/ops.py` |
| API (users, partner servers, staff, sandbox) | `backend/undo/app.py` |
| Web app (React + TypeScript, PWA) | `frontend/src/` |

## Guarantees, enforced in code

- **Approval first.** An action runs only for an *approved* proposal, and each proposal can be approved once.
- **No figures from the model.** Amounts and handles come from the partner's records. The model writes with placeholders, and any digit it types is thrown away.
- **Exactly-once side effects.** Every partner call carries an idempotency key. Timers are claimed atomically. Partner events are de-duplicated by ID.
- **Survives restarts and outages.** Timers and webhooks live in the database. Failed actions retry with backoff, then escalate to the partner's support team (`case.needs_attention`).
- **Append-only audit log.** Database triggers on Postgres and SQLite refuse edits and deletes.
- **Tenancy.** Partners only see their own cases. Users only see their own.
- **Fraud goes to a human.** "I was scammed" or "shared my OTP" opens no case. The user gets 1930 and cybercrime.gov.in; the partner gets a `user.fraud_reported` webhook and a fraud report in the ops console.
- **Staff can't move money.** Support staff can add notes, retry and close cases, but only the user can approve an action.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `UNDO_DATABASE_URL` | `sqlite:///undo.db` | Production: `postgresql+psycopg://user:pass@host:5432/undo` |
| `UNDO_DB_HOST` / `_PORT` / `_NAME` / `_USER` / `_PASSWORD` | | Used when `UNDO_DATABASE_URL` is empty: builds a Postgres URL with TLS required. ECS injects these from the RDS secret. |
| `UNDO_SANDBOX` | `0` | `1` enables the simulated payment app and `/sandbox/*` routes. **Never in production.** |
| `UNDO_SANDBOX_URL` | | For a separate worker on a sandbox deployment: the API's `/sandbox/partner` URL. The sandbox bank lives in the API process, so the worker runs with `UNDO_SANDBOX=0` and calls it over signed HTTP. |
| `UNDO_SECRET_STORE` / `UNDO_SECRET_PREFIX` | `db` / `undo/partner/` | `aws` keeps each partner's secrets in Secrets Manager, one secret per partner, and none on the partner row. `python -m undo.admin migrate-secrets` moves existing ones. |
| `UNDO_LLM` / `UNDO_BEDROCK_MODEL_ID` | `offline` | `bedrock` to use Amazon Bedrock |
| `UNDO_FOLLOWUP_SECONDS` | `86400` | Wait before the reminder and escalation offer |
| `UNDO_ESCALATION_WAIT_SECONDS` | `604800` | Wait for the recipient's bank before offering the Ombudsman complaint and legal notice |
| `UNDO_LOOKBACK_DAYS` | `7` | How far back to look for the wrong payment |
| `UNDO_INLINE_WORKER` | `1` | Run timers and webhooks inside the API. Set `0` and run `python -m undo.worker` separately when you scale out. |
| `UNDO_CORS_ORIGINS` | `*` | Lock this to your web app's origin in production |
| `UNDO_MAX_USER_TOKEN_SECONDS` | `3600` | Longest user-token lifetime accepted |

## Onboard a partner

```bash
cd backend
alembic upgrade head                                   # create or upgrade the database
python -m undo.admin create-partner --name "Acme Pay" \
  --base-url https://psp.example.com/undo-api --webhook-url https://psp.example.com/hooks/undo
```

This prints the partner's ID and secrets once. The partner then implements `docs/partner-api.md`.

## Tests

```bash
cd backend && python -m pytest -q
```

50 tests on SQLite, 85 with Postgres: units, every case flow, the ops console (staff roles, retries, closing, fraud reports, webhook redelivery), tenancy, tokens, signatures, idempotency, partner outages and retries, stuck-timer recovery, signed webhooks, partner secrets in Secrets Manager, a separate worker on the sandbox, and the HTTP partner contract end to end. They run on SQLite, and on Postgres too if one is reachable at `UNDO_TEST_PG`:

```bash
docker run -d --name undo-test-pg -e POSTGRES_USER=undo -e POSTGRES_PASSWORD=undo -p 127.0.0.1:55432:5432 postgres:17-alpine
UNDO_TEST_PG='postgresql+psycopg://undo:undo@127.0.0.1:55432/postgres?sslmode=disable' python -m pytest -q
```

The URL must keep its `?query`: the tests swap the database name by matching `/postgres?`.

## Container

`Dockerfile` builds one image: the web app plus the API on port 8080. With no command it applies migrations and starts the API. `worker` starts the background worker. Any other command runs as given, for example `python -m undo.admin list-partners`.

## Deploy to AWS

`infra/` is an AWS CDK app (TypeScript) with one stack in Mumbai: CloudFront for HTTPS, a load balancer, one small Fargate task each for the API and the worker, RDS Postgres, Secrets Manager, eight CloudWatch alarms and a monthly budget alert. There is no NAT gateway. It costs about $73 a month, or $0.10 an hour, before tax.

This stack runs the sandbox (`UNDO_SANDBOX=1`), so it must only ever hold synthetic data. A real partner needs a separate deployment with the sandbox off.

You need Docker running and AWS credentials (`aws login`).

```bash
cd infra
npm install
echo '{"alertEmail": "you@example.com"}' > cdk.context.json   # gitignored: alarms and the budget alert go here
npm test                # no AWS needed
npm run bootstrap       # once per account and region
npm run deploy          # prints SiteUrl; confirm the AWS email to receive alarms
npm run destroy         # deletes everything, including the database, with no final snapshot
```

The site asks for a shared password: the user is `undo`, and the password is in `infra/.demo-password` (gitignored, made on first synth). The PWA files, signed-in API calls and the worker's signed sandbox calls don't need it.

The sandbox bank is held in the API's memory. A redeploy or restart empties it while cases stay in Postgres, so press **Reset demo** on `/demo` afterwards. Reset cancels Priya's open cases and files all of Priya's cases under `priya (reset)`: the app starts empty, and the ops console and audit log keep them.

The budget alert covers the whole AWS account and only sends an email. It doesn't stop any spending. At this stack's cost, a $20 limit is reached around day 8.

To run an admin command, start a one-off ECS task from the API task definition with the command as an override, for example `python -m undo.admin list-partners`.

## What's next

- Deploy the AWS stack and test PWA install behind the shared password.
- Data retention: purge closed cases after the partner's retention period.

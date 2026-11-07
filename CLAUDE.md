# Undo — notes for Claude Code

Undo is an AI agent that helps people get back money they sent by UPI to the wrong number or UPI ID.
It is built for the Paytm Build for India AI Hackathon (Chennai, Track 3: Autonomous AI Teammates),
and as a real product that payment apps and banks embed: a partner build, shipped as a PWA, hosted on AWS.
There is one project; the demo is the real product running against a sandbox partner. Pre-hackathon
building is approved by the organisers.

## Rules the code relies on

- **Only the user approves actions that move money or speak for them.** The agent proposes;
  `Engine.decide` executes only after the user taps approve. Support staff (ops console) can view,
  note, retry, close (admin) and redeliver webhooks, but never approve.
- **The model never writes a figure.** LLM output uses placeholders (`{AMOUNT}`, `{WRONG_HANDLE}`…)
  filled by `llm.fill`; any digit in model output falls back to a template. Documents are pure templates.
- **Recovery needs the recipient's consent.** Undo asks (collect request), files a UPI dispute,
  reminds, escalates to the recipient's bank, then drafts an RBI Ombudsman complaint and a
  Section 72 legal notice for the user to send themselves. Undo never files or sends those.
- **Fraud is not a slip.** Scam messages open a `FraudReport`, fire `user.fraud_reported` and point
  the user to 1930 / cybercrime.gov.in.
- Every partner call carries an idempotency key; partner requests and webhooks are HMAC-signed.
- The audit log is append-only (DB triggers on Postgres and SQLite). Don't add code that updates it.
- No regional languages in the product UI. Times are shown in IST (fixed +05:30 offset, no zoneinfo:
  Windows has no tz database).

## Layout

```
backend/undo/
  engine.py      case state machine, decide/execute, timers, partner events, view()
  agent.py       LangGraph: understand -> find | fraud | off_topic -> explain | not_found
  llm.py         offline templates or Amazon Bedrock; fill(); IST helpers
  documents.py   Ombudsman complaint + legal notice drafts (RB-IOS 2026 filing window)
  slip.py money.py security.py config.py models.py ops.py runtime.py worker.py admin.py
  partner_secrets.py  partner secrets: DB columns (dev, tests) or Secrets Manager (UNDO_SECRET_STORE=aws)
  partners/      base.py (PartnerAdapter protocol), http.py (real partners), sandbox.py (SandboxBank)
  app.py         FastAPI: /v1/me/* (user JWT), /v1/cases + /v1/events (partner key), /v1/ops/* (staff JWT),
                 /sandbox/* (only with UNDO_SANDBOX=1); serves frontend/dist
backend/migrations/  Alembic (initial, ops console, case documents)
backend/tests/       pytest; runs on SQLite, plus Postgres when reachable
frontend/src/        React 19 + TS + Vite PWA: UserApp, Demo, Recipient, Ops, api.ts
frontend/src/mock/   in-page API (server.ts, documents.ts) for the single-file phone preview
docs/partner-api.md  the partner contract — update it whenever events, webhooks or endpoints change
infra/               AWS CDK (TypeScript): one stack, lib/undo-stack.ts; demo password in lib/demo-password.ts
```

## Case states

`awaiting_approval -> return_requested -> awaiting_escalation_approval -> escalated
-> awaiting_next_steps_approval -> documents_ready`; any open state -> `resolved` | `cancelled`.
Proposal kinds: `recover`, `escalate`, `documents`. Timers: `execute:<kind>`, `followup`
(UNDO_FOLLOWUP_SECONDS, default 1 day), `escalation_followup` (UNDO_ESCALATION_WAIT_SECONDS, default 7 days).

## Commands

```bash
# backend (Windows Git Bash: source .venv/Scripts/activate)
cd backend && python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python -m pytest -q                        # 50 tests; 85 with Postgres, if UNDO_TEST_PG is reachable (see README)
UNDO_SANDBOX=1 UNDO_FOLLOWUP_SECONDS=60 python -m uvicorn undo.app:app --port 8000
alembic upgrade head                       # production schema; dev/tests create tables directly
python -m undo.admin create-partner ...    # see README

# frontend
cd frontend && npm install
npm run dev            # Vite on 5173, proxies /v1 /sandbox /api to :8000
npm run build          # -> frontend/dist, served by the backend
npm run build:preview  # -> dist-preview/preview.html, single file with the mock API

# infra (needs Docker and AWS credentials to deploy; npm test needs neither)
cd infra && npm install
npm test
npm run deploy         # needs infra/cdk.context.json with alertEmail (gitignored)
npm run destroy        # everything, including the database, with no final snapshot
```

Local URLs: `/` user app, `/demo` demo with the workflow panel, `/ops` ops console,
`/recipient/<collect_id>` the recipient's phone.

## Conventions

- Migrations: autogenerate, then replace `undo.models.TZDateTime(timezone=True)` with
  `sa.DateTime(timezone=True)`. New NOT NULL columns need a `server_default`.
- Proposal.kind is `String(16)`; keep new kinds short.
- When engine behaviour changes, mirror it in `frontend/src/mock/server.ts` so the phone preview matches.
- Run the tests on both SQLite and Postgres before committing.
- User-facing copy: plain, short sentences.
- The sandbox bank lives in the API process. A separate worker runs with `UNDO_SANDBOX=0` and reaches it
  through `UNDO_SANDBOX_URL`. Read partner secrets through the store (`store.get(partner)`), never the columns.
- `infra/` keeps TypeScript on 5.x: ts-jest doesn't support 7 yet.

## Status

Done: backend platform, PWA, ops console, phone preview, post-escalation documents, Phase 4 app changes
and the CDK stack in `infra/` (synthesised and tested, not yet deployed).
Next: deploy, verify a full case on the live URL, test PWA install on a real phone behind the shared password,
and rehearse teardown. If the password breaks install, drop it and hide the sandbox admin sign-in button.
The stack is a sandbox deployment for synthetic data only; a real partner needs its own with the sandbox off.
App Runner is closed to new customers (since 30 April 2026), so the stack uses ECS on Fargate.
Bedrock is one model option, not a requirement.

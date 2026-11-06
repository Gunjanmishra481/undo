# Undo for Paytm

Undo is an AI teammate that gets money back when you send it to the wrong UPI number. You describe the mistake in one sentence. Undo finds the payment, spots the slip (a digit off or two digits swapped, compared with a saved contact), and proposes a plan. It asks the recipient to return the money, files a UPI dispute, sends reminders and drafts the bank escalation. **Nothing is sent until you tap approve.**

Built for the Paytm Build for India AI Hackathon, Track 3: Autonomous AI Teammates.

## Run it on your laptop (5 minutes)

You need Python 3.11+ and Node 20+.

```bash
# 1. Backend
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. Web app (build once; the backend serves it)
cd ../frontend
npm install
npm run build

# 3. Start everything on one port
cd ../backend
UNDO_FOLLOWUP_SECONDS=60 UNDO_PUBLIC_URL=http://localhost:8000 uvicorn undo.api:app --port 8000
```

Open **http://localhost:8000**: the phone screen on the left, and on the right, what happens behind the scenes (workflow steps, the follow-up countdown and the audit log).

**Pages:** `/` presenter view · `/phone` the phone screen alone (open it on a real phone on the same Wi-Fi: `http://<laptop-ip>:8000/phone`) · `/r/<token>` the recipient's page (the "Open recipient screen" button opens it).

**While developing the UI**, run `npm run dev` in `frontend/` (port 5173, hot reload; `/api` calls go to :8000) with the backend running alongside.

## The demo, step by step

1. Tap the suggestion **“I sent ₹5,000 to the wrong number”** (or type it).
2. Undo shows the payment, with the swapped digits highlighted against the landlord's number. Tap **Yes, go ahead**.
3. Click **Open recipient screen** on the right; that tab is the recipient's phone. Leave it.
4. Watch the follow-up countdown, or click **Skip to follow-up**. A reminder goes out and an escalation draft appears, waiting for a tap.
5. On the recipient tab, tap **Return ₹5,000**. The case closes on the phone, and every step shows in the audit log.

**Reset demo** (right panel) wipes the data and re-seeds it, with the wrong payment made 12 minutes before the reset.

## Switches (environment variables)

| Variable | Default | What it does |
| --- | --- | --- |
| `UNDO_LLM` | `offline` | `offline` = rules and templates, no network. `bedrock` = Amazon Bedrock (needs `UNDO_BEDROCK_MODEL_ID`). |
| `UNDO_BEDROCK_MODEL_ID` | | A Bedrock model ID your account has access to. |
| `UNDO_WORKFLOW` | `local` | `local` = in-process timers. `stepfunctions` = AWS Step Functions (needs `UNDO_STATE_MACHINE_ARN`). |
| `UNDO_PAYMENTS` | `stub` | `stub` = simulated return link. `paytm` = Paytm Payment Gateway sandbox (needs `PAYTM_MID`, `PAYTM_MERCHANT_KEY`). |
| `PAYTM_BASE_URL` | `https://securestage.paytmpayments.com` | Paytm staging host. |
| `UNDO_FOLLOWUP_SECONDS` | `60` | How long before the "Day 2" follow-up. |
| `UNDO_PUBLIC_URL` | `http://localhost:5173` | Base URL used in the recipient link inside messages. |
| `UNDO_INTERNAL_SECRET` | `dev-secret` | Shared secret for the Step Functions bridge. **Change it on AWS.** |
| `UNDO_DB_PATH` | `undo.db` | SQLite file. |

## How the guardrails are enforced in code

- **The model never picks the payment.** `undo/slip_finder.py` finds it with plain code: a first-time payee one edit away from a saved contact.
- **The model never types a figure.** In `undo/llm.py`, models write with placeholders such as `{AMOUNT}`; code fills them in from the payment record. Any digit in model output is thrown away and the template is used instead.
- **Nothing runs without approval.** In `undo/engine.py`, `execute()` refuses unless an *approved* proposal of that kind exists. The agent (`undo/agent.py`) only reads and returns a proposal.
- **The audit log can't be edited.** SQLite triggers in `undo/db.py` reject every `UPDATE` and `DELETE` on `audit_events`.
- **On AWS**, the agent has no permission to move money. Only the case engine calls Step Functions, and the workflow pauses on a task token at each approval.

## Deploy the demo to AWS

The stack: the container runs on **ECS Express Mode**, the case workflow on **Step Functions**, a small **bridge Lambda** connects the two, and **Bedrock** serves the model. (App Runner stopped taking new customers on 30 April 2026; AWS recommends ECS Express Mode.)

Prerequisites: the AWS CLI v2, the SAM CLI, Docker, and Bedrock model access enabled in the console for the model you pick.

```bash
REGION=ap-south-1
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REPO=$ACCOUNT.dkr.ecr.$REGION.amazonaws.com/undo

# 1. Build and push the image
aws ecr create-repository --repository-name undo --region $REGION
aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin $ACCOUNT.dkr.ecr.$REGION.amazonaws.com
docker build --platform linux/amd64 -t $REPO:latest .
docker push $REPO:latest

# 2. Deploy the stack
cd infra
sam build
sam deploy --guided --capabilities CAPABILITY_IAM --region $REGION \
  --parameter-overrides ImageUri=$REPO:latest InternalSecret=<a-long-random-string> \
  BedrockModelId=<model-id-or-empty> FollowupSeconds=60
```

The stack output `AppUrl` is the demo URL. Open the Step Functions console during the demo to show the live execution graph.

Notes:
- The demo keeps its data in SQLite inside one container, so the stack pins it to one task. For production, move to RDS Postgres.
- In Step Functions mode the follow-up wait lives in the state machine, so the "Skip to follow-up" button is hidden. Set `FollowupSeconds` low for the demo instead.
- I couldn't deploy or build the image from the workspace this was written in (no AWS access, no Docker daemon). The template passes `cfn-lint`, and the Step Functions path is covered by tests with a fake AWS client. Do a full test deploy before the finale.

## Paytm sandbox

Set `UNDO_PAYMENTS=paytm`, `PAYTM_MID` and `PAYTM_MERCHANT_KEY` (staging keys from the Paytm dashboard). Undo creates a fixed-amount payment link with the Create Link API (`/link/create`) for the recipient to pay back. It checks for payment with the Fetch Transaction API (`/link/fetchTransaction`), each time the case is viewed.

Check in the sandbox: Paytm's docs don't list the `orderStatus` values, so `adapters/payments.py` treats `SUCCESS` or `TXN_SUCCESS` as paid. Confirm the real value with one test payment.

## What is real and what is simulated

| Part | In this build |
| --- | --- |
| Finding the slip, the case workflow, approvals, audit log | Real |
| Agent (LangGraph) | Real; offline rules by default, Bedrock when switched on |
| Return link | Simulated by default; real Paytm sandbox when switched on |
| UPI dispute | Simulated (`UDIR-…` reference). Real filing goes through Paytm's bank and NPCI's dispute system |
| Escalation to the bank | Drafted for real; "sending" is simulated |
| Payments history | Synthetic data for one user, Priya |

## Tests

```bash
cd backend && python -m pytest -q
```

20 tests cover the slip finder, the money formatting, the append-only audit log, the whole case (happy path, follow-up, decline, real timer), the HTTP API, and the Step Functions path.

## Layout

```
backend/undo/        API, case engine, agent, slip finder, adapters (payments, disputes)
backend/tests/       pytest suite
frontend/src/        React + TypeScript: phone app, presenter panel, recipient page
infra/               Step Functions definition, bridge Lambda, SAM template
Dockerfile           one image: web app + API on port 8080
```

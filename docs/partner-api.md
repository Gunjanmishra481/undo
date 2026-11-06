# Undo partner integration guide

This is the contract between Undo and a payment app (the **partner**, such as Paytm or a bank). The partner keeps the money, the user's history and the UPI rails. Undo finds the slip, runs the case and asks the user. It tells the partner to act only after the user approves.

There are four pieces:

| Piece | Direction | Auth |
| --- | --- | --- |
| [Opening Undo for a user](#1-opening-undo-for-a-user) | partner app → Undo web app | user token (JWT, HS256) |
| [Partner API](#2-the-partner-api-you-implement) | Undo → partner | HMAC signature + idempotency key |
| [Events](#3-events-you-send-to-undo) | partner → Undo | API key + HMAC signature |
| [Webhooks](#4-webhooks-undo-sends-you) | Undo → partner | HMAC signature |

You get five values at onboarding (`python -m undo.admin create-partner`), shown once:

- `partner_id`: identifies you, for example `ptn_3f9a1c2b4d5e`
- `api_key`: your servers use it to call Undo
- `user_token_secret`: you sign user tokens with it
- `adapter_secret`: signs Undo's calls to you and your events to Undo
- `webhook_secret`: you verify Undo's webhooks with it

## 1. Opening Undo for a user

When a signed-in user taps "Sent to the wrong person?" in your app, your **server** signs a short-lived token and your app opens the Undo web app in a webview:

```
https://undo.example.com/?token=<jwt>
```

The token is HS256-signed with `user_token_secret` and carries these claims:

| Claim | Value |
| --- | --- |
| `iss` | your `partner_id` |
| `sub` | your own user ID (stable, not a phone number) |
| `aud` | `"undo"` |
| `iat`, `exp` | issue and expiry times; at most 1 hour apart (15 minutes recommended) |

```python
import jwt, time
now = int(time.time())
token = jwt.encode({"iss": PARTNER_ID, "sub": user_id, "aud": "undo", "iat": now, "exp": now + 900},
                   USER_TOKEN_SECRET, algorithm="HS256")
```

Undo never sees passwords, PINs or full payment history. It reads only what a case needs, through the API below.

## 2. The partner API you implement

Undo calls these endpoints under your base URL (`--base-url`), for example `https://psp.example.com/undo-api`. Every request carries:

- `X-Undo-Timestamp`: Unix seconds
- `X-Undo-Signature`: hex HMAC-SHA256 of `"<timestamp>.<raw body>"` with `adapter_secret` (the body is empty for GET)
- `Idempotency-Key`: on every POST. The same key must return the same result and must never act twice.

Reject a request whose signature is wrong, or whose timestamp is more than 5 minutes off. Respond within 10 seconds. Undo retries failed calls with backoff, reusing the same idempotency key.

### GET `/undo/v1/users/{user}/payments?since=<ISO-8601>`

The user's outgoing UPI payments since that time, newest first.

```json
{"payments": [{"txn_id": "T8F2A91C", "paid_at": "2026-11-06T08:33:00+00:00", "amount_paise": 500000,
               "payee_handle": "9876544512", "payee_name": "KARTHIK S", "note": "Rent November"}]}
```

`payee_handle` is the UPI ID or mobile number paid. `payee_name` is the name the UPI network returned for it.

### GET `/undo/v1/users/{user}/payees`

The user's saved payees: their contacts or beneficiaries, with the label they gave.

```json
{"payees": [{"handle": "9876544521", "name": "RAMESH KUMAR", "label": "Landlord"}]}
```

### POST `/undo/v1/collect-requests`

Send a UPI collect request from the user to the recipient, asking for the money back.

```json
{"user": "u_123", "case_id": "UD-7KQ3MZP", "payee_handle": "9876544512", "amount_paise": 500000,
 "note": "Return of money sent by mistake (UD-7KQ3MZP)"}
```
→ `{"request_id": "CR9A1B2C3D4E", "status": "pending"}`

### POST `/undo/v1/collect-requests/{request_id}/remind`

Notify the recipient again about the open request. → `{}`

### GET `/undo/v1/collect-requests/{request_id}`

→ `{"status": "pending" | "paid" | "declined" | "expired"}`

### POST `/undo/v1/disputes`

Raise a UPI dispute ("credited to wrong beneficiary") through your bank.

```json
{"user": "u_123", "case_id": "UD-7KQ3MZP", "txn_id": "T8F2A91C", "amount_paise": 500000,
 "reason": "Credited to wrong beneficiary"}
```
→ `{"dispute_ref": "UDIR4F2A9B1C"}`

### POST `/undo/v1/disputes/{dispute_ref}/withdraw`

Withdraw the dispute after the money comes back: `{"reason": "money returned"}` → `{}`

### POST `/undo/v1/escalations`

Forward the user-approved letter to the recipient's bank through your grievance channel.

```json
{"user": "u_123", "case_id": "UD-7KQ3MZP", "dispute_ref": "UDIR4F2A9B1C", "letter": "To: Beneficiary bank..."}
```
→ `{"escalation_ref": "ESC1A2B3C4D"}`

### POST `/undo/v1/notifications`

Show the user a push notification in your app.

```json
{"user": "u_123", "case_id": "UD-7KQ3MZP", "title": "Your OK is needed", "body": "The recipient hasn’t returned ₹5,000..."}
```
→ `{}`

## 3. Events you send to Undo

When something changes on your side, POST it to Undo:

```
POST https://undo.example.com/v1/events
Authorization: Bearer <api_key>
X-Undo-Timestamp / X-Undo-Signature   (same scheme as above, with adapter_secret)

{"id": "evt_unique_123", "type": "collect_request.paid", "data": {"request_id": "CR9A1B2C3D4E"}}
```

| `type` | `data` | Effect |
| --- | --- | --- |
| `collect_request.paid` | `request_id` | Case resolved; dispute withdrawn; user notified |
| `collect_request.declined` | `request_id` | Escalation offered to the user at once |
| `collect_request.expired` | `request_id` | Same as declined |
| `dispute.updated` | `dispute_ref`, `status` | Logged. `"resolved_credited"` resolves the case. `"rejected"` (closed without a refund) offers next steps if the case is escalated |
| `escalation.updated` | `escalation_ref`, `status`, optional `reason` | `"reversed"` resolves the case. `"refused"` (the recipient's bank couldn't recover it) offers next steps at once. Anything else is logged |

If the recipient's bank sends nothing within `UNDO_ESCALATION_WAIT_SECONDS` (default 7 days), Undo offers next steps anyway.

Each `id` is applied once. Resending the same event returns `{"result": "duplicate"}`, so you can retry safely.

## 4. Webhooks Undo sends you

If you set a `webhook_url`, Undo POSTs case changes to it, signed with `webhook_secret` (same `X-Undo-Timestamp` / `X-Undo-Signature` scheme):

```json
{"id": "whd_9c1e...", "type": "case.action_required", "created_at": "...",
 "data": {"case_id": "UD-7KQ3MZP", "state": "awaiting_escalation_approval", "user_id": "u_123",
          "amount_paise": 500000, "txn_id": "T8F2A91C"}}
```

| `type` | When |
| --- | --- |
| `case.opened` | Undo found the slip and is waiting for the user's approval |
| `case.updated` | An approved action ran |
| `case.action_required` | The user's approval is needed again (escalation, or preparing next-step documents) |
| `case.documents_ready` | The user approved, and their drafts are ready in the Undo screen |
| `case.resolved` | The money came back |
| `case.cancelled` | The user declined |
| `case.needs_attention` | An action kept failing after retries; your support team should look |
| `user.fraud_reported` | The user described fraud, not a typo; route it to your fraud team now |

Return any 2xx to acknowledge. Undo retries failures with backoff, for up to 10 attempts. Use `id` to drop duplicates.

### Next steps after an escalation

When the escalation doesn't bring the money back, Undo offers to prepare two drafts. Once the user approves, they're filled in from the case and its audit trail:

- **A complaint to the RBI Ombudsman** under the Reserve Bank – Integrated Ombudsman Scheme, 2026. It includes the transaction, every step taken with its date and reference, the relief sought and the filing window: the user can file once their bank rejects the complaint or doesn't reply within 30 days, and must file within 90 days of the later of that 30-day mark and the bank's last reply. It notes that complaints filed through an advocate are not accepted, and points to https://cms.rbi.org.in.
- **A legal notice to the recipient** under Section 72 of the Indian Contract Act, 1872, which requires money paid by mistake to be repaid. It asks for repayment within 15 days and advises having a lawyer review it before sending.

Fields Undo doesn't know (the user's name and address, the recipient's postal address) are left as `[brackets]`. Undo never files or sends either document. The user downloads them from `GET /v1/me/cases/{id}/documents/{doc_id}` (plain text) or copies them in the Undo screen. The case stays open in `documents_ready`, so the money can still come back.

## 5. Your server calling Undo (optional)

With `Authorization: Bearer <api_key>`:

- `POST /v1/cases` with `{"user_id": "...", "message": "..."}`: open a case on a user's behalf. Send `Idempotency-Key` to make retries safe.
- `GET /v1/cases?user_id=...` and `GET /v1/cases/{id}`: read cases, for example for your support tools.

## 6. The ops console for your support staff

Your support portal opens `https://undo.example.com/ops?token=<staff-jwt>`, where the staff token is HS256-signed with `user_token_secret`:

| Claim | Value |
| --- | --- |
| `iss` | your `partner_id` |
| `sub` | the staff member's ID or email (it's recorded on every note and action) |
| `aud` | `"undo-ops"` (user tokens are rejected here, and staff tokens on user routes) |
| `role` | `"agent"`: read, add notes, retry failed actions, handle fraud reports and webhooks. `"admin"`: everything an agent can do, plus closing cases. |
| `iat`, `exp` | at most 12 hours apart |

Staff see only your own partner's cases. They can never approve a money action for a user.

## Guarantees

- **Nothing happens without the user's tap.** Undo calls collect requests, disputes and escalations, and prepares documents, only after the user approves that step in the Undo screen.
- **No figure comes from a model.** Amounts and handles come from your API; the language model only words the explanation.
- **Append-only audit log.** Every step is recorded with who did it, and the database refuses edits and deletes.
- **Data minimisation.** Undo stores one payment and one intended payee per case, plus the audit trail.

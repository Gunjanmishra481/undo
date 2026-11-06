"""Next-step documents, prepared when the recipient's bank can't get the money back.

Two drafts, filled from the case record and its audit trail:

* A complaint to the RBI Ombudsman (Reserve Bank - Integrated Ombudsman Scheme, 2026, in
  force from 1 July 2026). The user must complain to their own bank first. They can go to
  the Ombudsman once the bank rejects the complaint or doesn't reply within 30 days, and
  must file within 90 days of the later of that 30-day mark and the bank's last reply.
* A legal notice to the recipient under Section 72 of the Indian Contract Act, 1872
  (money paid by mistake must be repaid).

These are templates, not legal advice. Every figure comes from the case, never from a model.
Fields Undo doesn't know (the user's name and address, the recipient's address) are left
as [brackets] for the user to fill in.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .llm import IST, ist_time
from .money import rupees

OMBUDSMAN_PORTAL = "https://cms.rbi.org.in"
RESPONSE_DAYS = 30   # the bank's time to reply before the Ombudsman can be approached
FILING_DAYS = 90     # RB-IOS 2026: filing window after the later of the 30-day mark and the last reply
NOTICE_DAYS = 15     # time given to the recipient in the legal notice


@dataclass(frozen=True)
class Draft:
    kind: str   # ombudsman_complaint | legal_notice
    title: str
    filename: str
    body: str


def long_date(dt: datetime) -> str:
    d = dt.astimezone(IST)
    return f"{d.day} {d.strftime('%B %Y')}"


def ombudsman_window(complained_at: datetime, bank_replied_at: datetime | None) -> tuple[datetime, datetime]:
    """(earliest filing date, last filing date) under RB-IOS 2026."""
    mark = complained_at + timedelta(days=RESPONSE_DAYS)
    opens = min(mark, bank_replied_at) if bank_replied_at else mark
    last = max(mark, bank_replied_at) if bank_replied_at else mark
    return opens, last + timedelta(days=FILING_DAYS)


def _first(events, kind: str):
    return next((e for e in events if e.kind == kind), None)


def prepare(case, events, today: datetime) -> list[Draft]:
    """Build both drafts. `events` is the case's audit trail in order."""
    amount = rupees(case.amount_paise)
    paid = f"{long_date(case.paid_at)}, {ist_time(case.paid_at)}"
    requested = _first(events, "return_requested")
    disputed = _first(events, "dispute_filed")
    reminded = [e for e in events if e.kind == "reminder_sent"]
    escalated = _first(events, "escalation_sent")
    refusal = next((e for e in reversed(events) if e.kind in ("escalation_refused", "dispute_rejected")), None)
    complained_at = disputed.ts if disputed else case.created_at
    opens, last = ombudsman_window(complained_at, refusal.ts if refusal else None)

    timeline = [f"{long_date(case.paid_at)}: I paid {amount} by UPI to {case.payee_handle} "
                f"({case.payee_name.title()}). I meant to pay {case.intended_name.title()}."]
    if requested:
        timeline.append(f"{long_date(requested.ts)}: A UPI request to return the money was sent to the recipient.")
    if disputed:
        timeline.append(f"{long_date(disputed.ts)}: I raised a UPI dispute with my bank, reference "
                        f"{case.dispute_ref}.")
    for r in reminded:
        timeline.append(f"{long_date(r.ts)}: A reminder was sent to the recipient.")
    if escalated:
        timeline.append(f"{long_date(escalated.ts)}: The matter was escalated to the recipient's bank, "
                        f"reference {case.escalation_ref}.")
    if refusal:
        timeline.append(f"{long_date(refusal.ts)}: {refusal.summary}.")
    else:
        timeline.append(f"As of {long_date(today)}: the money has not been returned.")
    steps = "\n".join(f"{i}. {line}" for i, line in enumerate(timeline, 1))

    if refusal:
        when = f"You can file now: the refusal is recorded on {long_date(refusal.ts)}. File by {long_date(last)}."
    elif today >= opens:
        when = f"You can file now. File by {long_date(last)}."
    else:
        when = (f"Your bank has until {long_date(opens)} to reply. If it doesn't, or if it rejects the "
                f"complaint, you can file then. File by {long_date(last)}.")

    complaint = f"""COMPLAINT TO THE RBI OMBUDSMAN
Under the Reserve Bank - Integrated Ombudsman Scheme, 2026

Before you file
- {when}
- File it yourself, in your own name. Complaints filed through an advocate are not accepted.
- Don't file if the same matter is already in court or with another forum.
- File online at {OMBUDSMAN_PORTAL}, or by email or post to the Centralised Receipt and Processing Centre (CRPC) at the address listed on that portal.
- Fill in everything in [brackets] before you file.

1. Complainant
Name: [Your full name]
Mobile: [Your mobile number]
Email: [Your email address]
Address: [Your postal address]

2. Regulated entity complained against
[Your bank's name], [branch, if known]
The bank that holds the account the payment was made from.

3. Transaction
Amount: {amount}
Date and time: {paid}
UPI transaction reference: {case.txn_id}
Credited to: {case.payee_handle} ({case.payee_name.title()})
Intended for: {case.intended_name.title()}

4. What happened
{steps}

5. Complaint
I paid {amount} to the wrong {"UPI ID" if "@" in case.payee_handle else "mobile number"} by mistake. I complained to my bank through the UPI dispute {case.dispute_ref}, and the matter was escalated to the recipient's bank. The money has not been returned. I ask the Ombudsman to direct my bank to pursue the recovery with the recipient's bank and to keep me informed.

6. Relief sought
Help recovering {amount}, wrongly credited to {case.payee_handle}.

7. Declaration
The matter is not pending in any court, tribunal, arbitration or other forum. The information above is true to the best of my knowledge.

[Signature]
[Date]

Attach: the payment screenshot or statement entry, the dispute reference {case.dispute_ref}, any reply from your bank, and the escalation reference {case.escalation_ref or "(none)"}.

Undo case: {case.id}
"""

    notice = f"""LEGAL NOTICE
Demand for repayment of money paid by mistake
Section 72, Indian Contract Act, 1872

Before you send
- This is a draft, not legal advice. Have a lawyer review it before you send it.
- Fill in everything in [brackets]. You need the recipient's postal address; your bank or the recipient's bank may be able to help, or a lawyer can.
- Send it by registered post with acknowledgement, and keep a copy and the postal receipt.

Date: [Date of sending]

From:
[Your full name]
[Your postal address]
[Your mobile number]

To:
{case.payee_name.title()}
UPI: {case.payee_handle}
[Recipient's postal address]

Subject: Return of {amount} credited to you by mistake on {long_date(case.paid_at)}

1. On {paid}, I paid {amount} by UPI (transaction reference {case.txn_id}) to {case.payee_handle}, which is registered in your name. I meant to pay {case.intended_name.title()}; the payment reached you by mistake. You were not owed this money.

2. A request to return the money was sent to you through UPI, followed by a reminder. A dispute was raised with my bank ({case.dispute_ref}) and the matter was escalated to your bank ({case.escalation_ref or "reference awaited"}). The money has not been returned.

3. Under Section 72 of the Indian Contract Act, 1872, a person to whom money has been paid by mistake must repay it.

4. I call upon you to return {amount} within {NOTICE_DAYS} days of receiving this notice, to the account it came from or by accepting the UPI request.

5. If you do not, I will take civil proceedings to recover the amount, with interest and costs.

[Signature]
[Your full name]

Undo case: {case.id}
"""
    slug = case.id.lower()
    return [
        Draft("ombudsman_complaint", "Complaint to the RBI Ombudsman", f"{slug}-ombudsman-complaint.txt", complaint),
        Draft("legal_notice", "Legal notice to the recipient", f"{slug}-legal-notice.txt", notice),
    ]

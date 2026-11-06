// TypeScript port of backend/undo/documents.py for the phone preview. Keep the wording in step.

export type DocFacts = {
  id: string; txn_id: string; amount: string; paid_at: Date; handle: string; name: string; intended: string
  dispute_ref: string | null; escalation_ref: string | null
}
type Ev = { ts: string; kind: string; summary: string }

const PORTAL = 'https://cms.rbi.org.in'
const RESPONSE_DAYS = 30
const FILING_DAYS = 90
const NOTICE_DAYS = 15
const DAY = 86400000

export const longDate = (d: Date) =>
  d.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'Asia/Kolkata' })
const time = (d: Date) =>
  d.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', timeZone: 'Asia/Kolkata' }).toUpperCase()

export function ombudsmanWindow(complained: Date, replied: Date | null): [Date, Date] {
  const mark = new Date(complained.getTime() + RESPONSE_DAYS * DAY)
  const opens = replied && replied < mark ? replied : mark
  const last = replied && replied > mark ? replied : mark
  return [opens, new Date(last.getTime() + FILING_DAYS * DAY)]
}

export function prepare(c: DocFacts, events: Ev[], today: Date) {
  const amount = c.amount
  const paid = `${longDate(c.paid_at)}, ${time(c.paid_at)}`
  const first = (k: string) => events.find((e) => e.kind === k)
  const requested = first('return_requested')
  const disputed = first('dispute_filed')
  const reminded = events.filter((e) => e.kind === 'reminder_sent')
  const escalated = first('escalation_sent')
  const refusal = [...events].reverse().find((e) => e.kind === 'escalation_refused' || e.kind === 'dispute_rejected')
  const d = (e: Ev) => longDate(new Date(e.ts))
  const [opens, last] = ombudsmanWindow(new Date(disputed ? disputed.ts : today), refusal ? new Date(refusal.ts) : null)

  const timeline = [`${longDate(c.paid_at)}: I paid ${amount} by UPI to ${c.handle} (${c.name}). I meant to pay ${c.intended}.`]
  if (requested) timeline.push(`${d(requested)}: A UPI request to return the money was sent to the recipient.`)
  if (disputed) timeline.push(`${d(disputed)}: I raised a UPI dispute with my bank, reference ${c.dispute_ref}.`)
  reminded.forEach((r) => timeline.push(`${d(r)}: A reminder was sent to the recipient.`))
  if (escalated) timeline.push(`${d(escalated)}: The matter was escalated to the recipient's bank, reference ${c.escalation_ref}.`)
  if (refusal) timeline.push(`${d(refusal)}: ${refusal.summary}.`)
  else timeline.push(`As of ${longDate(today)}: the money has not been returned.`)
  const steps = timeline.map((l, i) => `${i + 1}. ${l}`).join('\n')

  const when = refusal
    ? `You can file now: the refusal is recorded on ${d(refusal)}. File by ${longDate(last)}.`
    : today >= opens
      ? `You can file now. File by ${longDate(last)}.`
      : `Your bank has until ${longDate(opens)} to reply. If it doesn't, or if it rejects the complaint, you can file then. File by ${longDate(last)}.`

  const complaint = `COMPLAINT TO THE RBI OMBUDSMAN
Under the Reserve Bank - Integrated Ombudsman Scheme, 2026

Before you file
- ${when}
- File it yourself, in your own name. Complaints filed through an advocate are not accepted.
- Don't file if the same matter is already in court or with another forum.
- File online at ${PORTAL}, or by email or post to the Centralised Receipt and Processing Centre (CRPC) at the address listed on that portal.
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
Amount: ${amount}
Date and time: ${paid}
UPI transaction reference: ${c.txn_id}
Credited to: ${c.handle} (${c.name})
Intended for: ${c.intended}

4. What happened
${steps}

5. Complaint
I paid ${amount} to the wrong ${c.handle.includes('@') ? 'UPI ID' : 'mobile number'} by mistake. I complained to my bank through the UPI dispute ${c.dispute_ref}, and the matter was escalated to the recipient's bank. The money has not been returned. I ask the Ombudsman to direct my bank to pursue the recovery with the recipient's bank and to keep me informed.

6. Relief sought
Help recovering ${amount}, wrongly credited to ${c.handle}.

7. Declaration
The matter is not pending in any court, tribunal, arbitration or other forum. The information above is true to the best of my knowledge.

[Signature]
[Date]

Attach: the payment screenshot or statement entry, the dispute reference ${c.dispute_ref}, any reply from your bank, and the escalation reference ${c.escalation_ref ?? '(none)'}.

Undo case: ${c.id}
`

  const notice = `LEGAL NOTICE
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
${c.name}
UPI: ${c.handle}
[Recipient's postal address]

Subject: Return of ${amount} credited to you by mistake on ${longDate(c.paid_at)}

1. On ${paid}, I paid ${amount} by UPI (transaction reference ${c.txn_id}) to ${c.handle}, which is registered in your name. I meant to pay ${c.intended}; the payment reached you by mistake. You were not owed this money.

2. A request to return the money was sent to you through UPI, followed by a reminder. A dispute was raised with my bank (${c.dispute_ref}) and the matter was escalated to your bank (${c.escalation_ref ?? 'reference awaited'}). The money has not been returned.

3. Under Section 72 of the Indian Contract Act, 1872, a person to whom money has been paid by mistake must repay it.

4. I call upon you to return ${amount} within ${NOTICE_DAYS} days of receiving this notice, to the account it came from or by accepting the UPI request.

5. If you do not, I will take civil proceedings to recover the amount, with interest and costs.

[Signature]
[Your full name]

Undo case: ${c.id}
`

  const slug = c.id.toLowerCase()
  return [
    { kind: 'ombudsman_complaint' as const, title: 'Complaint to the RBI Ombudsman', filename: `${slug}-ombudsman-complaint.txt`, body: complaint },
    { kind: 'legal_notice' as const, title: 'Legal notice to the recipient', filename: `${slug}-legal-notice.txt`, body: notice },
  ]
}

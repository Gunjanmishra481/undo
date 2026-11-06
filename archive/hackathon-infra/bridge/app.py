"""Bridge Lambda: Step Functions calls this; it calls the Undo API's /internal endpoints.

Kept tiny on purpose: no business logic here, so the case engine stays the only writer.
"""
import json
import os
import urllib.request

API_URL = os.environ["UNDO_API_URL"].rstrip("/")
if not API_URL.startswith("http"):
    API_URL = "https://" + API_URL  # the ECS Express endpoint may come without a scheme
SECRET = os.environ["UNDO_INTERNAL_SECRET"]


def _post(path, body=None):
    req = urllib.request.Request(
        API_URL + path,
        data=json.dumps(body or {}).encode(),
        headers={"Content-Type": "application/json", "X-Undo-Secret": SECRET},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read() or b"null")


def handler(event, _context):
    case_id = event["caseId"]
    action = event["action"]
    if action == "await_approval":
        # Hand the task token to the API; approving in the app sends SendTaskSuccess.
        return _post(f"/internal/cases/{case_id}/await-approval",
                     {"kind": event["kind"], "taskToken": event["taskToken"]})
    if action == "execute":
        return {"state": _post(f"/internal/cases/{case_id}/execute/{event['kind']}")}
    if action == "followup":
        return _post(f"/internal/cases/{case_id}/followup")
    raise ValueError(f"Unknown action {action}")

"""Who runs the case over time.

LocalOrchestrator: in-process timers, for laptops and tests.
StepFunctionsOrchestrator: one AWS Step Functions execution per case. The state machine
pauses on a task token at each approval; approving a proposal sends SendTaskSuccess.
"""
from __future__ import annotations

import json
import threading
import time

from .config import settings
from .engine import Engine


class LocalOrchestrator:
    def __init__(self, engine: Engine, followup_seconds: int) -> None:
        self.engine = engine
        self.followup_seconds = followup_seconds
        self._timers: dict[str, threading.Timer] = {}
        self._due: dict[str, float] = {}
        self._lock = threading.Lock()

    def case_opened(self, case_id: str) -> None:
        pass

    def approved(self, proposal: dict) -> None:
        self.engine.execute(proposal["case_id"], proposal["kind"])
        if proposal["kind"] == "recover":
            self._schedule(proposal["case_id"])

    def resolved(self, case_id: str) -> None:
        with self._lock:
            t = self._timers.pop(case_id, None)
        if t:
            t.cancel()

    def _schedule(self, case_id: str) -> None:
        def fire() -> None:
            with self._lock:
                self._timers.pop(case_id, None)
            self.engine.followup(case_id)

        t = threading.Timer(self.followup_seconds, fire)
        t.daemon = True
        self._due[case_id] = time.time() + self.followup_seconds
        with self._lock:
            old = self._timers.pop(case_id, None)
            self._timers[case_id] = t
        if old:
            old.cancel()
        t.start()

    def due_at(self, case_id: str) -> float | None:
        """Unix time when the follow-up fires, or None."""
        return self._due.get(case_id) if case_id in self._timers else None

    def skip_timer(self, case_id: str) -> dict:
        """Demo control: fire the follow-up now."""
        with self._lock:
            t = self._timers.pop(case_id, None)
        if t:
            t.cancel()
        return self.engine.followup(case_id)


class StepFunctionsOrchestrator:
    def __init__(self, engine: Engine) -> None:
        import boto3

        if not settings.state_machine_arn:
            raise RuntimeError("Set UNDO_STATE_MACHINE_ARN to use UNDO_WORKFLOW=stepfunctions")
        self.engine = engine
        self.sfn = boto3.client("stepfunctions", region_name=settings.aws_region)

    def _execution_arn(self, case_id: str) -> str:
        sm = settings.state_machine_arn
        return sm.replace(":stateMachine:", ":execution:") + f":{case_id}"

    def case_opened(self, case_id: str) -> None:
        self.sfn.start_execution(
            stateMachineArn=settings.state_machine_arn,
            name=case_id,
            input=json.dumps({"caseId": case_id, "followupSeconds": settings.followup_seconds}),
        )

    def approved(self, proposal: dict) -> None:
        row = self.engine.db.one("SELECT task_token FROM proposals WHERE id = ?", proposal["id"])
        token = row and row["task_token"]
        if not token:
            return  # the bridge will deliver the token shortly and see the approval then
        self.sfn.send_task_success(taskToken=token, output=json.dumps({"approved": proposal["kind"]}))

    def resolved(self, case_id: str) -> None:
        try:
            self.sfn.stop_execution(executionArn=self._execution_arn(case_id), cause="Case closed")
        except self.sfn.exceptions.ExecutionDoesNotExist:
            pass

    def due_at(self, case_id: str) -> float | None:
        return None  # Step Functions owns the wait; see the execution graph in the console

    def skip_timer(self, case_id: str) -> dict:
        raise RuntimeError("With Step Functions, shorten UNDO_FOLLOWUP_SECONDS instead")

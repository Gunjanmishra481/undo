"""Wiring: adapters per partner, webhook delivery, and the background worker."""
from __future__ import annotations

import json
import logging
import threading
from datetime import timedelta

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from .engine import Engine, backoff
from .models import Partner, Timer, WebhookDelivery, utcnow
from .partner_secrets import AwsSecretStore, DbSecretStore
from .partners.base import PartnerAdapter
from .partners.http import HttpPartnerAdapter
from .partners.sandbox import SandboxBank
from .security import signed_headers

log = logging.getLogger("undo.runtime")

MAX_WEBHOOK_ATTEMPTS = 10


class AdapterRegistry:
    def __init__(self, store: DbSecretStore | AwsSecretStore, bank: SandboxBank | None = None,
                 http_client: httpx.Client | None = None, sandbox_url: str = "") -> None:
        self.store = store
        self.bank = bank
        self.http_client = http_client
        self.sandbox_url = sandbox_url
        self._cache: dict[str, PartnerAdapter] = {}

    def get(self, partner: Partner) -> PartnerAdapter:
        sandbox = partner.adapter == "sandbox"
        if sandbox and self.bank is not None:
            return self.bank
        if sandbox and not self.sandbox_url:
            raise RuntimeError("This partner uses the sandbox, but the sandbox is disabled (UNDO_SANDBOX=0)")
        cached = self._cache.get(partner.id)
        if cached is None:
            base_url = self.sandbox_url if sandbox else partner.adapter_base_url
            if not base_url:
                raise RuntimeError(f"Partner {partner.id} has no adapter_base_url")
            cached = HttpPartnerAdapter(base_url, self.store.get(partner).adapter_secret, self.http_client)
            self._cache[partner.id] = cached
        return cached


class WebhookSender:
    """Delivers the outbox to partners, signed with each partner's webhook secret."""

    def __init__(self, sessions: sessionmaker[Session], store: DbSecretStore | AwsSecretStore,
                 client: httpx.Client | None = None) -> None:
        self.sessions = sessions
        self.store = store
        self.http = client or httpx.Client(timeout=10)

    def deliver_due(self, limit: int = 20) -> int:
        with self.sessions() as s:
            ids = s.execute(
                select(WebhookDelivery.id).where(WebhookDelivery.status == "pending",
                                                 WebhookDelivery.next_attempt_at <= utcnow())
                .order_by(WebhookDelivery.created_at).limit(limit)
            ).scalars().all()
        return sum(self.deliver(i) for i in ids)

    def deliver(self, delivery_id: str) -> bool:
        with self.sessions.begin() as s:
            d = s.execute(
                select(WebhookDelivery).where(WebhookDelivery.id == delivery_id, WebhookDelivery.status == "pending")
                .with_for_update(skip_locked=True)
            ).scalar_one_or_none()
            if not d:
                return False
            partner = s.get(Partner, d.partner_id)
            if not partner.webhook_url:
                d.status = "skipped"
                return False
            body = json.dumps(
                {"id": d.id, "type": d.event_type, "created_at": d.created_at.isoformat(), "data": d.payload},
                separators=(",", ":"),
            ).encode()
            headers = {"Content-Type": "application/json", "X-Undo-Event": d.event_type, "X-Undo-Delivery": d.id,
                       **signed_headers(self.store.get(partner).webhook_secret, body)}
            try:
                resp = self.http.post(partner.webhook_url, content=body, headers=headers)
                ok = 200 <= resp.status_code < 300
                err = None if ok else f"HTTP {resp.status_code}"
            except httpx.HTTPError as e:
                ok, err = False, str(e)
            d.attempts += 1
            if ok:
                d.status, d.delivered_at, d.last_error = "delivered", utcnow(), None
            else:
                d.last_error = (err or "")[:2000]
                if d.attempts >= MAX_WEBHOOK_ATTEMPTS:
                    d.status = "failed"
                else:
                    d.next_attempt_at = utcnow() + backoff(d.attempts)
            return ok


class Worker:
    """Fires due timers and delivers webhooks. Run one per deployment (or inline in the API)."""

    def __init__(self, engine: Engine, sender: WebhookSender, interval: float = 1.0) -> None:
        self.engine = engine
        self.sender = sender
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> None:
        with self.engine.sessions() as s:
            due = s.execute(
                select(Timer.id).where(Timer.status == "pending", Timer.due_at <= utcnow())
                .order_by(Timer.due_at).limit(20)
            ).scalars().all()
            # Timers stuck in "running" (process died mid-action) go back to pending after 5 minutes.
            s.execute(update(Timer).where(Timer.status == "running",
                                          Timer.claimed_at < utcnow() - timedelta(minutes=5))
                      .values(status="pending"))
            s.commit()
        for tid in due:
            self.engine.run_timer(tid)
        self.sender.deliver_due()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("worker tick failed")
            self._stop.wait(self.interval)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="undo-worker", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

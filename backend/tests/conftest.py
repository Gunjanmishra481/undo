import os
import uuid

import httpx
import pytest
from sqlalchemy import create_engine, text

os.environ["UNDO_NO_APP"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from undo import app as app_module  # noqa: E402
from undo.config import Settings  # noqa: E402

PG_URL = os.environ.get("UNDO_TEST_PG", "postgresql+psycopg://undo@/postgres?host=/tmp&port=55432")


def _pg_available() -> bool:
    try:
        with create_engine(PG_URL).connect() as c:
            c.execute(text("select 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


PG = _pg_available()
BACKENDS = ["sqlite"] + (["postgres"] if PG else [])


@pytest.fixture(params=BACKENDS)
def db_url(request, tmp_path):
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path}/t.db"
        return
    name = "t_" + uuid.uuid4().hex[:10]
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    yield PG_URL.replace("/postgres?", f"/{name}?")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
    admin.dispose()


class Captured:
    """Records outbound HTTP (webhooks) and can forward partner-API calls to an ASGI app."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.forward: TestClient | None = None
        self.fail_webhooks = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.forward and request.url.host == "partner.test":
            r = self.forward.request(request.method, request.url.raw_path.decode(), content=request.content,
                                     headers=dict(request.headers))
            return httpx.Response(r.status_code, content=r.content, headers=dict(r.headers))
        if self.fail_webhooks:
            return httpx.Response(500)
        return httpx.Response(200, json={"ok": True})


@pytest.fixture
def captured():
    return Captured()


@pytest.fixture
def services(db_url, captured):
    cfg = Settings(database_url=db_url, sandbox=True, inline_worker=False, followup_seconds=3600)
    client = httpx.Client(transport=httpx.MockTransport(captured.handler))
    return app_module.build_services(cfg, http_client=client)


@pytest.fixture
def client(services):
    return TestClient(app_module.create_app(services))


def login(client, user="priya"):
    token = client.post("/sandbox/session", json={"user": user}).json()["token"]
    return {"Authorization": f"Bearer {token}"}

"""Partner secrets in Secrets Manager, and the database URL ECS builds from RDS credentials."""
import json

import pytest
from sqlalchemy import select

from undo import admin, config
from undo.app import build_services, create_app, ensure_sandbox_partner
from undo.config import Settings
from undo.models import Partner
from undo.partner_secrets import AwsSecretStore, PartnerSecrets


class FakeSecretsManager:
    class exceptions:
        class ResourceExistsException(Exception):
            pass

    def __init__(self):
        self.values: dict[str, str] = {}
        self.reads = 0

    def create_secret(self, Name, SecretString):
        if Name in self.values:
            raise self.exceptions.ResourceExistsException()
        self.values[Name] = SecretString

    def put_secret_value(self, SecretId, SecretString):
        self.values[SecretId] = SecretString

    def get_secret_value(self, SecretId):
        self.reads += 1
        return {"SecretString": self.values[SecretId]}


@pytest.fixture
def aws():
    return FakeSecretsManager()


@pytest.fixture
def aws_store(aws):
    return AwsSecretStore("undo/partner/", "ap-south-1", aws)


def test_aws_store_round_trip_and_cache(aws, aws_store):
    p = Partner(id="ptn_a")
    first = PartnerSecrets.new()
    aws_store.put(p, first)
    assert p.user_token_secret is None and p.webhook_secret is None and p.adapter_secret is None
    assert json.loads(aws.values["undo/partner/ptn_a"])["adapter_secret"] == first.adapter_secret
    assert aws_store.get(p) == first and aws_store.get(p) == first
    assert aws.reads == 1

    second = PartnerSecrets.new()
    aws_store.put(p, second)  # the secret exists: this replaces it and drops the cached copy
    assert aws_store.get(p) == second


def test_sandbox_partner_keeps_no_secrets_on_its_row(db_url, aws_store, monkeypatch):
    monkeypatch.setattr("undo.app.make_secret_store", lambda _cfg: aws_store)
    svc = build_services(Settings(database_url=db_url, sandbox=True, inline_worker=False))
    create_app(svc)
    p = ensure_sandbox_partner(svc.engine, svc.store)
    assert p.user_token_secret is None and p.webhook_secret is None and p.adapter_secret is None
    assert svc.store.get(p).adapter_secret


def test_migrate_secrets_moves_them_off_the_rows(db_url, aws, aws_store, monkeypatch):
    cfg = Settings(database_url=db_url, sandbox=True, inline_worker=False)
    svc = build_services(cfg)  # database store: the sandbox partner's secrets are on its row
    with svc.engine.sessions() as s:
        before = s.get(Partner, "ptn_sandbox").adapter_secret
    assert before

    monkeypatch.setattr(admin, "settings", Settings(database_url=db_url, secret_store="aws"))
    monkeypatch.setattr(admin, "make_secret_store", lambda _cfg: aws_store)
    assert admin.main(["migrate-secrets"]) == 0

    with svc.engine.sessions() as s:
        p = s.execute(select(Partner)).scalar_one()
    assert p.user_token_secret is None and p.adapter_secret is None
    assert aws_store.get(p).adapter_secret == before


def test_database_url_from_rds_parts(monkeypatch):
    monkeypatch.delenv("UNDO_DATABASE_URL", raising=False)
    monkeypatch.setenv("UNDO_DB_HOST", "db.example")
    monkeypatch.setenv("UNDO_DB_USER", "undo")
    monkeypatch.setenv("UNDO_DB_PASSWORD", "p@ss/w:rd%")
    assert config._database_url() == \
        "postgresql+psycopg://undo:p%40ss%2Fw%3Ard%25@db.example:5432/undo?sslmode=require"


def test_explicit_database_url_wins(monkeypatch):
    monkeypatch.setenv("UNDO_DATABASE_URL", "sqlite:///x.db")
    monkeypatch.setenv("UNDO_DB_HOST", "db.example")
    assert config._database_url() == "sqlite:///x.db"

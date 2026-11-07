"""Where each partner's shared secrets live: database columns, or AWS Secrets Manager in production."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass

from . import security
from .config import Settings
from .models import Partner

CACHE_SECONDS = 300


@dataclass(frozen=True)
class PartnerSecrets:
    user_token_secret: str
    webhook_secret: str
    adapter_secret: str

    @classmethod
    def new(cls) -> "PartnerSecrets":
        return cls(security.new_secret(), security.new_secret(), security.new_secret())


class DbSecretStore:
    """Keeps secrets on the partner row. For local runs and tests."""

    def get(self, partner: Partner) -> PartnerSecrets:
        return PartnerSecrets(partner.user_token_secret, partner.webhook_secret, partner.adapter_secret)

    def put(self, partner: Partner, secrets: PartnerSecrets) -> None:
        partner.user_token_secret = secrets.user_token_secret
        partner.webhook_secret = secrets.webhook_secret
        partner.adapter_secret = secrets.adapter_secret


class AwsSecretStore:
    """One Secrets Manager secret per partner, cached briefly. The partner row keeps no secrets."""

    def __init__(self, prefix: str, region: str, client=None) -> None:
        if client is None:
            import boto3  # imported lazily so offline runs need no AWS setup

            client = boto3.client("secretsmanager", region_name=region)
        self.client = client
        self.prefix = prefix
        self._cache: dict[str, tuple[float, PartnerSecrets]] = {}

    def get(self, partner: Partner) -> PartnerSecrets:
        hit = self._cache.get(partner.id)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        raw = self.client.get_secret_value(SecretId=self.prefix + partner.id)["SecretString"]
        secrets = PartnerSecrets(**json.loads(raw))
        self._cache[partner.id] = (time.monotonic() + CACHE_SECONDS, secrets)
        return secrets

    def put(self, partner: Partner, secrets: PartnerSecrets) -> None:
        name, value = self.prefix + partner.id, json.dumps(asdict(secrets))
        try:
            self.client.create_secret(Name=name, SecretString=value)
        except self.client.exceptions.ResourceExistsException:
            self.client.put_secret_value(SecretId=name, SecretString=value)
        self._cache.pop(partner.id, None)


def make_secret_store(cfg: Settings) -> DbSecretStore | AwsSecretStore:
    if cfg.secret_store == "aws":
        return AwsSecretStore(cfg.secret_prefix, cfg.aws_region)
    return DbSecretStore()

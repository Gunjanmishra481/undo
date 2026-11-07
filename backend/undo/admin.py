"""Operator commands.

  python -m undo.admin create-partner --name "Acme Pay" --base-url https://psp.example/undo-api \
        --webhook-url https://psp.example/hooks/undo
  python -m undo.admin rotate-key ptn_...
  python -m undo.admin list-partners
  python -m undo.admin suspend ptn_...
  python -m undo.admin migrate-secrets      # with UNDO_SECRET_STORE=aws: moves secrets off the partner rows

Secrets are printed once. Store them in the partner's secret manager; Undo keeps only a hash of the API key.
"""
from __future__ import annotations

import argparse
import sys

from sqlalchemy import select

from . import security
from .config import settings
from .db import make_engine, session_factory
from .models import Partner
from .partner_secrets import DbSecretStore, PartnerSecrets, make_secret_store


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m undo.admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-partner")
    c.add_argument("--name", required=True)
    c.add_argument("--base-url", help="Where the partner implements the Undo partner API")
    c.add_argument("--webhook-url")
    c.add_argument("--sandbox", action="store_true", help="Use the built-in sandbox bank instead of HTTP")
    r = sub.add_parser("rotate-key")
    r.add_argument("partner_id")
    s_ = sub.add_parser("suspend")
    s_.add_argument("partner_id")
    sub.add_parser("list-partners")
    sub.add_parser("migrate-secrets")
    args = ap.parse_args(argv)

    sessions = session_factory(make_engine(settings.database_url))
    store = make_secret_store(settings)
    with sessions.begin() as s:
        if args.cmd == "create-partner":
            if not args.sandbox and not args.base_url:
                ap.error("--base-url is required unless --sandbox")
            key, prefix, hashed = security.new_api_key()
            p = Partner(
                id=security.new_id("ptn", 6), name=args.name, api_key_prefix=prefix, api_key_hash=hashed,
                webhook_url=args.webhook_url, adapter="sandbox" if args.sandbox else "http",
                adapter_base_url=args.base_url,
            )
            secrets = PartnerSecrets.new()
            store.put(p, secrets)
            s.add(p)
            print(f"partner_id:         {p.id}")
            print(f"api_key:            {key}")
            print(f"user_token_secret:  {secrets.user_token_secret}   (partner signs user tokens, HS256)")
            print(f"adapter_secret:     {secrets.adapter_secret}   (signs Undo<->partner API calls and events)")
            print(f"webhook_secret:     {secrets.webhook_secret}   (verifies Undo's webhooks)")
            print("These are shown once.", file=sys.stderr)
        elif args.cmd == "rotate-key":
            p = s.get(Partner, args.partner_id)
            if not p:
                ap.error("no such partner")
            key, p.api_key_prefix, p.api_key_hash = security.new_api_key()
            print(f"new api_key: {key}")
        elif args.cmd == "suspend":
            p = s.get(Partner, args.partner_id)
            if not p:
                ap.error("no such partner")
            p.status = "suspended"
            print(f"{p.id} suspended")
        elif args.cmd == "migrate-secrets":
            if settings.secret_store != "aws":
                ap.error("set UNDO_SECRET_STORE=aws first")
            for p in s.execute(select(Partner).where(Partner.user_token_secret.is_not(None))).scalars():
                store.put(p, DbSecretStore().get(p))
                p.user_token_secret = p.webhook_secret = p.adapter_secret = None
                print(f"{p.id} moved")
        else:
            for p in s.execute(select(Partner).order_by(Partner.created_at)).scalars():
                print(f"{p.id}\t{p.status}\t{p.adapter}\t{p.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

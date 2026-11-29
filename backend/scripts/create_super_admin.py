"""Create the platform owner (SUPER_ADMIN, tenant_id NULL). Also seeds plans and AI prices.

    python -m scripts.create_super_admin --username root --email you@example.com

The password is read from a prompt (or OMNIBIZ_SUPER_ADMIN_PASSWORD) and is never echoed or logged.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

from sqlalchemy import select

import app.models  # noqa: F401
from app.core import db as appdb
from app.core.security import hash_password
from app.models.identity import User
from app.tenants.service import seed_platform


async def main(username: str, email: str | None, password: str) -> int:
    if len(password) < 12:
        print("Password must be at least 12 characters.", file=sys.stderr)
        return 2
    async with appdb.session_maker()() as s:
        await seed_platform(s)
        if (await s.execute(select(User.id).where(User.tenant_id.is_(None), User.username == username))).first():
            print(f"Platform user '{username}' already exists.", file=sys.stderr)
            return 1
        s.add(User(tenant_id=None, username=username, email=email, role="SUPER_ADMIN", password_hash=hash_password(password)))
        await s.commit()
    print(f"Created SUPER_ADMIN '{username}'. Plans and AI prices are seeded.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--username", required=True)
    ap.add_argument("--email")
    a = ap.parse_args()
    pw = os.environ.get("OMNIBIZ_SUPER_ADMIN_PASSWORD") or getpass.getpass("Password (min 12 chars): ")
    sys.exit(asyncio.run(main(a.username, a.email, pw)))

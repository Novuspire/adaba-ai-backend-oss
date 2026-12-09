"""Local operator command; no public endpoint can promote users.

python -m scripts.provision_staff USER_UUID --role organisation --organization default
"""
import argparse
import asyncio
from uuid import UUID
from sqlalchemy import select
from includes.utils.database import db_adapter
from users.models.users import User
from system.models.audit import AuditAction
from system.services.audit import log_audit_event


async def provision(user_id, role, organization):
    async with db_adapter.session_factory() as db:
        user = await db.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None:
            raise SystemExit("User was not found.")
        old = {"role": user.role, "organization_key": user.organization_key}
        user.role, user.organization_key = role, organization
        await log_audit_event(db, action=AuditAction.UPDATE, resource_type="user", resource_id=user.id,
            actor_id=None, actor_email="local-operator", description="Staff access provisioned by local operator",
            details={"previous": old, "role": role, "organization_key": organization})
        await db.commit()
    await db_adapter.close()
    print("Staff access updated and audited.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("user_id", type=UUID)
    parser.add_argument("--role", choices=["survivor", "lawyer", "organisation"], required=True)
    parser.add_argument("--organization", default="default")
    args = parser.parse_args()
    if not args.organization.strip() or len(args.organization) > 64:
        parser.error("Organization key must contain 1–64 characters.")
    asyncio.run(provision(args.user_id, args.role, args.organization))

"""Create the declared initial resources with Securo's native service layer.

Runs after `alembic upgrade head` and before uvicorn. The same
`provided_resource_values.json` used by the input package is the only source of
account values; no credentials are duplicated in Compose.

Initial state (see input/initial_rsg.json):
  * InitialAdminAccount  - active superuser, personal + business workspaces
  * PersonalWorkspace    - kind=personal, default wallet/categories/rules
  * BusinessWorkspace    - kind=business (enables the invoices module)

The script is idempotent: it never rewrites a password, a member role or any
existing business data. Missing defaults are only filled in when absent.
"""

import asyncio
import json
from decimal import Decimal

from fastapi_users import schemas as fastapi_users_schemas
from fastapi_users.db import SQLAlchemyUserDatabase
from sqlalchemy import func, select
from sqlalchemy import update as sql_update

from app.core.auth import UserManager
from app.core.database import async_session_maker
from app.models.account import Account
from app.models.category import Category
from app.models.rule import Rule
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.services.category_service import create_default_categories
from app.services.rule_service import create_default_rules
from app.services.workspace_service import (
    create_personal_workspace_for_user,
    create_workspace,
)

VALUES_PATH = "/opt/wcs/input/provided_resource_values.json"
LANGUAGE = "en"
CURRENCY = "USD"


def load_admin_values() -> dict:
    with open(VALUES_PATH, encoding="utf-8") as handle:
        return json.load(handle)["resources"]["InitialAdminAccount"]


async def _count(session, model, workspace_id):
    return await session.scalar(
        select(func.count(model.id)).where(model.workspace_id == workspace_id)
    ) or 0


async def _find_business_workspace(session, user_id):
    result = await session.execute(
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(
            Workspace.kind == "business",
            Workspace.created_by_user_id == user_id,
            WorkspaceMember.user_id == user_id,
            Workspace.is_archived.is_(False),
        )
        .order_by(Workspace.created_at.asc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def seed(values: dict) -> None:
    email = values["INITIAL_ADMIN_EMAIL"]
    password = values["INITIAL_ADMIN_PASSWORD"]

    async with async_session_maker() as session:
        user = await session.scalar(select(User).where(User.email == email))

        if user is None:
            # Mirror /api/setup/create-admin: the native manager hashes the
            # password and persists an active superuser.
            manager = UserManager(SQLAlchemyUserDatabase(session, User))
            user = await manager.create(
                fastapi_users_schemas.BaseUserCreate(
                    email=email,
                    password=password,
                    is_active=True,
                    is_superuser=True,
                )
            )
            await session.execute(
                sql_update(User)
                .where(User.id == user.id)
                .values(
                    preferences={
                        "language": LANGUAGE,
                        "date_format": "MM/DD/YYYY",
                        "currency_display": CURRENCY,
                        "onboarding_completed": False,
                    }
                )
            )
            await session.commit()
            await session.refresh(user)
            print(f"InitialAdminAccount created: {email}")
        else:
            print(f"InitialAdminAccount already present: {email}")

        # The personal workspace helper is idempotent (it returns the user's
        # oldest self-created workspace when one already exists).
        personal = await create_personal_workspace_for_user(session, user)
        await session.commit()

        if await _count(session, Account, personal.id) == 0:
            session.add(
                Account(
                    user_id=user.id,
                    workspace_id=personal.id,
                    name="Wallet",
                    type="checking",
                    balance=Decimal("0.00"),
                    currency=CURRENCY,
                )
            )
            await session.commit()

        # Both seeders are idempotent at the workspace scope; the guards keep
        # re-runs from duplicating rows even if a seeder changes later.
        if await _count(session, Category, personal.id) == 0:
            await create_default_categories(
                session, user.id, LANGUAGE, workspace_id=personal.id
            )
        if await _count(session, Rule, personal.id) == 0:
            await create_default_rules(session, user.id, LANGUAGE, workspace_id=personal.id)

        business = await _find_business_workspace(session, user.id)
        if business is None:
            # kind=business is what enables the invoices module; the native
            # creator also seeds categories and rules for the new workspace.
            business = await create_workspace(
                session,
                name="Business",
                creator=user,
                kind="business",
                default_currency=CURRENCY,
                locale=LANGUAGE,
                self_membership=True,
            )
            await session.commit()
            print(f"BusinessWorkspace created: {business.id}")
        else:
            print(f"BusinessWorkspace already present: {business.id}")

        print("Initial resources ready")


def main() -> None:
    asyncio.run(seed(load_admin_values()))


if __name__ == "__main__":
    main()

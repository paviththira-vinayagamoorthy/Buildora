from contextlib import contextmanager
import logging

from fastapi import HTTPException, status
from sqlalchemy import Connection, select, text
from sqlalchemy.orm import Session

from app.models.organization import Organization
from app.models.organization_member import OrganizationMember
from app.models.user import User


_LOCK_NAME = "buildora:active-admin-invariant"
_LOCK_TIMEOUT_SECONDS = 20
logger = logging.getLogger(__name__)


@contextmanager
def active_admin_invariant_lock(db: Session):
    # Reset authentication reads before opening the protected transaction.
    db.rollback()
    connection = db.connection()
    connection.detach()
    acquired = False
    state = {"committed": False, "connection": connection}
    try:
        try:
            result = connection.execute(
                text("SELECT GET_LOCK(:lock_name, :timeout_seconds)"),
                {
                    "lock_name": _LOCK_NAME,
                    "timeout_seconds": _LOCK_TIMEOUT_SECONDS,
                },
            ).scalar_one_or_none()
        except Exception:
            connection.invalidate()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not safely acquire the organization security lock.",
            ) from None

        if result != 1:
            # The outcome is uncertain; never return a possibly locked connection.
            connection.invalidate()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not acquire the organization security lock.",
            )

        acquired = True
        yield state
    except BaseException:
        try:
            db.rollback()
        except Exception:
            try:
                connection.invalidate()
            except Exception:
                logger.critical("Could not invalidate the failed admin-lock connection.")
            raise RuntimeError(
                "The protected transaction could not be rolled back safely."
            ) from None
        raise
    finally:
        if acquired:
            release_error = None
            try:
                if connection.invalidated:
                    raise RuntimeError("The lock-owning connection was invalidated.")

                released = connection.execute(
                    text("SELECT RELEASE_LOCK(:lock_name)"),
                    {"lock_name": _LOCK_NAME},
                ).scalar_one_or_none()
                if released != 1:
                    raise RuntimeError("The organization security lock was not released.")

                # This ends only the release statement's transaction. The protected
                # transaction has already committed or rolled back through Session.
                connection.commit()
            except Exception:
                release_error = True
                try:
                    connection.invalidate()
                except Exception:
                    logger.critical("Could not invalidate the admin-lock connection.")

            if release_error:
                if state["committed"]:
                    logger.error(
                        "Admin-lock release failed after a confirmed commit; "
                        "the connection was invalidated."
                    )
                else:
                    logger.critical(
                        "Admin-lock release failed before a confirmed commit; "
                        "the connection was invalidated."
                    )
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail="The protected operation could not safely release its lock.",
                    ) from None


def current_admin_organization_ids(
    lock_connection: Connection,
    user_id: int,
) -> tuple[int, ...]:
    # The fresh snapshot is protected by the global invariant lock.
    rows = lock_connection.execute(
        text(
            "SELECT organization_id "
            "FROM organization_members "
            "WHERE user_id = :user_id AND member_role = 'organization_admin' "
            "ORDER BY organization_id"
        ),
        {"user_id": user_id},
    ).scalars().all()
    return tuple(rows)


def lock_users(db: Session, user_ids) -> dict[int, User | None]:
    locked = {}
    for user_id in sorted(set(user_ids)):
        locked[user_id] = db.execute(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    return locked


def lock_organizations(db: Session, organization_ids) -> dict[int, Organization | None]:
    locked = {}
    for organization_id in sorted(set(organization_ids)):
        locked[organization_id] = db.execute(
            select(Organization)
            .where(Organization.id == organization_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    return locked


def lock_membership(
    db: Session,
    organization_id: int,
    user_id: int,
) -> OrganizationMember | None:
    return db.execute(
        select(OrganizationMember)
        .where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def active_admin_ids(db: Session, organization_id: int) -> tuple[int, ...]:
    rows = db.execute(
        select(User.id)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.member_role == "organization_admin",
            User.is_active.is_(True),
        )
        .order_by(User.id)
        .with_for_update()
    ).scalars().all()
    return tuple(rows)


def require_active_company_admin(
    db: Session,
    organization_id: int,
    actor: User | None,
) -> OrganizationMember:
    if actor is None or not actor.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An active Company Admin is required.",
        )

    membership = lock_membership(db, organization_id, actor.id)
    if membership is None or membership.member_role != "organization_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An active Company Admin is required.",
        )

    return membership


def ensure_another_active_admin(
    db: Session,
    organization_id: int,
    excluded_user_id: int,
) -> None:
    if not any(
        user_id != excluded_user_id
        for user_id in active_admin_ids(db, organization_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The organization must retain an active Company Admin.",
        )

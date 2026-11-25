
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models.user import User
from app.services.admin_invariant import (
    active_admin_invariant_lock,
    ensure_another_active_admin,
    lock_membership,
    lock_organizations,
    lock_users,
    require_active_company_admin,
)

router = APIRouter(
    prefix="/organizations",
    tags=["Member Roles"],
)


class MemberRoleUpdate(BaseModel):
    member_role: str


@router.patch("/{organization_id}/members/{user_id}/role")
def update_member_role(
    organization_id: int,
    user_id: int,
    payload: MemberRoleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if payload.member_role not in {"qs", "organization_admin"}:
        raise HTTPException(
            status_code=422,
            detail="Role must be qs or organization_admin.",
        )

    with active_admin_invariant_lock(db) as lock_state:
        try:
            users = lock_users(db, [current_user.id, user_id])
            actor = users.get(current_user.id)
            if actor is None or not actor.is_active:
                raise HTTPException(
                    status_code=403,
                    detail="An active Company Admin is required.",
                )

            organizations = lock_organizations(db, [organization_id])
            if organizations[organization_id] is None:
                raise HTTPException(404, "Organization not found.")

            require_active_company_admin(db, organization_id, actor)
            member = lock_membership(db, organization_id, user_id)
            if member is None:
                raise HTTPException(404, "Member not found.")

            if user_id == current_user.id:
                raise HTTPException(
                    status_code=403,
                    detail="You cannot change your own role.",
                )

            if (
                member.member_role in {"qs", "staff"}
                and payload.member_role == "organization_admin"
            ):
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "QS or Staff promotion requires a promotion request "
                        "and approval by another Company Admin."
                    ),
                )

            target = users.get(user_id)
            if (
                member.member_role == "organization_admin"
                and payload.member_role != "organization_admin"
                and target is not None
                and target.is_active
            ):
                ensure_another_active_admin(db, organization_id, user_id)

            member.member_role = payload.member_role
            response = {
                "message": "Member role updated successfully.",
                "organization_id": organization_id,
                "user_id": user_id,
                "member_role": member.member_role,
            }
            db.commit()
            lock_state["committed"] = True
            return response
        except HTTPException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            raise HTTPException(
                status_code=500,
                detail="Unable to update member role.",
            )

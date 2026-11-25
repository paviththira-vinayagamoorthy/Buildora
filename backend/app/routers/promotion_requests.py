
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import select

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models.user import User
from app.models.organization_member import OrganizationMember
from app.models.promotion_request import PromotionRequest
from app.services.admin_invariant import (
    active_admin_invariant_lock,
    lock_membership,
    lock_organizations,
    lock_users,
    require_active_company_admin,
)
from app.services.time_utils import naive_utc_now

router = APIRouter(
    prefix="/organizations",
    tags=["Promotion Requests"],
)


@router.post("/{organization_id}/promotion-requests")
def request_promotion(
    organization_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    with active_admin_invariant_lock(db) as lock_state:
        try:
            actor_rows = lock_users(db, [current_user.id])
            actor = actor_rows.get(current_user.id)
            if actor is None or not actor.is_active:
                raise HTTPException(403, "Active membership is required.")

            organizations = lock_organizations(db, [organization_id])
            if organizations[organization_id] is None:
                raise HTTPException(404, "Organization not found.")

            membership = lock_membership(db, organization_id, actor.id)

            if membership is None:
                raise HTTPException(
                    status_code=403,
                    detail="You are not a member of this company.",
                )

            if membership.member_role not in {"qs", "staff"}:
                raise HTTPException(
                    status_code=403,
                    detail="Only Quantity Surveyors can request promotion.",
                )

            existing_request = db.query(PromotionRequest).filter(
                PromotionRequest.organization_id == organization_id,
                PromotionRequest.user_id == actor.id,
                PromotionRequest.status == "pending",
            ).with_for_update().first()

            if existing_request:
                raise HTTPException(
                    status_code=409,
                    detail="You already have a pending promotion request.",
                )

            promotion_request = PromotionRequest(
                organization_id=organization_id,
                user_id=actor.id,
                status="pending",
            )

            db.add(promotion_request)
            db.flush()
            response = {
                "message": "Promotion request submitted successfully.",
                "request_id": promotion_request.id,
                "status": promotion_request.status,
            }
            db.commit()
            lock_state["committed"] = True
            return response
        except HTTPException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            raise HTTPException(500, "Unable to submit promotion request.")


from sqlalchemy import select
from app.models.organization import Organization


@router.get("/{organization_id}/promotion-requests")
def list_promotion_requests(
    organization_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    admin = db.query(OrganizationMember).filter(
        OrganizationMember.organization_id == organization_id,
        OrganizationMember.user_id == current_user.id,
        OrganizationMember.member_role == "organization_admin",
    ).first()

    if not admin:
        raise HTTPException(403, "Only Company Admin can view requests.")

    requests = db.query(PromotionRequest).filter(
        PromotionRequest.organization_id == organization_id,
        PromotionRequest.status == "pending",
    ).order_by(PromotionRequest.created_at.desc()).all()

    return [
        {
            "id": item.id,
            "user_id": item.user_id,
            "status": item.status,
            "created_at": item.created_at,
        }
        for item in requests
    ]


@router.patch(
    "/{organization_id}/promotion-requests/{request_id}/{action}"
)
def review_promotion_request(
    organization_id: int,
    request_id: int,
    action: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if action not in {"approve", "reject"}:
        raise HTTPException(422, "Action must be approve or reject.")

    with active_admin_invariant_lock(db) as lock_state:
        try:
            requester_id = db.execute(
                select(PromotionRequest.user_id).where(
                    PromotionRequest.id == request_id,
                    PromotionRequest.organization_id == organization_id,
                )
            ).scalar_one_or_none()
            if requester_id is None:
                raise HTTPException(404, "Promotion request not found.")

            users = lock_users(db, [current_user.id, requester_id])
            actor = users.get(current_user.id)
            requester = users.get(requester_id)
            if actor is None or not actor.is_active:
                raise HTTPException(403, "An active Company Admin is required.")

            organizations = lock_organizations(db, [organization_id])
            if organizations[organization_id] is None:
                raise HTTPException(404, "Organization not found.")

            require_active_company_admin(db, organization_id, actor)
            request = db.execute(
                select(PromotionRequest)
                .where(
                    PromotionRequest.id == request_id,
                    PromotionRequest.organization_id == organization_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()

            if request is None:
                raise HTTPException(404, "Promotion request not found.")

            if request.status != "pending":
                raise HTTPException(409, "Request already reviewed.")

            member = lock_membership(db, organization_id, requester_id)
            if member is None or member.member_role not in {"qs", "staff"}:
                raise HTTPException(
                    409, "Requester is no longer a Quantity Surveyor."
                )

            if action == "approve":
                if requester is None or not requester.is_active:
                    raise HTTPException(
                        409, "Requester account is inactive or unavailable."
                    )
                member.member_role = "organization_admin"
                request.status = "approved"
            else:
                request.status = "rejected"

            request.reviewed_by = actor.id
            request.reviewed_at = naive_utc_now()
            response = {
                "message": f"Promotion request {request.status}.",
                "request_id": request.id,
                "status": request.status,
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
                500, "Unable to review promotion request."
            )
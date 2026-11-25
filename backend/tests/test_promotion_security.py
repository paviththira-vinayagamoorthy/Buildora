import importlib
import queue
import secrets
import threading
import time
import uuid
from io import BytesIO

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import delete, text
from sqlalchemy.orm import Session
from sqlalchemy.orm import configure_mappers


_MODEL_MODULES = (
    "app.models.user",
    "app.models.organization",
    "app.models.organization_member",
    "app.models.organization_subscription",
    "app.models.organization_email_verification",
    "app.models.organization_verification_document",
    "app.models.organization_verification_review",
    "app.models.invitation",
    "app.models.project",
    "app.models.project_member",
    "app.models.boq",
    "app.models.valuation",
    "app.models.certificate",
    "app.models.payment",
    "app.models.document",
    "app.models.site_update",
    "app.models.monthly_report",
    "app.models.variation",
    "app.models.report_comment",
    "app.models.password_reset_token",
    "app.models.promotion_request",
    "app.models.subscription_plan",
)

for _module_name in _MODEL_MODULES:
    importlib.import_module(_module_name)

configure_mappers()

from app.auth.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.organization import Organization
from app.models.organization_member import OrganizationMember
from app.models.project import Project
from app.models.project_member import ProjectMember
from app.models.promotion_request import PromotionRequest
from app.models.user import User
from app.routers.member_roles import router as member_roles_router
from app.routers.organizations import router as organizations_router
from app.routers.platform_admin import router as platform_admin_router
from app.routers.promotion_requests import router as promotion_requests_router
from app.routers.boq import router as boq_router
from app.database import get_db
from app.services.admin_invariant import active_admin_invariant_lock, lock_users


def _create_test_app():
    app = FastAPI()
    app.include_router(member_roles_router)
    app.include_router(organizations_router)
    app.include_router(platform_admin_router)
    app.include_router(promotion_requests_router)
    app.include_router(boq_router)
    return app


@pytest.fixture
def client():
    app = _create_test_app()

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def promotion_scenario_factory():
    created_scenarios = []

    def create_scenario(
        target_role,
        target_is_member=True,
        reviewer_role=None,
        target_active=True,
        project_qs_assignment=False,
        admin_role="organization_admin",
        admin_active=True,
    ):
        unique_id = uuid.uuid4().hex
        admin_email = f"test-admin-{unique_id}@example.invalid"
        target_email = f"test-target-{unique_id}@example.invalid"
        reviewer_email = f"test-reviewer-{unique_id}@example.invalid"
        platform_admin_email = f"test-platform-admin-{unique_id}@example.invalid"

        with SessionLocal.begin() as session:
            admin = User(
                full_name="Test Company Admin",
                email=admin_email,
                hashed_password=hash_password(secrets.token_urlsafe(32)),
                system_role="user",
                is_active=admin_active,
            )
            target = User(
                full_name="Test Target Member",
                email=target_email,
                hashed_password=hash_password(secrets.token_urlsafe(32)),
                system_role="user",
                is_active=target_active,
            )
            platform_admin = User(
                full_name="Test Platform Admin",
                email=platform_admin_email,
                hashed_password=hash_password(secrets.token_urlsafe(32)),
                system_role="platform_admin",
                is_active=True,
            )
            reviewer = None
            users = [admin, target, platform_admin]
            if reviewer_role is not None:
                reviewer = User(
                    full_name="Test Unauthorized Reviewer",
                    email=reviewer_email,
                    hashed_password=hash_password(secrets.token_urlsafe(32)),
                    system_role="user",
                    is_active=True,
                )
                users.append(reviewer)
            session.add_all(users)
            session.flush()

            organization = Organization(
                name=f"Promotion Security Test {unique_id}",
                created_by=admin.id,
            )
            session.add(organization)
            session.flush()

            project = None
            if project_qs_assignment:
                project = Project(
                    organization_id=organization.id,
                    name=f"Project Role Test {unique_id}",
                    status="active",
                    created_by=admin.id,
                )
                session.add(project)
                session.flush()
                session.add(
                    ProjectMember(
                        project_id=project.id,
                        user_id=target.id,
                        project_role="qs",
                    )
                )

            memberships = [
                OrganizationMember(
                    organization_id=organization.id,
                    user_id=admin.id,
                    member_role=admin_role,
                )
            ]
            if target_is_member:
                memberships.append(
                    OrganizationMember(
                        organization_id=organization.id,
                        user_id=target.id,
                        member_role=target_role,
                    )
                )
            if reviewer is not None:
                memberships.append(
                    OrganizationMember(
                        organization_id=organization.id,
                        user_id=reviewer.id,
                        member_role=reviewer_role,
                    )
                )
            session.add_all(memberships)
            session.flush()

            scenario = {
                "organization_id": organization.id,
                "organization_ids": [organization.id],
                "admin_id": admin.id,
                "target_id": target.id,
                "platform_admin_id": platform_admin.id,
                "target_role": target_role,
                "target_is_member": target_is_member,
                "admin_token": create_access_token(admin.id),
                "platform_admin_token": create_access_token(platform_admin.id),
                "target_token": create_access_token(target.id),
                "reviewer_id": reviewer.id if reviewer is not None else None,
                "reviewer_token": (
                    create_access_token(reviewer.id) if reviewer is not None else None
                ),
                "project_id": project.id if project is not None else None,
                "project_ids": [project.id] if project is not None else [],
                "user_ids": [user.id for user in users],
            }

        created_scenarios.append(scenario)
        return scenario

    yield create_scenario

    for scenario in created_scenarios:
        try:
            workers = scenario.get("worker_threads", ())
            for worker in workers:
                worker.join(timeout=10)
            if any(worker.is_alive() for worker in workers):
                pytest.fail(
                    "Concurrent request workers did not stop; skipping unsafe cleanup.",
                    pytrace=False,
                )

            with SessionLocal.begin() as session:
                for organization_id in scenario["organization_ids"]:
                    session.execute(
                        delete(PromotionRequest).where(
                            PromotionRequest.organization_id == organization_id
                        )
                    )
                    session.execute(
                        delete(OrganizationMember).where(
                            OrganizationMember.organization_id == organization_id
                        )
                    )
                for project_id in scenario["project_ids"]:
                    session.execute(
                        delete(ProjectMember).where(
                            ProjectMember.project_id == project_id
                        )
                    )
                    session.execute(
                        delete(Project).where(Project.id == project_id)
                    )
                session.execute(
                    delete(Organization).where(
                        Organization.id.in_(scenario["organization_ids"])
                    )
                )
                session.execute(
                    delete(User).where(
                        User.id.in_(scenario["user_ids"])
                    )
                )
        except Exception:
            pytest.fail(
                "Could not clean up isolated promotion security test records.",
                pytrace=False,
            )


def _assert_direct_promotion_is_rejected(client, scenario):
    response = client.patch(
        f"/organizations/{scenario['organization_id']}"
        f"/members/{scenario['target_id']}/role",
        headers={"Authorization": f"Bearer {scenario['admin_token']}"},
        json={"member_role": "organization_admin"},
    )

    assert response.status_code == 403

    with SessionLocal() as session:
        membership = (
            session.query(OrganizationMember)
            .filter(
                OrganizationMember.organization_id == scenario["organization_id"],
                OrganizationMember.user_id == scenario["target_id"],
            )
            .one()
        )
        request_count = (
            session.query(PromotionRequest)
            .filter(
                PromotionRequest.organization_id == scenario["organization_id"],
                PromotionRequest.user_id == scenario["target_id"],
            )
            .count()
        )

    assert membership.member_role == scenario["target_role"]
    assert request_count == 0


def _promotion_request_path(scenario):
    return f"/organizations/{scenario['organization_id']}/promotion-requests"


def _promotion_state(scenario):
    with SessionLocal() as session:
        memberships = (
            session.query(OrganizationMember)
            .filter(
                OrganizationMember.organization_id == scenario["organization_id"]
            )
            .order_by(OrganizationMember.user_id)
            .all()
        )
        requests = (
            session.query(PromotionRequest)
            .filter(
                PromotionRequest.organization_id == scenario["organization_id"]
            )
            .order_by(PromotionRequest.id)
            .all()
        )

        return (
            tuple((item.user_id, item.member_role) for item in memberships),
            tuple(
                (
                    item.id,
                    item.user_id,
                    item.status,
                    item.reviewed_by,
                    item.reviewed_at,
                )
                for item in requests
            ),
        )


def _submit_promotion_request(client, scenario):
    return client.post(
        _promotion_request_path(scenario),
        headers={"Authorization": f"Bearer {scenario['target_token']}"},
    )


def _assert_request_created(response, scenario, initial_roles):
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "pending"
    assert isinstance(body["request_id"], int)

    membership_roles, requests = _promotion_state(scenario)
    assert membership_roles == initial_roles
    assert len(requests) == 1
    assert requests[0] == (
        body["request_id"],
        scenario["target_id"],
        "pending",
        None,
        None,
    )

    return body["request_id"]


def _create_pending_request(client, scenario):
    initial_roles, initial_requests = _promotion_state(scenario)
    assert initial_requests == ()
    response = _submit_promotion_request(client, scenario)
    return _assert_request_created(response, scenario, initial_roles)


def _set_user_active(user_id, is_active):
    with SessionLocal.begin() as session:
        user = session.get(User, user_id)
        assert user is not None
        user.is_active = is_active


def _read_user_active(user_id):
    with SessionLocal() as session:
        user = session.get(User, user_id)
        assert user is not None
        return user.is_active


def _add_admin_organization(scenario, add_another_active_admin=False):
    unique_id = uuid.uuid4().hex
    new_admin = None
    with SessionLocal.begin() as session:
        organization = Organization(
            name=f"Additional Admin Test {unique_id}",
            created_by=scenario["target_id"],
        )
        session.add(organization)
        session.flush()
        session.add(
            OrganizationMember(
                organization_id=organization.id,
                user_id=scenario["target_id"],
                member_role="organization_admin",
            )
        )

        if add_another_active_admin:
            new_admin = User(
                full_name="Additional Active Admin",
                email=f"additional-admin-{unique_id}@example.invalid",
                hashed_password=hash_password(secrets.token_urlsafe(32)),
                system_role="user",
                is_active=True,
            )
            session.add(new_admin)
            session.flush()
            session.add(
                OrganizationMember(
                    organization_id=organization.id,
                    user_id=new_admin.id,
                    member_role="organization_admin",
                )
            )

        organization_id = organization.id
        new_admin_id = new_admin.id if new_admin is not None else None

    scenario["organization_ids"].append(organization_id)
    if new_admin_id is not None:
        scenario["user_ids"].append(new_admin_id)
    return organization_id


def _all_organization_states(scenario):
    return tuple(
        (organization_id, _promotion_state({"organization_id": organization_id}))
        for organization_id in scenario["organization_ids"]
    )


def _set_platform_user_status(client, scenario, user_id, is_active):
    return client.patch(
        f"/platform-admin/users/{user_id}/status",
        headers={"Authorization": f"Bearer {scenario['platform_admin_token']}"},
        json={"is_active": is_active},
    )


def _valid_boq_workbook():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["item no", "description", "unit", "quantity", "rate"])
    sheet.append(["A-1", "Concrete foundation work", "m3", 1, 125.50])
    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


def _active_admin_ids(organization_id):
    with SessionLocal() as session:
        return tuple(
            session.query(User.id)
            .join(OrganizationMember, OrganizationMember.user_id == User.id)
            .filter(
                OrganizationMember.organization_id == organization_id,
                OrganizationMember.member_role == "organization_admin",
                User.is_active.is_(True),
            )
            .order_by(User.id)
            .all()
        )


def _run_concurrent_requests(scenario, operations):
    barrier = threading.Barrier(len(operations))
    results = queue.Queue()
    errors = queue.Queue()

    def run_one(index, operation):
        try:
            with TestClient(_create_test_app()) as worker_client:
                barrier.wait(timeout=10)
                response = operation(worker_client)
            results.put((index, response.status_code))
        except Exception as exc:
            errors.put(type(exc).__name__)
            barrier.abort()

    workers = [
        threading.Thread(
            target=run_one,
            args=(index, operation),
            name=f"admin-invariant-{index}",
            daemon=True,
        )
        for index, operation in enumerate(operations)
    ]
    scenario.setdefault("worker_threads", []).extend(workers)

    try:
        for worker in workers:
            worker.start()

        deadline = time.monotonic() + 40
        for worker in workers:
            worker.join(timeout=max(0, deadline - time.monotonic()))

        if any(worker.is_alive() for worker in workers):
            barrier.abort()
            for worker in workers:
                worker.join(timeout=10)

        assert not any(worker.is_alive() for worker in workers), (
            "Concurrent request workers exceeded the bounded wait."
        )
        assert errors.empty(), "A concurrent request worker failed."
        return tuple(
            status_code
            for _, status_code in sorted(
                results.get_nowait() for _ in range(results.qsize())
            )
        )
    finally:
        barrier.abort()
        for worker in workers:
            if worker.is_alive():
                worker.join(timeout=10)


def _review_promotion_request(
    client,
    scenario,
    request_id,
    action,
    token=None,
):
    return client.patch(
        f"/organizations/{scenario['organization_id']}"
        f"/promotion-requests/{request_id}/{action}",
        headers={
            "Authorization": f"Bearer {token or scenario['admin_token']}"
        },
    )


def _assert_review_state(scenario, request_id, status, reviewer_id, role):
    membership_roles, requests = _promotion_state(scenario)
    expected_roles = tuple(
        (user_id, role if user_id == scenario["target_id"] else member_role)
        for user_id, member_role in membership_roles
    )
    assert membership_roles == expected_roles
    assert len(requests) == 1

    request = requests[0]
    assert request[:4] == (
        request_id,
        scenario["target_id"],
        status,
        reviewer_id,
    )
    assert request[4] is not None
    return membership_roles, requests


def test_staff_can_submit_promotion_request(client, promotion_scenario_factory):
    scenario = promotion_scenario_factory("staff")
    initial_roles, initial_requests = _promotion_state(scenario)
    assert initial_requests == ()

    response = _submit_promotion_request(client, scenario)

    _assert_request_created(response, scenario, initial_roles)


def test_qs_can_submit_promotion_request(client, promotion_scenario_factory):
    scenario = promotion_scenario_factory("qs")
    initial_roles, initial_requests = _promotion_state(scenario)
    assert initial_requests == ()

    response = _submit_promotion_request(client, scenario)

    _assert_request_created(response, scenario, initial_roles)


def test_company_admin_cannot_submit_promotion_request(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")
    initial_state = _promotion_state(scenario)
    assert initial_state[1] == ()

    response = _submit_promotion_request(client, scenario)

    assert response.status_code == 403
    assert _promotion_state(scenario) == initial_state


def test_non_member_cannot_submit_promotion_request(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("staff", target_is_member=False)
    initial_state = _promotion_state(scenario)
    assert initial_state[1] == ()
    assert all(user_id != scenario["target_id"] for user_id, _ in initial_state[0])

    response = _submit_promotion_request(client, scenario)

    assert response.status_code == 403
    assert _promotion_state(scenario) == initial_state


def test_pending_promotion_request_cannot_be_submitted_twice(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("qs")
    initial_roles, initial_requests = _promotion_state(scenario)
    assert initial_requests == ()

    first_response = _submit_promotion_request(client, scenario)
    _assert_request_created(first_response, scenario, initial_roles)

    second_response = _submit_promotion_request(client, scenario)

    assert second_response.status_code == 409
    membership_roles, requests = _promotion_state(scenario)
    assert membership_roles == initial_roles
    assert requests == (
        (
            first_response.json()["request_id"],
            scenario["target_id"],
            "pending",
            None,
            None,
        ),
    )


def test_direct_staff_to_company_admin_promotion_is_forbidden(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("staff")
    _assert_direct_promotion_is_rejected(client, scenario)


def test_direct_qs_to_company_admin_promotion_is_forbidden(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("qs")
    _assert_direct_promotion_is_rejected(client, scenario)


@pytest.mark.parametrize("requester_role", ["staff", "qs"])
def test_company_admin_can_approve_staff_or_qs_request(
    client,
    promotion_scenario_factory,
    requester_role,
):
    scenario = promotion_scenario_factory(requester_role)
    request_id = _create_pending_request(client, scenario)

    response = _review_promotion_request(
        client,
        scenario,
        request_id,
        "approve",
    )

    assert response.status_code == 200
    assert response.json()["request_id"] == request_id
    assert response.json()["status"] == "approved"
    _assert_review_state(
        scenario,
        request_id,
        "approved",
        scenario["admin_id"],
        "organization_admin",
    )


def test_company_admin_can_reject_pending_request(client, promotion_scenario_factory):
    scenario = promotion_scenario_factory("staff")
    request_id = _create_pending_request(client, scenario)

    response = _review_promotion_request(
        client,
        scenario,
        request_id,
        "reject",
    )

    assert response.status_code == 200
    assert response.json()["request_id"] == request_id
    assert response.json()["status"] == "rejected"
    _assert_review_state(
        scenario,
        request_id,
        "rejected",
        scenario["admin_id"],
        "staff",
    )


@pytest.mark.parametrize("reviewer_role", ["staff", "qs"])
def test_non_admin_member_cannot_approve_another_members_request(
    client,
    promotion_scenario_factory,
    reviewer_role,
):
    scenario = promotion_scenario_factory("staff", reviewer_role=reviewer_role)
    request_id = _create_pending_request(client, scenario)
    pending_state = _promotion_state(scenario)

    response = _review_promotion_request(
        client,
        scenario,
        request_id,
        "approve",
        token=scenario["reviewer_token"],
    )

    assert response.status_code == 403
    assert _promotion_state(scenario) == pending_state


def test_requester_cannot_approve_own_pending_request(client, promotion_scenario_factory):
    scenario = promotion_scenario_factory("qs")
    request_id = _create_pending_request(client, scenario)
    pending_state = _promotion_state(scenario)

    response = _review_promotion_request(
        client,
        scenario,
        request_id,
        "approve",
        token=scenario["target_token"],
    )

    assert response.status_code == 403
    assert _promotion_state(scenario) == pending_state


def test_already_reviewed_request_cannot_be_reviewed_again(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("qs")
    request_id = _create_pending_request(client, scenario)

    first_response = _review_promotion_request(
        client,
        scenario,
        request_id,
        "reject",
    )

    assert first_response.status_code == 200
    assert first_response.json()["status"] == "rejected"
    reviewed_state = _promotion_state(scenario)
    _assert_review_state(
        scenario,
        request_id,
        "rejected",
        scenario["admin_id"],
        "qs",
    )

    second_response = _review_promotion_request(
        client,
        scenario,
        request_id,
        "approve",
    )

    assert second_response.status_code == 409
    assert _promotion_state(scenario) == reviewed_state


def test_inactive_requester_cannot_be_approved(client, promotion_scenario_factory):
    scenario = promotion_scenario_factory("staff")
    request_id = _create_pending_request(client, scenario)
    _set_user_active(scenario["target_id"], False)
    pending_state = _promotion_state(scenario)

    response = _review_promotion_request(
        client,
        scenario,
        request_id,
        "approve",
    )

    assert response.status_code == 409
    assert _promotion_state(scenario) == pending_state
    assert _read_user_active(scenario["target_id"]) is False


def test_company_admin_can_reject_inactive_requester(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("qs")
    request_id = _create_pending_request(client, scenario)
    _set_user_active(scenario["target_id"], False)

    response = _review_promotion_request(
        client,
        scenario,
        request_id,
        "reject",
    )

    assert response.status_code == 200
    assert response.json()["request_id"] == request_id
    assert response.json()["status"] == "rejected"
    _assert_review_state(
        scenario,
        request_id,
        "rejected",
        scenario["admin_id"],
        "qs",
    )
    assert _read_user_active(scenario["target_id"]) is False


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_cross_organization_admin_cannot_review_request(
    client,
    promotion_scenario_factory,
    action,
):
    other_organization = promotion_scenario_factory("staff")
    request_scenario = promotion_scenario_factory("qs")
    request_id = _create_pending_request(client, request_scenario)
    other_organization_state = _promotion_state(other_organization)
    pending_state = _promotion_state(request_scenario)

    response = _review_promotion_request(
        client,
        request_scenario,
        request_id,
        action,
        token=other_organization["admin_token"],
    )

    assert response.status_code == 403
    assert _promotion_state(request_scenario) == pending_state
    assert _promotion_state(other_organization) == other_organization_state


def test_cross_organization_admin_cannot_change_member_role(
    client,
    promotion_scenario_factory,
):
    other_organization = promotion_scenario_factory("staff")
    target_organization = promotion_scenario_factory("qs")
    other_organization_state = _promotion_state(other_organization)
    initial_state = _promotion_state(target_organization)

    response = client.patch(
        f"/organizations/{target_organization['organization_id']}"
        f"/members/{target_organization['target_id']}/role",
        headers={
            "Authorization": f"Bearer {other_organization['admin_token']}"
        },
        json={"member_role": "organization_admin"},
    )

    assert response.status_code == 403
    assert _promotion_state(target_organization) == initial_state
    assert _promotion_state(other_organization) == other_organization_state


@pytest.mark.parametrize("requester_role", ["staff", "qs"])
def test_rejected_requester_can_submit_again_without_changing_old_request(
    client,
    promotion_scenario_factory,
    requester_role,
):
    scenario = promotion_scenario_factory(requester_role)
    original_request_id = _create_pending_request(client, scenario)

    rejection = _review_promotion_request(
        client,
        scenario,
        original_request_id,
        "reject",
    )
    assert rejection.status_code == 200
    rejected_state = _promotion_state(scenario)
    original_request = rejected_state[1][0]
    assert original_request[:4] == (
        original_request_id,
        scenario["target_id"],
        "rejected",
        scenario["admin_id"],
    )
    assert original_request[4] is not None

    resubmission = _submit_promotion_request(client, scenario)

    assert resubmission.status_code == 200
    new_request_id = resubmission.json()["request_id"]
    membership_roles, requests = _promotion_state(scenario)
    assert membership_roles == rejected_state[0]
    assert len(requests) == 2
    requests_by_id = {request[0]: request for request in requests}
    assert requests_by_id[original_request_id] == original_request
    assert requests_by_id[new_request_id] == (
        new_request_id,
        scenario["target_id"],
        "pending",
        None,
        None,
    )
    assert sum(request[2] == "pending" for request in requests) == 1


def test_concurrent_duplicate_submissions_create_one_pending_request(
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("qs")
    initial_roles, initial_requests = _promotion_state(scenario)
    assert initial_requests == ()

    statuses = _run_concurrent_requests(
        scenario,
        [
            lambda client: _submit_promotion_request(client, scenario),
            lambda client: _submit_promotion_request(client, scenario),
        ],
    )
    assert sorted(statuses) == [200, 409]

    membership_roles, requests = _promotion_state(scenario)
    assert membership_roles == initial_roles
    assert len(requests) == 1
    assert requests[0][1:] == (
        scenario["target_id"],
        "pending",
        None,
        None,
    )


def test_admin_can_be_demoted_while_another_active_admin_remains(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")

    response = client.patch(
        f"/organizations/{scenario['organization_id']}"
        f"/members/{scenario['target_id']}/role",
        headers={"Authorization": f"Bearer {scenario['admin_token']}"},
        json={"member_role": "qs"},
    )

    assert response.status_code == 200
    assert response.json()["member_role"] == "qs"
    with SessionLocal() as session:
        target_membership = session.query(OrganizationMember).filter_by(
            organization_id=scenario["organization_id"],
            user_id=scenario["target_id"],
        ).one()
        remaining_admin_membership = session.query(OrganizationMember).filter_by(
            organization_id=scenario["organization_id"],
            user_id=scenario["admin_id"],
        ).one()
        remaining_admin = session.get(User, scenario["admin_id"])

        assert target_membership.member_role == "qs"
        assert remaining_admin_membership.member_role == "organization_admin"
        assert remaining_admin.is_active is True


def test_project_qs_permission_is_unchanged_after_organization_promotion(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory(
        "staff",
        project_qs_assignment=True,
    )
    preview_path = f"/boq/projects/{scenario['project_id']}/import/preview"
    target_headers = {
        "Authorization": f"Bearer {scenario['target_token']}"
    }
    workbook_data = _valid_boq_workbook()

    before_promotion = client.post(
        preview_path,
        headers=target_headers,
        files={"file": ("project-role.xlsx", workbook_data)},
    )
    assert before_promotion.status_code == 200

    request_id = _create_pending_request(client, scenario)
    approval = _review_promotion_request(
        client,
        scenario,
        request_id,
        "approve",
    )
    assert approval.status_code == 200

    after_promotion = client.post(
        preview_path,
        headers=target_headers,
        files={"file": ("project-role.xlsx", workbook_data)},
    )
    assert after_promotion.status_code == 200

    with SessionLocal() as session:
        organization_membership = session.query(OrganizationMember).filter_by(
            organization_id=scenario["organization_id"],
            user_id=scenario["target_id"],
        ).one()
        project_membership = session.query(ProjectMember).filter_by(
            project_id=scenario["project_id"],
            user_id=scenario["target_id"],
        ).one()

        assert organization_membership.member_role == "organization_admin"
        assert project_membership.project_role == "qs"


def test_sole_active_admin_self_demotion_is_forbidden(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("staff")
    initial_state = _promotion_state(scenario)

    response = client.patch(
        f"/organizations/{scenario['organization_id']}"
        f"/members/{scenario['admin_id']}/role",
        headers={"Authorization": f"Bearer {scenario['admin_token']}"},
        json={"member_role": "qs"},
    )

    assert response.status_code == 403
    assert _promotion_state(scenario) == initial_state
    assert _active_admin_ids(scenario["organization_id"]) == ((scenario["admin_id"],),)


def test_inactive_admin_does_not_count_as_an_active_successor(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory(
        "organization_admin",
        admin_active=False,
    )
    initial_state = _promotion_state(scenario)

    response = _set_platform_user_status(
        client,
        scenario,
        scenario["target_id"],
        False,
    )

    assert response.status_code == 409
    assert _promotion_state(scenario) == initial_state
    assert _read_user_active(scenario["admin_id"]) is False
    assert _read_user_active(scenario["target_id"]) is True
    assert _active_admin_ids(scenario["organization_id"]) == ((scenario["target_id"],),)


def test_platform_admin_cannot_deactivate_the_only_active_company_admin(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory(
        "organization_admin",
        admin_role="staff",
    )
    initial_state = _promotion_state(scenario)

    response = _set_platform_user_status(
        client,
        scenario,
        scenario["target_id"],
        False,
    )

    assert response.status_code == 409
    assert _promotion_state(scenario) == initial_state
    assert _read_user_active(scenario["target_id"]) is True
    assert _active_admin_ids(scenario["organization_id"]) == ((scenario["target_id"],),)


def test_platform_admin_deactivation_succeeds_when_another_active_admin_remains(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")

    response = _set_platform_user_status(
        client,
        scenario,
        scenario["target_id"],
        False,
    )

    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert _read_user_active(scenario["target_id"]) is False
    assert _read_user_active(scenario["admin_id"]) is True
    assert _active_admin_ids(scenario["organization_id"]) == ((scenario["admin_id"],),)


def test_non_admin_user_deactivation_remains_functional(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("staff")
    initial_memberships = _promotion_state(scenario)[0]

    response = _set_platform_user_status(
        client,
        scenario,
        scenario["target_id"],
        False,
    )

    assert response.status_code == 200
    assert _read_user_active(scenario["target_id"]) is False
    assert _promotion_state(scenario)[0] == initial_memberships
    assert _active_admin_ids(scenario["organization_id"]) == ((scenario["admin_id"],),)


def test_multi_org_admin_deactivation_is_blocked_if_any_org_loses_its_admin(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")
    _add_admin_organization(scenario)
    initial_states = _all_organization_states(scenario)

    response = _set_platform_user_status(
        client,
        scenario,
        scenario["target_id"],
        False,
    )

    assert response.status_code == 409
    assert _all_organization_states(scenario) == initial_states
    assert _read_user_active(scenario["target_id"]) is True
    assert all(
        _active_admin_ids(organization_id)
        for organization_id in scenario["organization_ids"]
    )


def test_multi_org_admin_deactivation_succeeds_when_all_orgs_keep_an_admin(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")
    extra_organization_id = _add_admin_organization(
        scenario,
        add_another_active_admin=True,
    )

    response = _set_platform_user_status(
        client,
        scenario,
        scenario["target_id"],
        False,
    )

    assert response.status_code == 200
    assert _read_user_active(scenario["target_id"]) is False
    assert _active_admin_ids(scenario["organization_id"]) == ((scenario["admin_id"],),)
    assert len(_active_admin_ids(extra_organization_id)) == 1
    assert all(
        scenario["target_id"] not in {row[0] for row in _active_admin_ids(org_id)}
        for org_id in scenario["organization_ids"]
    )


def test_inactive_admin_token_cannot_change_roles_after_deactivation(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")
    deactivation = _set_platform_user_status(
        client,
        scenario,
        scenario["admin_id"],
        False,
    )
    assert deactivation.status_code == 200
    state_after_deactivation = _promotion_state(scenario)

    response = client.patch(
        f"/organizations/{scenario['organization_id']}"
        f"/members/{scenario['target_id']}/role",
        headers={"Authorization": f"Bearer {scenario['admin_token']}"},
        json={"member_role": "qs"},
    )

    assert response.status_code == 403
    assert _promotion_state(scenario) == state_after_deactivation
    assert _read_user_active(scenario["admin_id"]) is False
    assert _active_admin_ids(scenario["organization_id"]) == ((scenario["target_id"],),)


def test_stale_admin_role_cannot_change_roles_after_demotion(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")
    demotion = client.patch(
        f"/organizations/{scenario['organization_id']}"
        f"/members/{scenario['target_id']}/role",
        headers={"Authorization": f"Bearer {scenario['admin_token']}"},
        json={"member_role": "qs"},
    )
    assert demotion.status_code == 200
    state_after_demotion = _promotion_state(scenario)

    stale_actor_response = client.patch(
        f"/organizations/{scenario['organization_id']}"
        f"/members/{scenario['admin_id']}/role",
        headers={"Authorization": f"Bearer {scenario['target_token']}"},
        json={"member_role": "qs"},
    )

    assert stale_actor_response.status_code == 403
    assert _promotion_state(scenario) == state_after_demotion


def test_concurrent_mutual_admin_demotion_preserves_one_active_admin(
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")
    organization_id = scenario["organization_id"]

    statuses = _run_concurrent_requests(
        scenario,
        [
            lambda client: client.patch(
                f"/organizations/{organization_id}/members/{scenario['target_id']}/role",
                headers={"Authorization": f"Bearer {scenario['admin_token']}"},
                json={"member_role": "qs"},
            ),
            lambda client: client.patch(
                f"/organizations/{organization_id}/members/{scenario['admin_id']}/role",
                headers={"Authorization": f"Bearer {scenario['target_token']}"},
                json={"member_role": "qs"},
            ),
        ],
    )

    assert sorted(statuses) == [200, 403]
    assert len(_active_admin_ids(organization_id)) == 1


def test_concurrent_admin_demotion_and_deactivation_preserve_active_admin(
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")
    organization_id = scenario["organization_id"]

    statuses = _run_concurrent_requests(
        scenario,
        [
            lambda client: client.patch(
                f"/organizations/{organization_id}/members/{scenario['target_id']}/role",
                headers={"Authorization": f"Bearer {scenario['admin_token']}"},
                json={"member_role": "qs"},
            ),
            lambda client: _set_platform_user_status(
                client,
                scenario,
                scenario["admin_id"],
                False,
            ),
        ],
    )

    assert tuple(statuses) in {(200, 409), (403, 200)}
    assert len(_active_admin_ids(organization_id)) >= 1
    if statuses == (200, 409):
        assert _read_user_active(scenario["admin_id"]) is True
        assert _promotion_state(scenario)[0] == (
            (scenario["admin_id"], "organization_admin"),
            (scenario["target_id"], "qs"),
        )
    else:
        assert _read_user_active(scenario["admin_id"]) is False
        assert _promotion_state(scenario)[0] == (
            (scenario["admin_id"], "organization_admin"),
            (scenario["target_id"], "organization_admin"),
        )


def test_concurrent_admin_deactivation_preserves_one_active_admin(
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("organization_admin")
    organization_id = scenario["organization_id"]

    statuses = _run_concurrent_requests(
        scenario,
        [
            lambda client: _set_platform_user_status(
                client,
                scenario,
                scenario["admin_id"],
                False,
            ),
            lambda client: _set_platform_user_status(
                client,
                scenario,
                scenario["target_id"],
                False,
            ),
        ],
    )

    assert sorted(statuses) == [200, 409]
    active_admins = _active_admin_ids(organization_id)
    assert len(active_admins) == 1
    assert _read_user_active(active_admins[0][0]) is True


def test_organization_creation_racing_with_deactivation_preserves_invariant(
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("staff")
    initial_states = _all_organization_states(scenario)
    organization_name = f"Concurrent Organization {uuid.uuid4().hex}"
    created_organization_ids = queue.Queue()

    def create_organization(client):
        response = client.post(
            "/organizations/",
            headers={"Authorization": f"Bearer {scenario['target_token']}"},
            json={"name": organization_name},
        )
        if response.status_code == 201:
            organization_id = response.json()["id"]
            created_organization_ids.put(organization_id)
            scenario["organization_ids"].append(organization_id)
        return response

    statuses = _run_concurrent_requests(
        scenario,
        [
            create_organization,
            lambda client: _set_platform_user_status(
                client,
                scenario,
                scenario["target_id"],
                False,
            ),
        ],
    )

    created_ids = [
        created_organization_ids.get_nowait()
        for _ in range(created_organization_ids.qsize())
    ]
    assert tuple(statuses) in {(201, 409), (403, 200)}
    if created_ids:
        assert _read_user_active(scenario["target_id"]) is True
        assert _promotion_state(scenario)[0] == initial_states[0][1][0]
        for organization_id in created_ids:
            membership_roles, requests = _promotion_state(
                {"organization_id": organization_id}
            )
            assert membership_roles == ((scenario["target_id"], "organization_admin"),)
            assert requests == ()
            assert _active_admin_ids(organization_id) == ((scenario["target_id"],),)
    else:
        assert _read_user_active(scenario["target_id"]) is False
        assert _all_organization_states(scenario) == initial_states


def test_promotion_approval_racing_with_admin_deactivation_preserves_invariant(
    client,
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("staff")
    request_id = _create_pending_request(client, scenario)
    organization_id = scenario["organization_id"]

    statuses = _run_concurrent_requests(
        scenario,
        [
            lambda worker_client: _review_promotion_request(
                worker_client,
                scenario,
                request_id,
                "approve",
            ),
            lambda worker_client: _set_platform_user_status(
                worker_client,
                scenario,
                scenario["admin_id"],
                False,
            ),
        ],
    )

    assert tuple(statuses) in {(200, 200), (200, 409)}
    assert len(_active_admin_ids(organization_id)) >= 1
    _, requests = _promotion_state(scenario)
    assert requests[0][2] == "approved"
    assert requests[0][3] == scenario["admin_id"]
    assert requests[0][4] is not None
    membership_roles, _ = _promotion_state(scenario)
    assert (scenario["target_id"], "organization_admin") in membership_roles


class _FakeScalarResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _FakeLockConnection:
    def __init__(self, acquire_result=1, acquire_error=None, release_error=None):
        self.acquire_result = acquire_result
        self.acquire_error = acquire_error
        self.release_error = release_error
        self.invalidated = False
        self.invalidations = 0
        self.statements = []
        self.events = []
        self.closed = False

    def detach(self):
        self.events.append("detach")

    def execute(self, statement, parameters=None):
        sql = str(statement)
        self.statements.append(sql)
        if "GET_LOCK" in sql:
            self.events.append("acquire")
            if self.acquire_error is not None:
                raise self.acquire_error
            return _FakeScalarResult(self.acquire_result)
        if "RELEASE_LOCK" in sql:
            self.events.append("release")
            if self.release_error is not None:
                raise self.release_error
            return _FakeScalarResult(1)
        raise AssertionError("Unexpected lock statement.")

    def invalidate(self):
        self.events.append("invalidate")
        self.invalidated = True
        self.invalidations += 1

    def commit(self):
        self.events.append("connection_commit")


class _FakeLockSession:
    def __init__(self, connection):
        self.connection_value = connection
        self.events = []

    def rollback(self):
        self.events.append("rollback")

    def connection(self):
        self.events.append("session_connection")
        return self.connection_value


@pytest.mark.parametrize("failure_mode", ["timeout", "uncertain_error"])
def test_admin_lock_failed_acquisition_invalidates_without_closing_session_connection(
    failure_mode,
):
    from app.services.admin_invariant import active_admin_invariant_lock

    connection = (
        _FakeLockConnection(acquire_result=0)
        if failure_mode == "timeout"
        else _FakeLockConnection(acquire_error=RuntimeError("connection lost"))
    )
    session = _FakeLockSession(connection)

    with pytest.raises(HTTPException) as error:
        with active_admin_invariant_lock(session):
            pytest.fail("The protected block must not run after failed acquisition.")

    assert error.value.status_code == 503
    assert connection.invalidated is True
    assert connection.closed is False
    assert len(connection.statements) == 1
    assert "GET_LOCK" in connection.statements[0]
    assert session.events[0] == "rollback"
    assert connection.events.index("detach") < connection.events.index("acquire")


def test_admin_lock_loss_invalidates_and_never_releases_on_another_connection():
    from app.services.admin_invariant import active_admin_invariant_lock

    connection = _FakeLockConnection()
    session = _FakeLockSession(connection)

    with pytest.raises(HTTPException) as error:
        with active_admin_invariant_lock(session):
            connection.invalidated = True

    assert error.value.status_code == 503
    assert connection.invalidated is True
    assert len(connection.statements) == 1
    assert "GET_LOCK" in connection.statements[0]


def test_admin_lock_rolls_back_before_release_on_failed_mutation():
    from app.services.admin_invariant import active_admin_invariant_lock

    connection = _FakeLockConnection()
    session = _FakeLockSession(connection)

    with pytest.raises(ValueError, match="expected test failure"):
        with active_admin_invariant_lock(session):
            raise ValueError("expected test failure")

    assert session.events == ["rollback", "session_connection", "rollback"]
    assert connection.events.index("release") > 0
    assert connection.events[-1] == "connection_commit"
    assert connection.closed is False


def test_admin_lock_release_failure_after_commit_is_logged_and_not_reported_as_rollback(
    caplog,
):
    from app.services.admin_invariant import active_admin_invariant_lock

    connection = _FakeLockConnection(release_error=RuntimeError("release failed"))
    session = _FakeLockSession(connection)

    with active_admin_invariant_lock(session) as lock_state:
        lock_state["committed"] = True

    assert connection.invalidated is True
    assert connection.closed is False
    assert "Admin-lock release failed after a confirmed commit" in caplog.text


def test_admin_lock_release_failure_before_commit_invalidates_and_fails_closed():
    from app.services.admin_invariant import active_admin_invariant_lock

    connection = _FakeLockConnection(release_error=RuntimeError("release failed"))
    session = _FakeLockSession(connection)

    with pytest.raises(HTTPException) as error:
        with active_admin_invariant_lock(session):
            pass

    assert error.value.status_code == 503
    assert connection.invalidated is True
    assert connection.closed is False


def test_guarded_session_commit_persists_on_the_lock_owning_connection(
    promotion_scenario_factory,
):
    scenario = promotion_scenario_factory("staff")
    app = FastAPI()

    @app.post("/test/guarded-commit")
    def guarded_commit(db: Session = Depends(get_db)):
        with active_admin_invariant_lock(db) as lock_state:
            assert db.connection() is lock_state["connection"]
            session_connection_id = db.execute(
                text("SELECT CONNECTION_ID()")
            ).scalar_one()
            lock_connection_id = lock_state["connection"].execute(
                text("SELECT CONNECTION_ID()")
            ).scalar_one()
            assert session_connection_id == lock_connection_id
            user = lock_users(db, [scenario["target_id"]])[scenario["target_id"]]
            user.full_name = f"Committed {uuid.uuid4().hex}"
            persisted_name = user.full_name
            db.commit()
            lock_state["committed"] = True
            return {"user_id": user.id, "full_name": persisted_name}

    with TestClient(app) as guarded_client:
        response = guarded_client.post("/test/guarded-commit")

    assert response.status_code == 200
    with SessionLocal() as session:
        persisted_user = session.get(User, scenario["target_id"])
        assert persisted_user.full_name == response.json()["full_name"]

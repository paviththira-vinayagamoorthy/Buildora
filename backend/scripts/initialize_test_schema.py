import importlib
import importlib.util
import sys
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

bootstrap_path = BACKEND_ROOT / "tests" / "conftest.py"
bootstrap_spec = importlib.util.spec_from_file_location(
    "buildora_test_bootstrap",
    bootstrap_path,
)
if bootstrap_spec is None or bootstrap_spec.loader is None:
    raise RuntimeError("Could not load the test database safety bootstrap.")

bootstrap = importlib.util.module_from_spec(bootstrap_spec)
try:
    bootstrap_spec.loader.exec_module(bootstrap)
except Exception:
    raise RuntimeError("The test database safety bootstrap failed.") from None

from sqlalchemy import inspect, text


model_modules = (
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

for module_name in model_modules:
    importlib.import_module(module_name)

from app.database import Base, engine


expected_tables = {
    "boqs",
    "boq_items",
    "certificates",
    "documents",
    "invitations",
    "monthly_reports",
    "organization_email_verifications",
    "organization_members",
    "organization_subscriptions",
    "organization_verification_documents",
    "organization_verification_reviews",
    "organizations",
    "password_reset_tokens",
    "payments",
    "project_members",
    "projects",
    "promotion_requests",
    "report_comments",
    "site_updates",
    "subscription_plans",
    "users",
    "valuations",
    "valuation_items",
    "variations",
}

if set(Base.metadata.tables) != expected_tables:
    raise RuntimeError("The registered SQLAlchemy model tables do not match expectations.")

url = engine.url
if (
    url.drivername != "mysql+pymysql"
    or url.host != "127.0.0.1"
    or url.port != 3307
    or url.database != "buildora_test"
    or url.username != "buildora_test_user"
):
    raise RuntimeError("The configured engine is not the approved test database.")

try:
    with engine.connect() as connection:
        database, account, server_port = connection.execute(
            text("SELECT DATABASE(), CURRENT_USER(), @@port")
        ).one()

        if (
            database != "buildora_test"
            or account != "buildora_test_user@127.0.0.1"
            or int(server_port) != 3307
        ):
            raise RuntimeError("The connected database identity is not approved.")

        Base.metadata.create_all(bind=connection, checkfirst=True)
        connection.commit()

        existing_tables = set(inspect(connection).get_table_names())
        if not expected_tables.issubset(existing_tables):
            raise RuntimeError("The test schema is incomplete.")
except Exception:
    raise RuntimeError("Test schema initialization or verification failed safely.") from None

print(f"Test schema initialized: {database} ({len(expected_tables)} tables).")

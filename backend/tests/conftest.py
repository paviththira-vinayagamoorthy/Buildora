import importlib
import os
import re
import sys
import tempfile


if any(name == "app" or name.startswith("app.") for name in sys.modules):
    raise RuntimeError("Application modules were imported before test bootstrap.")

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


_EXPECTED_HOST = "127.0.0.1"
_EXPECTED_PORT = 3307
_EXPECTED_DATABASE = "buildora_test"
_EXPECTED_USERNAME = "buildora_test_user"
_ALLOWED_DATABASE_PRIVILEGES = {
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "CREATE",
    "ALTER",
    "INDEX",
    "REFERENCES",
}


def _fail(message):
    raise RuntimeError(message) from None


def _parse_test_url():
    value = os.environ.get("BUILDORA_TEST_DATABASE_URL")
    if not value:
        _fail("BUILDORA_TEST_DATABASE_URL must be set explicitly.")

    try:
        url = make_url(value)
    except Exception:
        _fail("BUILDORA_TEST_DATABASE_URL is not a valid SQLAlchemy URL.")

    if (
        url.drivername != "mysql+pymysql"
        or url.host != _EXPECTED_HOST
        or url.port != _EXPECTED_PORT
        or url.database != _EXPECTED_DATABASE
        or url.username != _EXPECTED_USERNAME
        or not url.password
        or url.query
    ):
        _fail("BUILDORA_TEST_DATABASE_URL does not match the approved test database.")

    return url


def _check_grants(grants):
    if not grants:
        _fail("The test database account has no verifiable grants.")

    has_test_database_grant = False
    for grant in grants:
        if re.search(r"\bWITH\s+GRANT\s+OPTION\b", grant, re.IGNORECASE):
            _fail("The test database account has unexpected grant privileges.")

        match = re.match(
            r"^\s*GRANT\s+(.+?)\s+ON\s+(.+?)\s+TO\s+",
            grant,
            re.IGNORECASE,
        )
        if not match:
            _fail("The test database account has an unverifiable grant.")

        privileges = {
            item.strip().upper()
            for item in match.group(1).replace("`", "").split(",")
        }
        scope = re.sub(r"[`\s]", "", match.group(2)).casefold()

        if scope == "*.*" and privileges == {"USAGE"}:
            continue

        if scope != f"{_EXPECTED_DATABASE}.*":
            _fail("The test database account has grants outside the approved database.")

        if privileges == {"ALL PRIVILEGES"}:
            has_test_database_grant = True
            continue

        if not privileges or not privileges.issubset(_ALLOWED_DATABASE_PRIVILEGES):
            _fail("The test database account has unexpected database privileges.")
        has_test_database_grant = True

    if not has_test_database_grant:
        _fail("The test database account has no grant on the approved database.")


def _validate_database(url):
    validation_engine = None
    try:
        validation_engine = create_engine(
            url,
            pool_pre_ping=True,
            hide_parameters=True,
        )
        with validation_engine.connect() as connection:
            database, account, server_port = connection.execute(
                text("SELECT DATABASE(), CURRENT_USER(), @@port")
            ).one()

            if database != _EXPECTED_DATABASE:
                _fail("The database server selected an unexpected database.")
            if account != f"{_EXPECTED_USERNAME}@{_EXPECTED_HOST}":
                _fail("The database server authenticated an unexpected account.")
            if int(server_port) != _EXPECTED_PORT:
                _fail("The database server reported an unexpected port.")

            grants = connection.exec_driver_sql(
                "SHOW GRANTS FOR CURRENT_USER()"
            ).scalars().all()
            _check_grants(grants)
    except RuntimeError:
        raise
    except Exception:
        _fail("Could not safely validate the dedicated test database.")
    finally:
        if validation_engine is not None:
            try:
                validation_engine.dispose()
            except Exception:
                _fail("Could not safely close the test database validation connection.")


def _same_url(left, right):
    return (
        left.drivername == right.drivername
        and left.username == right.username
        and left.password == right.password
        and left.host == right.host
        and left.port == right.port
        and left.database == right.database
        and left.query == right.query
    )


def _bootstrap_application(url):
    safe_environment = {
        "DATABASE_URL": url.render_as_string(hide_password=False),
        "SECRET_KEY": "buildora-test-only-secret-key-32-bytes",
        "ALGORITHM": "HS256",
        "ACCESS_TOKEN_EXPIRE_MINUTES": "5",
        "REFRESH_TOKEN_EXPIRE_DAYS": "1",
        "GOOGLE_CLIENT_ID": "buildora-test-client-id",
        "FRONTEND_URL": "http://localhost:5173",
        "SMTP_HOST": "",
        "SMTP_PORT": "587",
        "SMTP_USERNAME": "",
        "SMTP_PASSWORD": "",
        "SMTP_FROM_EMAIL": "",
        "SMTP_FROM_NAME": "Buildora Test",
        "SMTP_SECURITY": "starttls",
        "SMTP_TIMEOUT_SECONDS": "1",
        "GROQ_API_KEY": "",
        "COMPANY_EMAIL_TOKEN_EXPIRE_MINUTES": "5",
        "STRIPE_SECRET_KEY": "",
        "STRIPE_WEBHOOK_SECRET": "",
    }

    original_cwd = os.getcwd()
    isolated_cwd = tempfile.TemporaryDirectory(prefix="buildora-test-bootstrap-")
    try:
        os.chdir(isolated_cwd.name)
        os.environ.update(safe_environment)

        if any(name == "app" or name.startswith("app.") for name in sys.modules):
            _fail("Application modules were imported before test bootstrap.")

        try:
            settings_module = importlib.import_module("app.config.settings")
            database_module = importlib.import_module("app.database")
        except Exception:
            _fail("Application settings or database could not be initialized safely.")

        try:
            configured_url = make_url(settings_module.settings.DATABASE_URL)
        except Exception:
            _fail("Application settings resolved an invalid database URL.")

        if not _same_url(configured_url, url) or not _same_url(
            database_module.engine.url, url
        ):
            _fail("Application settings or engine do not match the validated test database.")

        if (
            settings_module.settings.SECRET_KEY != safe_environment["SECRET_KEY"]
            or settings_module.settings.GOOGLE_CLIENT_ID
            != safe_environment["GOOGLE_CLIENT_ID"]
            or settings_module.settings.SMTP_PASSWORD.get_secret_value() != ""
            or settings_module.settings.GROQ_API_KEY.get_secret_value() != ""
            or settings_module.settings.stripe_secret_key != ""
            or settings_module.settings.stripe_webhook_secret != ""
        ):
            _fail("Application settings did not resolve to explicit test-safe values.")

        if "app.main" in sys.modules:
            _fail("app.main was imported before database validation completed.")
    finally:
        os.chdir(original_cwd)
        isolated_cwd.cleanup()


_test_database_url = _parse_test_url()
_validate_database(_test_database_url)
_bootstrap_application(_test_database_url)

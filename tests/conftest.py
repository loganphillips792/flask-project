"""Fixtures for integration tests that run against a real, throwaway Postgres.

Testcontainers starts a Postgres container for the run on a random free port, so
tests never share a server with the development database in compose.yaml.

app/database.py binds `db` to DATABASE_URL when it is imported, and test
modules import app.models at collection time, before any fixture runs. So the
environment has to be set here, at module level, ahead of every `app` import.
load_dotenv() doesn't override variables that already exist, so a developer's
.env can't replace these values either.
"""

import os
from unittest import mock

import pytest
from testcontainers.community.postgres import PostgresContainer

# Same image as compose.yaml.
postgres = PostgresContainer("postgres:18", dbname="library_test")
postgres.start()
TEST_DATABASE_URL = postgres.get_connection_url(driver=None)

os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["POSTHOG_PROJECT_TOKEN"] = "test-token"
os.environ["POSTHOG_HOST"] = "http://posthog.invalid"
os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = ""
os.environ["SESSION_COOKIE_SECURE"] = "0"
os.environ["LOG_LEVEL"] = "WARNING"

from app import create_app, ensure_schema  # noqa: E402
from app.database import db  # noqa: E402
from app.models import MODELS, Book, Role, RoleMembership, User  # noqa: E402

PASSWORD = "test-password"


def pytest_unconfigure(config):
    """Destroy the container at the end of the run, even if collection failed."""
    if not db.is_closed():
        db.close()
    # The data goes with it. If the run is killed before this point,
    # Testcontainers' Ryuk helper container removes it instead.
    postgres.stop()


@pytest.fixture(scope="session")
def app():
    # Once per run: create_app() registers process-wide Prometheus metrics and
    # OpenTelemetry instrumentation. PostHog is the one thing mocked, so tests
    # never send analytics.
    with mock.patch("app.Posthog"):
        app = create_app()
    app.config["TESTING"] = True
    return app


@pytest.fixture(autouse=True)
def clean_database(app):
    """Give every test freshly created tables.

    Not a transaction rollback: the app closes its connection after each
    request, which can't happen inside a transaction held open by the test.
    """
    # Guard: never drop tables in anything but the throwaway database.
    assert db.database == TEST_DATABASE_URL

    db.connect(reuse_if_open=True)
    db.drop_tables(MODELS, safe=True)
    db.create_tables(MODELS)
    ensure_schema()
    db.close()
    yield
    if not db.is_closed():
        db.close()


@pytest.fixture
def posthog(app):
    client = app.extensions["posthog_client"]
    client.reset_mock()
    return client


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def make_user():
    def _make_user(name="Member", roles=("member",)):
        user = User(name=name, email=f"{name.lower()}@example.com")
        user.set_password(PASSWORD)
        user.save()
        for role_name in roles:
            role, _ = Role.get_or_create(name=role_name)
            RoleMembership.create(user=user, role=role)
        return user

    return _make_user


@pytest.fixture
def login(app):
    """Log in through the real login route and return that user's client."""

    def _login(user):
        client = app.test_client()
        response = client.post(
            "/login", data={"email": user.email, "password": PASSWORD}
        )
        assert response.status_code == 302
        return client

    return _login


@pytest.fixture
def admin_client(make_user, login):
    return login(make_user("Admin", roles=("admin",)))


@pytest.fixture
def book():
    return Book.create(
        title="Fluent Python", author="Luciano Ramalho", isbn="9781492056355", quantity=1
    )

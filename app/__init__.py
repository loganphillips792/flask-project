import atexit
import datetime
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, g
from posthog import Posthog

from app.database import db
from app.models import MODELS, Book, Session, User


def create_app():
    load_dotenv()
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")
    # PeeweeSessionInterface reads these when it sets the sid cookie, and
    # PERMANENT_SESSION_LIFETIME becomes the DB row's expiry for logins.
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # Off by default so plain-http local dev still gets a cookie.
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1",
        PERMANENT_SESSION_LIFETIME=datetime.timedelta(days=14),
    )

    posthog_client = Posthog(
        os.environ["POSTHOG_PROJECT_TOKEN"],
        host=os.environ["POSTHOG_HOST"],
        enable_exception_autocapture=True,
    )
    app.extensions["posthog_client"] = posthog_client
    atexit.register(posthog_client.shutdown)

    # Expose the public project token to templates so posthog-js (in base.html)
    # can capture client-side $pageview events — the basis for unique-visitor
    # analytics, including anonymous, logged-out visitors the Python SDK never sees.
    # Templates say `current_user` rather than reaching into Flask's `g`
    # internal; getattr because error pages can render before the
    # before_app_request hook that sets g.user has run.
    # These functions run before rendering a template. The keys of the returned dict
    # are added as variables available in the template.This is available on both app
    # and blueprint objects. When used on an app, this is called for every rendered
    # template. When used on a blueprint, this is called for templates rendered from the blueprint’s views
    @app.context_processor
    def inject_current_user():
        return {"current_user": getattr(g, "user", None)}

    @app.context_processor
    def inject_posthog_config():
        return {
            "posthog_token": os.environ["POSTHOG_PROJECT_TOKEN"],
            "posthog_host": os.environ["POSTHOG_HOST"],
        }

    # Every stored timestamp renders through here, so changing a user's timezone
    # or clock-format preference reformats every date across the app at once,
    # rather than each template formatting its own way.
    @app.template_filter("user_time")
    def user_time(value):
        """Render a DB timestamp in the viewer's timezone and clock format.

        Stored timestamps are naive UTC (see models.utcnow_naive), so a naive
        value is tagged UTC — never read as server-local — before converting.
        """
        if value is None:
            return "—"
        # getattr, not g.user: error handlers can render before the
        # before_request hook that sets g.user has run.
        user = getattr(g, "user", None)
        tz = ZoneInfo(user.timezone if user else "UTC")
        aware = value.replace(tzinfo=datetime.timezone.utc) if value.tzinfo is None else value
        if (user.time_format if user else "12") == "24":
            pattern = "%Y-%m-%d %H:%M"
        else:
            pattern = "%Y-%m-%d %I:%M %p"
        return aware.astimezone(tz).strftime(pattern)

    from app.auth import auth
    from app.books import books
    from app.chat import chat, sock
    from app.docs import docs
    from app.observability import init_observability
    from app.routes import api, health
    from app.session import PeeweeSessionInterface

    app.session_interface = PeeweeSessionInterface()

    app.register_blueprint(api)
    app.register_blueprint(auth)
    app.register_blueprint(books)
    app.register_blueprint(chat)
    app.register_blueprint(docs)
    app.register_blueprint(health)
    # Pings keep idle sockets alive through proxies and surface dead clients
    # to the receive() loop instead of leaving them in the broadcast set.
    app.config["SOCK_SERVER_OPTIONS"] = {"ping_interval": 25}
    sock.init_app(app)

    # After the blueprints: PrometheusMetrics labels by endpoint, so it needs
    # to see the registered views.
    init_observability(app)

    with db:
        db.create_tables(MODELS, safe=True)
        ensure_schema()

    # There is no matching "open" hook: peewee connects on the first query, so
    # /health and /metrics keep answering while the database is down.
    @app.teardown_request
    def close_connection(exc):
        if not db.is_closed():
            db.close()

    @app.cli.command("init-db")
    def init_db():
        """Create tables and seed test users and books."""
        with db:
            db.create_tables(MODELS, safe=True)
            ensure_schema()
            seed_data()
        print("Database initialized and seeded.")
        print("Demo login: ada@example.com / password (member)")
        print("Admin login: admin@example.com / password (admin)")

    return app


def ensure_schema():
    """Post-create_tables fixups that run on every startup.

    The schema itself comes entirely from the models via create_tables — this
    handles the data that has to exist for the app to work: the role catalog,
    a membership for every user, and session hygiene. Idempotent throughout.
    """
    ensure_roles()
    purge_expired_sessions()


def ensure_roles():
    """Seed the role catalog and guarantee every user holds at least one role.

    The sweep covers users created outside seed_data (e.g. via the API), which
    otherwise would hold no roles at all; "member" is the same default the old
    role column carried. Idempotent: get_or_create plus the unique (user, role)
    index.
    """
    from peewee import fn

    from app.models import Role, RoleMembership

    for name in ("admin", "member"):
        Role.get_or_create(name=name)
    member = Role.get(Role.name == "member")
    missing = User.select().where(
        ~fn.EXISTS(RoleMembership.select().where(RoleMembership.user == User.id))
    )
    for user in missing:
        RoleMembership.get_or_create(user=user, role=member)


def purge_expired_sessions():
    """Delete session rows that have expired (or never got an expiry).

    open_session only deletes an expired row when that exact sid comes back,
    so abandoned sessions would otherwise accumulate forever. NULL expiry rows
    are browser-session leftovers from before logins were permanent; dropping
    them on restart matches how a browser-session cookie behaves anyway.
    """
    from app.models import utcnow_naive

    Session.delete().where(
        Session.expiry.is_null() | (Session.expiry < utcnow_naive())
    ).execute()


DEMO_PASSWORD = "password"

GENERATED_BOOK_COUNT = 10_000
# Marks a book as generated. No real ISBN starts with 97999, so these can't
# collide with a book someone adds by hand.
GENERATED_ISBN_PREFIX = "97999"


def generated_isbn(index):
    """A stable ISBN-13, with a valid check digit, for the index-th generated book."""
    digits = f"{GENERATED_ISBN_PREFIX}{index:07d}"
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(digits))
    return f"{digits}{-total % 10}"


def seed_generated_books(count=GENERATED_BOOK_COUNT):
    """Top the catalog up to `count` Faker-generated books.

    Containers seed on every start, so a repeat run has to be cheap and add
    nothing: ISBNs come from the index rather than Faker, whose output can
    change between versions, and existing books are left as they are.
    """
    from faker import Faker

    existing = Book.select().where(Book.isbn.startswith(GENERATED_ISBN_PREFIX)).count()
    if existing >= count:
        return

    fake = Faker("en_US")
    fake.seed_instance(0)
    rows = [
        {
            "title": fake.catch_phrase().title(),
            "author": fake.name(),
            "isbn": generated_isbn(index),
            "quantity": fake.random_int(1, 5),
        }
        for index in range(count)
    ]
    # Batched because every statement is logged in full.
    batch_size = 500
    with db.atomic():
        for start in range(0, count, batch_size):
            Book.insert_many(rows[start:start + batch_size]).on_conflict_ignore().execute()


def seed_data():
    from app.models import Role, RoleMembership

    users = [
        {"name": "Admin", "email": "admin@example.com", "roles": ["admin"]},
        # Two roles on purpose: demo data for the multi-role membership design.
        {"name": "Ada Lovelace", "email": "ada@example.com", "roles": ["member", "librarian"]},
        {"name": "Grace Hopper", "email": "grace@example.com"},
        {"name": "Alan Turing", "email": "alan@example.com"},
    ]
    books = [
        {"title": "The Pragmatic Programmer", "author": "Hunt & Thomas", "isbn": "9780135957059", "quantity": 3},
        {"title": "Fluent Python", "author": "Luciano Ramalho", "isbn": "9781492056355", "quantity": 2},
        {"title": "Designing Data-Intensive Applications", "author": "Martin Kleppmann", "isbn": "9781449373320", "quantity": 2},
        {"title": "The Mythical Man-Month", "author": "Fred Brooks", "isbn": "9780201835953", "quantity": 1},
    ]
    for user in users:
        obj, _ = User.get_or_create(
            email=user["email"],
            defaults={"name": user["name"]},
        )
        obj.set_password(DEMO_PASSWORD)
        obj.save()
        for role_name in user.get("roles", ["member"]):
            role, _ = Role.get_or_create(name=role_name)
            RoleMembership.get_or_create(user=obj, role=role)
    for book in books:
        obj, _ = Book.get_or_create(
            isbn=book["isbn"],
            defaults={"title": book["title"], "author": book["author"], "quantity": book["quantity"]},
        )
        # Reset stock on the demo titles the same way user passwords are reset,
        # so the seeded quantities show up on a database that predates them.
        obj.quantity = book["quantity"]
        obj.save()
    # After the demo books, so those keep the lowest ids: POST /api/loans and
    # k6/writes.js default to the first book.
    seed_generated_books()

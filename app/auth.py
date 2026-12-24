import logging
import random
from functools import wraps

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from app.database import db
from app.models import (
    TIME_FORMATS,
    TIMEZONES,
    Book,
    Loan,
    User,
    copies_on_loan,
    lock_book,
)

logger = logging.getLogger(__name__)

auth = Blueprint("auth", __name__, template_folder="../templates")


@auth.before_app_request
def load_logged_in_user():
    user_id = session.get("user_id")
    g.user = User.get_or_none(User.id == user_id) if user_id else None
    # Queried fresh each request rather than cached in the session, so a role
    # grant or revocation applies immediately without a re-login. Also primes
    # the instance cache behind is_admin/primary_role for templates.
    g.user_roles = g.user.get_role_names() if g.user else set()


def login_required(view):
    """Redirect anonymous requests to the login page, preserving the target."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)

    return wrapped


def role_required(*role_names):
    """Allow only authenticated users holding at least one of the given roles.

    Stacks @login_required so anonymous requests still hit the login flow;
    an authenticated user without any of the roles gets a 403.
    """

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not g.user_roles.intersection(role_names):
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


admin_required = role_required("admin")


@auth.get("/")
def index():
    return redirect(url_for("auth.dashboard"))


@auth.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        user = User.get_or_none(User.email == email)
        if user is not None and user.check_password(password):
            # Fresh session on login so nothing set pre-auth carries over.
            session.clear()
            session["user_id"] = user.id
            session.permanent = True
            posthog_client = current_app.extensions["posthog_client"]
            posthog_client.set(
                distinct_id=str(user.id),
                properties={"email": user.email, "name": user.name, "role": user.primary_role},
            )
            posthog_client.capture(
                "user_logged_in",
                distinct_id=str(user.id),
                properties={"login_method": "password", "role": user.primary_role},
            )
            session["lucky_number"] = random.randint(1, 100)
            # Only follow same-site relative paths: an absolute URL here would
            # be an open-redirect hole.
            nxt = request.args.get("next")
            if nxt and nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            return redirect(url_for("auth.dashboard"))
        return render_template("login.html", error="Invalid email or password.")
    return render_template("login.html")


@auth.get("/dashboard")
@login_required
def dashboard():
    return render_template(
        "dashboard.html",
        lucky_number=session.get("lucky_number"),
        users=User.select().order_by(User.name),
        # Only whether there are any: the form looks books up via books.search.
        has_books=Book.select().exists(),
    )


@auth.post("/dashboard/loans")
@admin_required
def create_dashboard_loan():
    # Not POST /api/loans: that endpoint reads a JSON body, so a form-encoded
    # post would fall through to its first-user/first-book defaults and quietly
    # ignore both dropdowns.
    user = User.get_or_none(User.id == request.form.get("user_id", type=int))
    book = Book.get_or_none(Book.id == request.form.get("book_id", type=int))
    if user is None or book is None:
        flash("Pick a valid user and book.", "error")
        return redirect(url_for("auth.dashboard"))

    # Check and insert in one transaction, holding a lock on the book so a
    # concurrent request can't loan out the same last copy.
    with db.atomic():
        book = lock_book(book)
        if copies_on_loan(book) >= book.quantity:
            flash(f'No copies of "{book.title}" are available — all {book.quantity} are on loan.', "error")
            return redirect(url_for("auth.dashboard"))
        loan = Loan.create(user=user, book=book)

    current_app.extensions["posthog_client"].capture(
        "loan_created",
        distinct_id=str(g.user.id),
        properties={"creation_source": "dashboard", "actor_role": g.user.primary_role},
    )
    logger.info(f"user {g.user.id} has created a loan for user {user.id}")
    flash(f'Loaned "{book.title}" to {user.name} — due {loan.due_date}.', "success")
    # Redirect rather than render: a refresh would otherwise re-create the loan.
    return redirect(url_for("auth.dashboard"))


@auth.get("/settings")
@login_required
def settings():
    # Not admin-gated: these are display preferences, and every user owns theirs.
    return render_template("settings.html", timezones=TIMEZONES, time_formats=TIME_FORMATS)


@auth.post("/settings")
@login_required
def update_settings():
    timezone = request.form.get("timezone", "")
    time_format = request.form.get("time_format", "")

    # Validate against the allowlists rather than trusting the <select>: the
    # timezone ends up in ZoneInfo(), which raises on anything it doesn't know.
    if timezone not in TIMEZONES or time_format not in TIME_FORMATS:
        flash("Pick a valid timezone and time format.", "error")
        return redirect(url_for("auth.settings"))

    g.user.timezone = timezone
    g.user.time_format = time_format
    g.user.save()

    current_app.extensions["posthog_client"].capture(
        "settings_updated",
        distinct_id=str(g.user.id),
        properties={"timezone": timezone, "time_format": time_format},
    )
    logger.info(f"user {g.user.id} set timezone {timezone} and {time_format}-hour time")
    flash("Settings saved.", "success")
    # Redirect rather than render: a refresh would otherwise re-submit the form.
    return redirect(url_for("auth.settings"))


@auth.get("/logout")
@login_required
def logout():
    session.clear()
    return redirect(url_for("auth.login"))

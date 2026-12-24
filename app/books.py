"""Catalog views: browsing books (admins and librarians), adding them and
closing loans (admins only)."""

import logging

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from peewee import IntegrityError

from app.auth import admin_required, role_required
from app.models import Book, Loan, User, book_search_filter, books_with_availability

logger = logging.getLogger(__name__)

# Postgres raises on values that don't fit the column, so reject them up front:
# CharField is VARCHAR(255). The quantity cap is well inside INTEGER's range.
MAX_TEXT_LEN = 255
MAX_QUANTITY = 1_000_000

BOOKS_PER_PAGE = 50
MAX_SUGGESTIONS = 20

books = Blueprint("books", __name__, template_folder="../templates")


def search_term():
    """The request's `q`, cleaned up; empty when there's nothing to search for."""
    # Postgres text can't hold NUL bytes, so one in the URL would be a 500.
    return request.args.get("q", "").replace("\x00", "").strip()


@books.get("/books")
@role_required("admin", "librarian")
def index():
    logger.info(f"user {g.user.email} is viewing all books")
    search = search_term()
    query, counted = books_with_availability(), Book.select()
    if search:
        query = query.where(book_search_filter(search))
        counted = counted.where(book_search_filter(search))

    total = counted.count()
    pages = max(1, -(-total // BOOKS_PER_PAGE))
    # Clamped rather than a 404, so an old link still lands on a real page.
    page = min(max(1, request.args.get("page", default=1, type=int)), pages)
    return render_template(
        "books.html",
        books=list(query.paginate(page, BOOKS_PER_PAGE)),
        search=search,
        total=total,
        page=page,
        pages=pages,
        first=(page - 1) * BOOKS_PER_PAGE + 1,
    )


@books.get("/books/search")
@admin_required
def search():
    """The first few matching books as JSON, for the dashboard's loan form."""
    query = books_with_availability()
    if term := search_term():
        query = query.where(book_search_filter(term))
    return jsonify([book.to_dict() for book in query.limit(MAX_SUGGESTIONS)])


@books.get("/books/new")
@admin_required
def new():
    return render_template("book_form.html")


@books.post("/books")
@admin_required
def create():
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    isbn = request.form.get("isbn", "").strip()
    # type=int yields None on anything unparseable rather than raising.
    quantity = request.form.get("quantity", type=int)

    def reject(message):
        flash(message, "error")
        # Re-render rather than redirect so the admin doesn't retype the fields
        # that were already fine.
        return render_template(
            "book_form.html", title=title, author=author, isbn=isbn, quantity=quantity
        ), 400

    if not (title and author and isbn):
        return reject("Title, author and ISBN are all required.")

    if max(len(title), len(author), len(isbn)) > MAX_TEXT_LEN:
        return reject(f"Title, author and ISBN can be at most {MAX_TEXT_LEN} characters.")

    if quantity is None or not 1 <= quantity <= MAX_QUANTITY:
        return reject(f"Quantity must be a whole number from 1 to {MAX_QUANTITY}.")

    if Book.get_or_none(Book.isbn == isbn) is not None:
        return reject(f"A book with ISBN {isbn} already exists.")

    try:
        book = Book.create(title=title, author=author, isbn=isbn, quantity=quantity)
    except IntegrityError:
        # Backstop for the check-then-insert race: the unique index on isbn is
        # the real guarantee, and losing it should not surface as a 500.
        return reject(f"A book with ISBN {isbn} already exists.")

    current_app.extensions["posthog_client"].capture(
        "book_created",
        distinct_id=str(g.user.id),
        properties={"creation_source": "dashboard", "actor_role": g.user.primary_role},
    )
    logger.info(f"admin user {g.user.email} added book {book.id} ({isbn})")
    flash(f'Added "{book.title}" by {book.author}.', "success")
    # Redirect rather than render: a refresh would otherwise re-create the book.
    return redirect(url_for("books.index"))


@books.get("/books/<int:book_id>/edit")
@admin_required
def edit(book_id):
    book = Book.get_or_none(Book.id == book_id)
    if book is None:
        abort(404)
    return render_template(
        "book_form.html",
        book=book,
        title=book.title,
        author=book.author,
        isbn=book.isbn,
        quantity=book.quantity,
    )


@books.post("/books/<int:book_id>")
@admin_required
def update(book_id):
    book = Book.get_or_none(Book.id == book_id)
    if book is None:
        abort(404)

    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    isbn = request.form.get("isbn", "").strip()
    # type=int yields None on anything unparseable rather than raising.
    quantity = request.form.get("quantity", type=int)

    def reject(message):
        flash(message, "error")
        # Re-render rather than redirect so the admin doesn't retype the fields
        # that were already fine.
        return render_template(
            "book_form.html",
            book=book,
            title=title,
            author=author,
            isbn=isbn,
            quantity=quantity,
        ), 400

    if not (title and author and isbn):
        return reject("Title, author and ISBN are all required.")

    if max(len(title), len(author), len(isbn)) > MAX_TEXT_LEN:
        return reject(f"Title, author and ISBN can be at most {MAX_TEXT_LEN} characters.")

    if quantity is None or not 1 <= quantity <= MAX_QUANTITY:
        return reject(f"Quantity must be a whole number from 1 to {MAX_QUANTITY}.")

    if Book.get_or_none((Book.isbn == isbn) & (Book.id != book.id)) is not None:
        return reject(f"A book with ISBN {isbn} already exists.")

    book.title = title
    book.author = author
    book.isbn = isbn
    book.quantity = quantity
    try:
        book.save()
    except IntegrityError:
        # Backstop for the check-then-update race: the unique index on isbn is
        # the real guarantee, and losing it should not surface as a 500.
        return reject(f"A book with ISBN {isbn} already exists.")

    current_app.extensions["posthog_client"].capture(
        "book_updated",
        distinct_id=str(g.user.id),
        properties={"actor_role": g.user.primary_role},
    )
    logger.info(f"admin user {g.user.email} updated book {book.id} ({isbn})")
    flash(f'Updated "{book.title}".', "success")
    return redirect(url_for("books.index"))


@books.get("/books/<int:book_id>/loans")
@admin_required
def loans(book_id):
    book = Book.get_or_none(Book.id == book_id)
    if book is None:
        abort(404)
    book_loans = (
        Loan.select(Loan, User)
        .join(User)
        .where(Loan.book == book)
        .order_by(Loan.loaned_at.desc())
    )
    return render_template("book_loans.html", book=book, loans=book_loans)


@books.post("/loans/<int:loan_id>/return")
@admin_required
def return_loan(loan_id):
    loan = Loan.get_or_none(Loan.id == loan_id)
    if loan is None:
        abort(404)

    if loan.returned:
        # Idempotent: a double submit, or a stale page still showing the button,
        # must not overwrite the original return date.
        flash("That loan was already marked returned.", "error")
    else:
        loan.mark_returned()
        current_app.extensions["posthog_client"].capture(
            "loan_returned",
            distinct_id=str(g.user.id),
            properties={"actor_role": g.user.primary_role},
        )
        logger.info(f"admin user {g.user.email} marked loan {loan.id} returned")
        flash(f'Marked "{loan.book.title}" returned from {loan.user.name}.', "success")

    # Redirect rather than render: a refresh would otherwise re-submit.
    return redirect(url_for("books.loans", book_id=loan.book_id))

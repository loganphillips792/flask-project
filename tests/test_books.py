import pytest
from peewee import IntegrityError

from app.models import Book, Loan


def test_admin_can_add_a_book(admin_client):
    response = admin_client.post(
        "/books",
        data={"title": "SICP", "author": "Abelson", "isbn": "123", "quantity": "2"},
    )

    assert response.status_code == 302
    saved = Book.get(Book.isbn == "123")
    assert (saved.title, saved.author, saved.quantity) == ("SICP", "Abelson", 2)


def test_duplicate_isbn_is_rejected(admin_client, book):
    response = admin_client.post(
        "/books",
        data={"title": "Copy", "author": "Someone", "isbn": book.isbn, "quantity": "1"},
    )

    assert response.status_code == 400
    assert Book.select().count() == 1


def test_database_enforces_unique_isbn(book):
    # The route checks first; this proves the index behind that check exists.
    with pytest.raises(IntegrityError):
        Book.create(title="Copy", author="Someone", isbn=book.isbn)


@pytest.mark.parametrize(
    "field, value", [("title", "x" * 256), ("quantity", "99999999999")]
)
def test_values_too_big_for_the_column_are_rejected(admin_client, book, field, value):
    form = {"title": "SICP", "author": "Abelson", "isbn": "123", "quantity": "2"}
    form[field] = value

    assert admin_client.post("/books", data=form).status_code == 400
    assert admin_client.post(f"/books/{book.id}", data=form).status_code == 400
    assert Book.select().count() == 1


@pytest.fixture
def many_books():
    """120 books, so three pages of 50, titled in the order they sort."""
    Book.insert_many(
        [
            {"title": f"Title {i:03d}", "author": f"Author {i:03d}", "isbn": f"978{i:010d}"}
            for i in range(120)
        ]
    ).execute()


@pytest.mark.parametrize(
    "page, first, last, count",
    [
        ("1", "Title 000", "Title 049", 50),
        ("2", "Title 050", "Title 099", 50),
        ("3", "Title 100", "Title 119", 20),
        # Out of range or unparseable falls back to the nearest real page.
        ("999", "Title 100", "Title 119", 20),
        ("-1", "Title 000", "Title 049", 50),
        ("abc", "Title 000", "Title 049", 50),
    ],
)
def test_books_are_paginated(admin_client, many_books, page, first, last, count):
    response = admin_client.get(f"/books?page={page}")

    assert response.status_code == 200
    assert response.text.count("<td>Title ") == count
    assert f"<td>{first}</td>" in response.text
    assert f"<td>{last}</td>" in response.text


@pytest.mark.parametrize(
    "term", ["fluent", "RAMALHO", "9781492056355", "978-1-4920-5635-5", "  fluent  "]
)
def test_search_matches_title_author_and_isbn(admin_client, many_books, book, term):
    response = admin_client.get("/books", query_string={"q": term})

    assert "<td>Fluent Python</td>" in response.text
    assert "<td>Title " not in response.text


@pytest.mark.parametrize("term", ["no such book", "%", "_", "-", "\x00zzz"])
def test_search_without_matches(admin_client, many_books, term):
    response = admin_client.get("/books", query_string={"q": term})

    assert response.status_code == 200
    assert "No books match" in response.text


def test_page_links_keep_the_search(admin_client, many_books):
    response = admin_client.get("/books?q=title")

    assert "/books?q=title&amp;page=2" in response.text
    assert "1–50 of 120" in response.text


def test_search_term_is_escaped(admin_client):
    response = admin_client.get("/books", query_string={"q": "<script>x</script>"})

    assert "<script>x</script>" not in response.text


def test_book_suggestions_are_limited_and_searchable(admin_client, many_books, book):
    assert len(admin_client.get("/books/search").json) == 20

    [match] = admin_client.get("/books/search?q=ramalho").json
    assert (match["id"], match["copies_available"]) == (book.id, 1)


def test_book_suggestions_are_admin_only(client, make_user, login):
    assert client.get("/books/search").status_code == 302
    assert login(make_user()).get("/books/search").status_code == 403


def test_dashboard_does_not_list_every_book(admin_client, many_books):
    response = admin_client.get("/dashboard")

    assert 'name="book_id"' in response.text
    assert "Title 0" not in response.text


def test_dashboard_loan_needs_a_picked_book(admin_client, make_user, book):
    user = make_user()

    admin_client.post("/dashboard/loans", data={"user_id": user.id, "book_id": ""})
    assert Loan.select().count() == 0

    admin_client.post("/dashboard/loans", data={"user_id": user.id, "book_id": book.id})
    assert Loan.get().book == book

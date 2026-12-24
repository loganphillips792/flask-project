from app import GENERATED_ISBN_PREFIX, generated_isbn, seed_generated_books
from app.models import Book


def test_generated_isbn_has_a_valid_check_digit():
    isbn = generated_isbn(1234)

    assert len(isbn) == 13
    assert sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(isbn)) % 10 == 0


def test_generated_books_are_seeded_once(book):
    seed_generated_books(count=50)
    seed_generated_books(count=50)

    generated = Book.select().where(Book.isbn.startswith(GENERATED_ISBN_PREFIX))
    assert generated.count() == 50
    assert Book.select().count() == 51


def test_reseeding_restores_missing_books_and_keeps_edits(app):
    seed_generated_books(count=50)
    Book.update(title="Edited").where(Book.isbn == generated_isbn(0)).execute()
    Book.delete().where(Book.isbn == generated_isbn(1)).execute()

    seed_generated_books(count=50)

    assert Book.select().count() == 50
    assert Book.get(Book.isbn == generated_isbn(0)).title == "Edited"

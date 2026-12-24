import threading
from concurrent.futures import ThreadPoolExecutor


from app.models import Loan


def test_admin_can_create_a_loan(admin_client, make_user, book, posthog):
    member = make_user("Ada")

    response = admin_client.post(
        "/api/loans", json={"user_id": member.id, "book_id": book.id}
    )

    assert response.status_code == 201
    loan = Loan.get_by_id(response.get_json()["id"])
    assert loan.user == member
    assert loan.book == book
    assert loan.returned is False
    assert posthog.capture.call_args.args[0] == "loan_created"


def test_loan_is_refused_when_no_copies_are_left(admin_client, make_user, book):
    first, second = make_user("Ada"), make_user("Grace")
    Loan.create(user=first, book=book)

    response = admin_client.post(
        "/api/loans", json={"user_id": second.id, "book_id": book.id}
    )

    assert response.status_code == 409
    assert Loan.select().count() == 1


def test_returning_a_loan_frees_the_copy(admin_client, make_user, book):
    member = make_user("Ada")
    loan = Loan.create(user=member, book=book)
    assert book.copies_available == 0

    response = admin_client.post(f"/loans/{loan.id}/return")

    assert response.status_code == 302
    loan = Loan.get_by_id(loan.id)
    assert loan.returned is True
    assert loan.returned_at is not None
    assert book.copies_available == 1


def test_member_cannot_create_a_loan(make_user, login, book):
    member = make_user("Ada")

    response = login(member).post(
        "/api/loans", json={"user_id": member.id, "book_id": book.id}
    )

    assert response.status_code == 403
    assert Loan.select().count() == 0


def test_simultaneous_requests_cannot_loan_the_same_last_copy(
    app, admin_client, make_user, book
):
    member = make_user("Ada")
    cookie = admin_client.get_cookie("session")
    barrier = threading.Barrier(8)

    def request_loan(_):
        client = app.test_client()
        client.set_cookie("session", cookie.value)
        barrier.wait()
        return client.post(
            "/api/loans", json={"user_id": member.id, "book_id": book.id}
        ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(request_loan, range(8)))

    assert sorted(statuses) == [201] + [409] * 7
    assert Loan.select().count() == 1

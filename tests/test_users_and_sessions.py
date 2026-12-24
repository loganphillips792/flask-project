from app.models import RoleMembership, Session


def test_login_stores_a_session_and_logout_deletes_it(make_user, login):
    client = login(make_user("Ada"))
    assert Session.select().count() == 1
    assert client.get("/dashboard").status_code == 200

    client.get("/logout")

    assert Session.select().count() == 0
    assert client.get("/dashboard").status_code == 302


def test_wrong_password_does_not_create_a_session(client, make_user):
    user = make_user("Ada")

    response = client.post("/login", data={"email": user.email, "password": "wrong"})

    assert b"Invalid email or password." in response.data
    assert Session.select().count() == 0


def test_deleting_a_user_cascades_to_role_memberships(make_user):
    # The database does this through ON DELETE CASCADE, not peewee.
    user = make_user("Ada")
    assert RoleMembership.select().count() == 1

    user.delete_instance()

    assert RoleMembership.select().count() == 0

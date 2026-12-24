"""Keeps app/openapi.yaml in step with the API it describes."""

import re

import pytest
import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from app.models import Loan


@pytest.fixture
def spec(client):
    response = client.get("/openapi.yaml")
    assert response.status_code == 200
    return yaml.safe_load(response.text)


def assert_matches(spec, schema_name, body):
    # The whole spec is the root document, so nested $refs resolve against it.
    schema = {"$ref": f"#/components/schemas/{schema_name}", "components": spec["components"]}
    Draft202012Validator(schema).validate(body)


def test_docs_page_loads_the_spec(client):
    response = client.get("/docs")

    assert response.status_code == 200
    assert "/openapi.yaml" in response.text


def test_spec_is_valid_openapi(spec):
    validate(spec)


def test_spec_lists_exactly_the_json_routes(app, spec):
    routes = {
        (re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", rule.rule), method.lower())
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith(("api.", "health.")) or rule.endpoint == "books.search"
        for method in rule.methods - {"HEAD", "OPTIONS"}
    }
    documented = {(path, method) for path, item in spec["paths"].items() for method in item}

    assert documented == routes


def test_responses_match_the_spec(spec, admin_client, make_user, book):
    member = make_user("Ada")
    created = admin_client.post("/api/loans", json={"user_id": member.id, "book_id": book.id})
    assert created.status_code == 201
    assert_matches(spec, "Loan", created.json)

    refused = admin_client.post("/api/loans", json={"book_id": book.id})
    assert refused.status_code == 409
    assert_matches(spec, "Error", refused.json)

    Loan.get().mark_returned()
    [loan] = admin_client.get("/api/loans").json
    assert loan["returned_at"] is not None
    assert_matches(spec, "Loan", loan)
    assert_matches(spec, "Loan", admin_client.get(f"/api/loans/{loan['id']}").json)
    assert_matches(spec, "Error", admin_client.get("/api/loans/0").json)

    [found] = admin_client.get("/books/search?q=fluent").json
    assert_matches(spec, "Book", found)
    assert_matches(spec, "Health", admin_client.get("/health").json)

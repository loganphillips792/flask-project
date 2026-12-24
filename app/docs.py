"""API docs: the OpenAPI spec, and Swagger UI to browse it."""

from flask import Blueprint, render_template, send_from_directory

docs = Blueprint("docs", __name__, template_folder="../templates")


@docs.get("/docs")
def page():
    return render_template("docs.html")


@docs.get("/openapi.yaml")
def spec():
    return send_from_directory(docs.root_path, "openapi.yaml", mimetype="application/yaml")

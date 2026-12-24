from unittest import mock

import pytest
from peewee import OperationalError

from app.database import db


@pytest.mark.parametrize("path", ["/health", "/metrics"])
def test_monitoring_endpoints_do_not_need_the_database(client, path):
    with mock.patch.object(db, "connect", side_effect=OperationalError("down")):
        assert client.get(path).status_code == 200

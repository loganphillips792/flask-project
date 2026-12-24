import os

from dotenv import load_dotenv
from prometheus_client import REGISTRY

from app.db_metrics import InstrumentedPostgresqlDatabase, PostgresStatsCollector

# create_app() also calls this, but only after this module has been imported,
# which would be too late for a DATABASE_URL set in .env.
load_dotenv()

# The default matches the `postgres` service in compose.yaml, as seen from the
# host, so `python run.py` works without any configuration.
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://library:library@localhost:5432/library"
)

# peewee hands a postgresql:// string straight to the driver as its DSN.
db = InstrumentedPostgresqlDatabase(DATABASE_URL, connect_timeout=10)

# Surfaces db_size_bytes and db_table_rows at scrape time.
REGISTRY.register(PostgresStatsCollector(DATABASE_URL))

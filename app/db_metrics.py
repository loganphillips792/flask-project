"""Prometheus instrumentation for Postgres queries.

Wraps peewee's `execute_sql`, which its queries pass through, and emits metrics
on the default registry that `prometheus-flask-exporter` serves at `/metrics`.
"""

import logging
import re
import time

import psycopg2
from peewee import PostgresqlDatabase
from prometheus_client import Counter, Histogram
from prometheus_client.core import GaugeMetricFamily
from psycopg2 import sql

# One line per query, shipped to Loki and surfaced by the "Recent queries" panel.
# The SQL is the parameterized template (placeholders, not values), so param
# values — e.g. password hashes — are never logged.
_query_logger = logging.getLogger("app.db")

# Captured before Psycopg2Instrumentor globally patches psycopg2.connect (that
# happens later, in init_observability). The stats collector uses this original
# function so its scrape-time reads bypass both peewee and OTel — no query-metric
# inflation and no spans every 10s.
_raw_connect = psycopg2.connect

DB_QUERIES = Counter(
    "db_queries_total", "Database queries executed", ["operation", "status"]
)

# Default histogram buckets start at 5ms, but most queries here are faster than
# that — they'd all land in the first bucket and percentiles would be meaningless.
DB_QUERY_DURATION = Histogram(
    "db_query_duration_seconds",
    "Database query duration",
    ["operation"],
    buckets=(0.0001, 0.00025, 0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1),
)

_FIRST_WORD = re.compile(r"\s*(\w+)")


def _operation(statement):
    # First SQL keyword — SELECT/INSERT/UPDATE/DELETE/CREATE/DROP.
    # Bounded set, so it's safe as a label.
    match = _FIRST_WORD.match(statement or "")
    return match.group(1).upper() if match else "OTHER"


class InstrumentedPostgresqlDatabase(PostgresqlDatabase):
    """Drop-in PostgresqlDatabase that records a metric per query."""

    def execute_sql(self, statement, *args, **kwargs):
        operation = _operation(statement)
        start = time.perf_counter()
        status = "ok"
        try:
            return super().execute_sql(statement, *args, **kwargs)
        except Exception:
            status = "error"
            raise
        finally:
            duration = time.perf_counter() - start
            DB_QUERY_DURATION.labels(operation).observe(duration)
            DB_QUERIES.labels(operation, status).inc()
            _query_logger.info(
                statement,
                extra={
                    "fields": {
                        "operation": operation,
                        "duration_ms": round(duration * 1000, 3),
                        "status": status,
                    }
                },
            )


class PostgresStatsCollector:
    """Exposes db_size_bytes and db_table_rows, sampled at scrape time.

    Uses the raw connect function captured above so counting rows neither
    inflates db_queries_total nor emits spans. Stays silent (no samples) when
    the database is unreachable, so it never fails a scrape.
    """

    def __init__(self, dsn):
        self.dsn = dsn

    def _metrics(self):
        return (
            GaugeMetricFamily("db_size_bytes", "Size of the database on disk"),
            GaugeMetricFamily("db_table_rows", "Row count per table", labels=["table"]),
        )

    def describe(self):
        # Without this, registering the collector would call collect(), and
        # importing app.database would open a connection.
        return self._metrics()

    def collect(self):
        size, rows = self._metrics()
        try:
            conn = _raw_connect(self.dsn, connect_timeout=2)
            try:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT pg_database_size(current_database())")
                    size.add_metric([], cursor.fetchone()[0])
                    cursor.execute(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = current_schema()"
                    )
                    for (table,) in cursor.fetchall():
                        cursor.execute(
                            sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(table))
                        )
                        rows.add_metric([table], cursor.fetchone()[0])
            finally:
                conn.close()
        except psycopg2.Error:
            pass
        yield size
        yield rows

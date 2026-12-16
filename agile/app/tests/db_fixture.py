import os
from uuid import uuid4
from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit
import psycopg
from psycopg import sql


def isolated_db(case, path):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        return path
    schema = "test_" + uuid4().hex
    def run(statement):
        with psycopg.connect(url) as db:
            db.execute(sql.SQL(statement).format(sql.Identifier(schema)))
    run("CREATE SCHEMA {}")
    case.addCleanup(run, "DROP SCHEMA {} CASCADE")
    parts = urlsplit(url)
    args = dict(parse_qsl(parts.query))
    args["options"] = "-csearch_path=" + schema
    return urlunsplit(parts._replace(query=urlencode(args)))

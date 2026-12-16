import os
from uuid import uuid4
from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit
from db_backend import connect, is_pg


def isolated_db(case, path):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        return path
    if not is_pg(url):
        raise ValueError("Expected PostgreSQL TEST_DATABASE_URL")
    schema = "test_" + uuid4().hex
    def run(statement):
        with connect(url) as db:
            db.execute(statement.format(schema))
    run("CREATE SCHEMA {}")
    case.addCleanup(run, "DROP SCHEMA {} CASCADE")
    parts = urlsplit(url)
    args = dict(parse_qsl(parts.query))
    args["options"] = "-csearch_path=" + schema
    return urlunsplit(parts._replace(query=urlencode(args)))

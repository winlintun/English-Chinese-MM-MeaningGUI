#!/usr/bin/env python3
"""Copy VocApp data between the local SQLite file and home-server PostgreSQL.

Run with the repo's virtualenv (it has psycopg installed):

    .env/bin/python migrate_sqlite_to_postgres.py --url postgresql://user:pass@192.168.1.20:5432/vocapp

Direction:
  * default  — PUSH the local SQLite data up to the server (full sync:
               ids preserved, row counts verified, identity sequences
               fixed). This is the one-time "copy existing data to the
               home server" step, and the reconciliation step after
               running offline curation/import scripts.
  * --mirror — REWRITE the local SQLite file from the server (refresh the
               offline fallback copy). Refuses to overwrite local edits
               made since the last sync unless --force is given.

The URL can also come from VOCAPP_DATABASE_URL. The local file follows
VOCAPP_DATA_DIR, exactly like the app (so it uses the same vocabulary.db).

Safety: the app's auto-mirror at startup refuses to wipe a locally-changed
SQLite file too — this script is the explicit way to reconcile.
"""
import argparse
import os
import re
import sys

from vocapp_core import db as core_db
from vocapp_core import pg as core_pg


def _redact_url(url):
    """Hide the password portion of a connection URL for printing/logging."""
    return re.sub(r"(://[^:/@]+:)[^@]*@", r"\1***@", url or "")


def _print_counts(label, counts):
    print("%s: %d word(s), %d hanzi, %d word_chars"
          % (label, counts["words"], counts["hanzi"], counts["word_chars"]))


def _table_counts_sqlite(conn):
    return {table: conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
            for table in ("words", "hanzi", "word_chars")}


def _table_counts_pg(conn):
    return {table: conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
            for table in ("words", "hanzi", "word_chars")}


def _server_counts(url):
    """Row counts over a short-lived connection.

    A SELECT keeps the server transaction (and its share locks) open on
    the connection that ran it; closing the connection releases them so a
    later TRUNCATE on another connection never waits on ourselves.
    """
    conn = core_pg.open_pg_connection(url)
    try:
        return _table_counts_pg(conn)
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(
        description="Copy VocApp data between local SQLite and PostgreSQL.")
    parser.add_argument(
        "--url", default=os.environ.get("VOCAPP_DATABASE_URL", ""),
        help="postgresql://user:password@host:port/dbname "
             "(defaults to VOCAPP_DATABASE_URL)")
    parser.add_argument(
        "--mirror", action="store_true",
        help="rewrite the LOCAL SQLite file from the server "
             "(default: push local data TO the server)")
    parser.add_argument(
        "--force", action="store_true",
        help="with --mirror: overwrite local changes made since the last sync")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="only show the row counts on both sides; change nothing")
    args = parser.parse_args()

    url = args.url or core_db.current_database_url()
    if not core_pg.is_postgres_url(url):
        sys.exit("Set --url or VOCAPP_DATABASE_URL to a postgresql://… address")

    # Provision first: when the server is up but the database is missing,
    # create it (requires CREATEDB rights for this user; otherwise the
    # note below carries the manual command).
    created, note = core_pg.ensure_database(url)
    if created:
        print("Database was missing — created it for you.")
    elif note:
        print("Provisioning skipped: %s" % note)

    ok, reason = core_pg.pg_backend_ready(url)
    if not ok:
        sys.exit(
            "PostgreSQL not ready: %s\n\n"
            "Create the database manually and re-run, e.g.:\n"
            "    sudo -u postgres createdb -O <your_pg_user> <dbname>\n"
            "or, when your user has CREATEDB rights:\n"
            "    createdb -h 127.0.0.1 -U <your_pg_user> <dbname>" % reason)

    db_path = core_db.current_db_file()
    print("Local file : %s" % db_path)
    print("Server     : %s" % _redact_url(url))

    pg_conn = core_pg.open_pg_connection(url)
    try:
        core_pg.init_postgres_schema(pg_conn)
        pg_conn.commit()
        src = core_db.connect_db(db_path=db_path)
        try:
            _print_counts("local ", _table_counts_sqlite(src))
            _print_counts("server", _server_counts(url))
            if args.dry_run:
                print("Dry run — nothing changed.")
                return
            if args.mirror:
                if core_db.mirror_postgres_to_sqlite(url, force=args.force):
                    src2 = core_db.connect_db(db_path=db_path)
                    try:
                        _print_counts("mirror now", _table_counts_sqlite(src2))
                    finally:
                        src2.close()
                else:
                    sys.exit(
                        "Mirror skipped: the local file changed since the "
                        "last sync. Re-run with --force to discard those "
                        "local edits, or push them first (default mode).")
            else:
                # Push + re-arm the mirror marker (single source of truth in
                # vocapp_core.db — the app's startup refresh continues from
                # here without the dirty-file guard tripping).
                core_db.push_sqlite_mirror_to_postgres(url)
                _print_counts("server now", _server_counts(url))
                print("Push complete — ids preserved, row counts verified.")
        finally:
            src.close()
    finally:
        pg_conn.close()


if __name__ == "__main__":
    main()

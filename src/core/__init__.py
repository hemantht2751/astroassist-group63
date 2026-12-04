
import sqlite3
from contextlib import contextmanager

from flask import current_app


@contextmanager
def get_db_connection():
    """
    Create and manage a SQLite database connection.

    The connection is automatically committed when successful
    and rolled back if an error occurs.
    """

    database_path = current_app.config["DATABASE"]

    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row

    # Enable foreign key support
    connection.execute("PRAGMA foreign_keys = ON")

    try:
        yield connection
        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()


def init_database(schema_path):
    """
    Initialize the database using the supplied SQL schema file.
    """

    with open(schema_path, "r", encoding="utf-8") as schema_file:
        schema_sql = schema_file.read()

    with get_db_connection() as connection:
        connection.executescript(schema_sql)

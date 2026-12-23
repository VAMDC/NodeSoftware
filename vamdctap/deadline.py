# -*- coding: utf-8 -*-
"""A time limit on the database work of one request."""

import logging
import time
from contextlib import contextmanager

from django.db import DatabaseError, connection

log = logging.getLogger('vamdc.tap')


class QueryTimeout(Exception):
    pass


@contextmanager
def queryDeadline(seconds):
    """ Raise QueryTimeout if the enclosed queries take longer than this.

    Two checks, since neither is enough alone: before every statement, for
    code that runs many short ones, and inside the database, for a single long
    one (SQLite, MariaDB and MySQL; elsewhere only the first check applies).
    No limit if seconds is None or 0.
    """
    if not seconds:
        yield
        return

    end = time.monotonic() + seconds
    expired = lambda: time.monotonic() > end

    def check(execute, sql, params, many, context):
        if expired():
            raise QueryTimeout()
        return execute(sql, params, many, context)

    connection.ensure_connection()
    limitStatement(seconds, expired)
    try:
        with connection.execute_wrapper(check):
            yield
    except Exception as e:
        if expired():
            raise QueryTimeout() from e
        raise
    finally:
        # the connection may be reused, and the streaming of a large result
        # is allowed to take longer
        if connection.connection is not None:
            limitStatement(None, None)


def limitStatement(seconds, expired):
    if connection.vendor == 'sqlite':
        connection.connection.set_progress_handler(expired, 100000)
    elif connection.vendor == 'mysql':
        with connection.cursor() as cursor:
            if connection.mysql_is_mariadb:
                name, value = 'max_statement_time', seconds
            else:
                name, value = 'max_execution_time', seconds and int(seconds * 1000)
            try:
                cursor.execute('SET SESSION %s = %s' % (name, value or 'DEFAULT'))
            except DatabaseError as e:
                # better a query without this limit than none at all
                log.warning('Could not set %s: %s' % (name, e))

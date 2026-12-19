"""Database access for the ops console. Uses the restricted acquiral_ops
role (OPS_DATABASE_URL): it can read/manage subscription, account, pricing,
and referral payout metadata only, with zero privileges on any customer
accounting, payroll, invoicing, fixed-asset, bank, or password-hash data."""
from contextlib import contextmanager
import os

import psycopg2
import psycopg2.extras


def enabled():
    return bool(os.environ.get("OPS_DATABASE_URL") and os.environ.get("OPS_HOST"))


def _connect():
    return psycopg2.connect(os.environ["OPS_DATABASE_URL"], connect_timeout=5)


def _run(sql, params, mode):
    conn = _connect()
    try:
        with conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                if mode == "all":
                    return [dict(r) for r in cur.fetchall()]
                if mode == "one":
                    row = cur.fetchone()
                    return dict(row) if row else None
                return cur.rowcount
    finally:
        conn.close()


@contextmanager
def transaction():
    """Atomic multi-statement transaction using the least-privilege acquiral_ops role."""
    conn = _connect()
    try:
        with conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                yield cur
    finally:
        conn.close()


def rows(sql, params=None):
    return _run(sql, params, "all")


# Alias retained for compatibility
all = rows


def one(sql, params=None):
    return _run(sql, params, "one")


def execute(sql, params=None):
    return _run(sql, params, "exec")

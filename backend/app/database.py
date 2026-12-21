"""A real, bounded PostgreSQL readiness check using libpq environment variables."""

import asyncio

import psycopg


async def check_database() -> None:
    # PGHOST, PGPORT, PGDATABASE, PGUSER and PGPASSWORD come from Compose.
    # Avoid a URL so passwords do not need URL encoding or appear in logs.
    async with asyncio.timeout(5):
        async with await psycopg.AsyncConnection.connect(
            connect_timeout=3,
            autocommit=True,
            options="-c statement_timeout=3000 -c default_transaction_read_only=on",
        ) as connection:
            cursor = await connection.execute("SELECT 1")
            if await cursor.fetchone() != (1,):
                raise psycopg.OperationalError("Unexpected database health response")

import logging
from typing import AsyncGenerator
from uuid import UUID
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncAttrs,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

logger = logging.getLogger("docuvault.database")

# 1. Asynchronous SQLAlchemy 2.0+ Engine
engine: AsyncEngine = create_async_engine(
    settings.async_database_url,
    pool_size=settings.DATABASE_POOL_SIZE,
    max_overflow=settings.DATABASE_MAX_OVERFLOW,
    pool_timeout=settings.DATABASE_POOL_TIMEOUT,
    pool_pre_ping=settings.DATABASE_POOL_PRE_PING,
    echo=settings.DEBUG,
    future=True,
)

# 2. Asynchronous Session Factory
AsyncSessionLocal: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


# 3. Modern Declarative Base with Async Attribute Support
class Base(AsyncAttrs, DeclarativeBase):
    """Base class for all SQLAlchemy ORM models in DocuVault AI."""

    pass


# 4. Row-Level Multi-Tenant Context Scoping
async def set_session_tenant(session: AsyncSession, tenant_id: UUID) -> None:
    """
    Sets the PostgreSQL transaction-local tenant context variable safely using set_config().
    Guaranteed to reset automatically when the transaction finishes (is_local = true).
    """
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tenant_id, true);"),
        {"tenant_id": str(tenant_id)},
    )


# 5. Dependency Injection Provider for FastAPI Routes
async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Yields an asynchronous database session.
    Guarantees session closure and automated rollback in case of unhandled exceptions.
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception as exc:
            logger.error("Database transaction rolled back due to error: %s", exc, exc_info=True)
            await session.rollback()
            raise
        finally:
            await session.close()


# 6. Database Initialization & Extension Management
async def init_db_extensions() -> None:
    """
    Verifies database connectivity, enables pgvector, and creates all tables/indexes.
    Executed during application lifespan startup.
    """
    # Import models locally to guarantee they are registered with Base metadata
    from app.models.document import Document, DocumentChunk, DocumentExtraction  # noqa: F401

    logger.info("Initializing database connection, pgvector extension, and multi-tenant schema...")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))

        logger.info("Ensuring all relational tables and vector indexes exist...")
        await conn.run_sync(Base.metadata.create_all)

        # Enforce PostgreSQL Row-Level Security (RLS) policies bound to app.current_tenant_id
        for table_name in ("documents", "document_chunks", "document_extractions"):
            await conn.execute(text(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;"))
            await conn.execute(
                text(
                    f"""
                    DO $$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_policies
                            WHERE schemaname = current_schema()
                              AND tablename = '{table_name}'
                              AND policyname = 'tenant_isolation_{table_name}'
                        ) THEN
                            CREATE POLICY tenant_isolation_{table_name} ON {table_name}
                                USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)
                                WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);
                        END IF;
                    END
                    $$;
                    """
                )
            )
        logger.info("PostgreSQL Row-Level Security (RLS) tenant isolation policies verified.")

        result = await conn.execute(
            text("SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';")
        )
        row = result.fetchone()
        if row:
            logger.info("pgvector extension verified: %s (version %s)", row[0], row[1])
        else:
            logger.warning("pgvector extension was created but could not be queried.")


async def close_db_connection() -> None:
    """Disposes the async engine pool gracefully during application shutdown."""
    logger.info("Closing asynchronous database connection pool...")
    await engine.dispose()
    logger.info("Database connection pool disposed successfully.")

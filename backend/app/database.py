from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

from app.config.settings import settings


engine = create_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True
)


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)


class Base(DeclarativeBase):
    pass


def get_db():
    connection = engine.connect()
    # Keep a Session-bound external connection pinned across Session.commit().
    db = SessionLocal(
        bind=connection,
        join_transaction_mode="control_fully",
    )

    try:
        yield db
    finally:
        try:
            db.close()
        finally:
            connection.close()
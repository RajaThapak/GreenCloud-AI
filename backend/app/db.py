# app/db.py
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from .config import settings


def normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = f"postgresql://{url[len('postgres://'):]}"
    if url.startswith("postgresql://"):
        url = f"postgresql+psycopg://{url[len('postgresql://'):]}"
    return url


engine = create_engine(normalize_database_url(settings.database_url))
SessionLocal = sessionmaker(engine)

class Base(DeclarativeBase):
    pass
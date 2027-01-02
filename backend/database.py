import os
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is not set. Copy backend/.env.example to backend/.env "
        "and set DATABASE_URL before starting the backend."
    )

# Render / some hosted Postgres providers use postgres:// instead of postgresql://
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

engine_kwargs = {
    "pool_pre_ping": True,   # Tests & replaces dead DB connections before checkout
    "pool_recycle": 300,     # Recycles idle connections every 5 min before pooler drops them
    "pool_size": 4,          # Stays safely under Supabase Free's 15-client Session pooler cap
    "max_overflow": 3,
}

if DATABASE_URL.startswith("postgresql"):
    connect_args = {
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    }
    if "sslmode=" not in DATABASE_URL:
        needs_ssl = ".render.com" in DATABASE_URL or ".supabase.com" in DATABASE_URL
        connect_args["sslmode"] = "require" if needs_ssl else "prefer"
    engine_kwargs["connect_args"] = connect_args

engine = create_engine(DATABASE_URL, **engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
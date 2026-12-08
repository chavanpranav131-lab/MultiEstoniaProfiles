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
    "pool_recycle": 300,     # Recycles idle connections every 5 min before Render drops them
    "pool_size": 5,
    "max_overflow": 10,
}

if DATABASE_URL.startswith("postgresql"):
    # External Render Postgres URLs require SSL; internal URLs work with 'prefer'
    ssl_mode = "require" if ".render.com" in DATABASE_URL else "prefer"
    engine_kwargs["connect_args"] = {
        "sslmode": ssl_mode,
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    }

engine = create_engine(DATABASE_URL, **engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
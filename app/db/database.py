from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from app.core.config import settings

# Connection pool configuration for production stability (especially cloud DBs like Supabase/Neon/Render)
engine_kwargs = {
    # Automatically test connections with a lightweight ping before reuse.
    # Prevents "server closed the connection unexpectedly" errors when idle.
    "pool_pre_ping": True,
}

# If using PostgreSQL, configure pool limits and recycling
if settings.DATABASE_URL.startswith("postgresql"):
    engine_kwargs.update({
        "pool_size": 10,       # Keep up to 10 persistent connections
        "max_overflow": 20,    # Allow up to 20 temporary connections during traffic spikes
        "pool_recycle": 1800,  # Recycle connections after 30 minutes to prevent stale dropped sockets
    })

# Create the SQLAlchemy Engine
engine = create_engine(settings.DATABASE_URL, **engine_kwargs)

# Create a SessionLocal class for database sessions
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for our database models to inherit from
Base = declarative_base()

# Dependency to get the database session in our routes
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

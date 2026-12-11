import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

# Lectura de cadena de conexión desde variable de entorno (Neon PostgreSQL)
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://user:password@ep-sample-123456.us-east-2.aws.neon.tech/neondb?sslmode=require")

# Si la URL proviene de Heroku/Neon con formato postgres://, adaptar a postgresql://
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=300,
    pool_size=10,
    max_overflow=20
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
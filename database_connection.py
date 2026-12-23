import os
import shlex
from urllib.parse import quote_plus
from dotenv import load_dotenv
from sqlalchemy import create_engine

load_dotenv()

DATABASE_URL = os.getenv("NL2SQL_APP_DB_DSN") or os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise ValueError(
        "NL2SQL_APP_DB_DSN or DATABASE_URL is not set in the environment or .env file"
    )

if DATABASE_URL.startswith("postgresql://") or DATABASE_URL.startswith("postgresql+"):
    sqlalchemy_url = DATABASE_URL
else:
    parts = dict(
        item.split("=", 1)
        for item in shlex.split(DATABASE_URL)
        if "=" in item
    )
    if "host" not in parts or "dbname" not in parts:
        raise ValueError(
            "DATABASE_URL/NL2SQL_APP_DB_DSN must be a PostgreSQL SQLAlchemy URL "
            "or a libpq keyword DSN containing host and dbname."
        )
    user = quote_plus(parts.get("user", ""))
    password = quote_plus(parts.get("password", ""))
    auth = f"{user}:{password}@ " if user or password else ""
    auth = auth.replace("@ ", "@")
    sqlalchemy_url = (
        f"postgresql+psycopg://{auth}{parts['host']}:{parts.get('port', '5432')}/{parts['dbname']}"
    )

engine = create_engine(sqlalchemy_url)

with engine.connect() as connection:
    print("Database connected successfully")
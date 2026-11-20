import os

from sqlalchemy import create_engine, inspect, text


def upgrade(engine):
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE producto "
                "ADD COLUMN IF NOT EXISTS imagen_url VARCHAR(500)"
            ))
        return

    columnas = {
        columna["name"]
        for columna in inspect(engine).get_columns("producto")
    }
    if "imagen_url" not in columnas:
        with engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE producto ADD COLUMN imagen_url VARCHAR(500)"
            ))


def main():
    database_url = os.environ.get(
        "DATABASE_URL",
        "sqlite:///instance/tpv.db"
    )
    if database_url.startswith("postgres://"):
        database_url = database_url.replace(
            "postgres://",
            "postgresql://",
            1
        )

    engine = create_engine(database_url)
    try:
        upgrade(engine)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

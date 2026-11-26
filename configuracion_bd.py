"""URL de la base de datos: la misma conversión para la app y los tests."""


def normalizar_url_base_datos(url):
    """Supabase/Heroku dan "postgres://"; SQLAlchemy necesita "postgresql://".

    El driver lo elige SQLAlchemy según la URL: "postgresql://" usa psycopg2
    y "postgresql+psycopg://" usa psycopg (versión 3).
    """

    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url

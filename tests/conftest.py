import atexit
import os
import re
import secrets
import tempfile

import pytest


# Base de datos de los tests:
# - Sin TEST_DATABASE_URL: SQLite en un archivo temporal (como siempre).
# - Con TEST_DATABASE_URL: PostgreSQL, SIEMPRE dentro de un esquema propio y
#   temporal ("pytest_<aleatorio>") que se crea al empezar y se borra entero
#   al terminar (también si fallan los tests). Nunca se crean ni se borran
#   tablas en "public". La URL no se imprime nunca.

_database_file = os.path.join(
    tempfile.gettempdir(),
    "tpv-superadmin-tests-{}.db".format(os.getpid())
)
TEST_DATABASE_URL = (os.environ.get("TEST_DATABASE_URL") or "").strip()
USA_POSTGRESQL = bool(TEST_DATABASE_URL)
ESQUEMA_PRUEBAS = None
_motor_admin = None
_tablas_creadas = False


def _identidad_bd(url):
    """(motor, host, puerto, base, usuario) de una URL, para compararlas sin
    depender de cómo estén escritas."""
    from sqlalchemy.engine import make_url

    from configuracion_bd import normalizar_url_base_datos

    u = make_url(normalizar_url_base_datos(url))
    return (u.get_backend_name(), (u.host or "").lower(), u.port or 5432, u.database, u.username)


def _es_postgresql(conexion_dbapi):
    modulo = type(conexion_dbapi).__module__ or ""
    return modulo.startswith(("psycopg", "psycopg2", "pg8000"))


def _preparar_postgresql():
    global ESQUEMA_PRUEBAS, _motor_admin
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.engine import Engine, make_url
    from sqlalchemy.pool import NullPool

    from configuracion_bd import normalizar_url_base_datos

    # Misma conversión de URL (y por tanto el mismo driver) que app.py.
    url = normalizar_url_base_datos(TEST_DATABASE_URL)
    try:
        backend = make_url(url).get_backend_name()
    except Exception:
        pytest.exit("TEST_DATABASE_URL no es una URL de base de datos válida", returncode=2)
    if backend != "postgresql":
        pytest.exit("TEST_DATABASE_URL debe ser una base PostgreSQL", returncode=2)

    # a) Nunca contra la base de la app.
    produccion = (os.environ.get("DATABASE_URL") or "").strip()
    if produccion:
        try:
            misma = (normalizar_url_base_datos(produccion) == url
                     or _identidad_bd(produccion) == _identidad_bd(url))
        except Exception:
            misma = normalizar_url_base_datos(produccion) == url
        if misma:
            pytest.exit(
                "TEST_DATABASE_URL apunta a la misma base que DATABASE_URL: "
                "no se ejecutan los tests para no tocar datos reales",
                returncode=2,
            )

    # Con un pooler en modo transacción (Supabase, puerto 6543) cada
    # transacción puede ir por otra conexión real y el search_path no se
    # mantiene: las tablas podrían acabar fuera del esquema temporal.
    if make_url(url).port == 6543:
        pytest.exit(
            "TEST_DATABASE_URL usa el pooler en modo transacción (puerto 6543). "
            "Usa la conexión directa o el pooler en modo sesión (puerto 5432)",
            returncode=2,
        )

    # El mismo driver que la app en producción (con "postgresql://",
    # SQLAlchemy 2.1 usa psycopg 3).
    try:
        make_url(url).get_dialect().import_dbapi()
    except ImportError as exc:
        pytest.exit(
            f"Falta el driver de PostgreSQL ({exc.name}). Instálalo con: "
            "python -m pip install -r requirements.txt",
            returncode=2,
        )

    # b) Esquema propio y temporal.
    ESQUEMA_PRUEBAS = "pytest_" + secrets.token_hex(4)
    _motor_admin = create_engine(url, poolclass=NullPool)
    _motor_admin._pytest_admin = True

    @event.listens_for(Engine, "connect")
    def _search_path_al_conectar(conexion_dbapi, _registro):
        # Todas las conexiones PostgreSQL de los tests (también las de la
        # app) solo ven el esquema temporal: ni siquiera "public".
        if ESQUEMA_PRUEBAS and _es_postgresql(conexion_dbapi):
            cursor = conexion_dbapi.cursor()
            cursor.execute(f'SET search_path TO "{ESQUEMA_PRUEBAS}"')
            cursor.close()
            conexion_dbapi.commit()

    with _motor_admin.begin() as conexion:
        conexion.execute(text(f'CREATE SCHEMA "{ESQUEMA_PRUEBAS}"'))
    atexit.register(_borrar_esquema)

    # La app usa la base de pruebas (solo dentro de este proceso).
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL


def _borrar_esquema():
    """DROP SCHEMA ... CASCADE del esquema temporal (una sola vez)."""
    global ESQUEMA_PRUEBAS
    esquema = ESQUEMA_PRUEBAS
    if not esquema or _motor_admin is None:
        return
    # Solo el esquema con el nombre que hemos generado.
    assert re.fullmatch(r"pytest_[0-9a-f]{8}", esquema), esquema
    try:
        from app import db

        db.session.remove()
        db.engine.dispose()
    except Exception:
        pass
    from sqlalchemy import text

    with _motor_admin.begin() as conexion:
        conexion.execute(text(f'DROP SCHEMA IF EXISTS "{esquema}" CASCADE'))
    _motor_admin.dispose()
    ESQUEMA_PRUEBAS = None


if USA_POSTGRESQL:
    _preparar_postgresql()
else:
    os.environ["DATABASE_URL"] = "sqlite:///" + _database_file.replace("\\", "/")
os.environ["SECRET_KEY"] = "test-secret-" + ("x" * 48)
os.environ["SESSION_COOKIE_SECURE"] = "false"


def pytest_report_header(config):
    if USA_POSTGRESQL:
        return f"base de datos: PostgreSQL (esquema temporal {ESQUEMA_PRUEBAS})"
    return "base de datos: SQLite"


def pytest_sessionstart(session):
    if not USA_POSTGRESQL:
        return
    # Antes de ejecutar ningún test: la conexión de la app trabaja en el
    # esquema temporal (y no en "public").
    from sqlalchemy import text

    from app import app, db

    with app.app_context():
        esquema = db.session.execute(text("SELECT current_schema()")).scalar()
        db.session.remove()
    if esquema != ESQUEMA_PRUEBAS:
        _borrar_esquema()
        pytest.exit(
            f"La conexión de la app no usa el esquema temporal (usa {esquema!r}); "
            "no se ejecutan los tests",
            returncode=2,
        )


class AlmacenamientoFalso:
    """Sustituye a Supabase Storage en los tests (sin red)."""

    def __init__(self):
        self.subidas = []
        self.eliminadas = []
        self.fallar_subida = False

    def subir(self, contenido):
        from almacenamiento_imagenes import ErrorAlmacenamiento

        if self.fallar_subida:
            raise ErrorAlmacenamiento("No se pudo guardar la imagen en el almacenamiento")
        url = (
            "https://ejemplo.supabase.co/storage/v1/object/public/"
            "productos/productos/{:032x}.webp".format(len(self.subidas) + 1)
        )
        self.subidas.append((url, contenido))
        return url

    def eliminar(self, url):
        self.eliminadas.append(url)
        return True


@pytest.fixture(autouse=True)
def almacenamiento(monkeypatch):
    import app as modulo_app

    falso = AlmacenamientoFalso()
    monkeypatch.setattr(modulo_app, "subir_imagen_producto", falso.subir)
    monkeypatch.setattr(modulo_app, "eliminar_imagen_producto", falso.eliminar)
    return falso


class Reloj:
    """Reloj del negocio controlable: fija la hora local (Bogotá) y avanza
    1 ms en cada lectura, como el tiempo real."""

    def __init__(self, monkeypatch):
        import hora_negocio

        self.actual = None
        monkeypatch.setattr(hora_negocio, "_ahora_utc", self._leer)

    def _leer(self):
        from datetime import timedelta

        self.actual += timedelta(milliseconds=1)
        return self.actual

    def fijar(self, local):
        """local: datetime sin zona, en hora de Bogotá."""
        from datetime import timezone

        from hora_negocio import ZONA_HORARIA_NEGOCIO

        self.actual = local.replace(tzinfo=ZONA_HORARIA_NEGOCIO).astimezone(timezone.utc)


@pytest.fixture
def reloj(monkeypatch):
    return Reloj(monkeypatch)


def vaciar_tablas_postgresql(db):
    """Mismo estado que drop_all + create_all (tablas vacías y contadores
    desde 1), mucho más rápido en una base remota."""
    global _tablas_creadas
    from sqlalchemy import text

    if not _tablas_creadas:
        db.create_all()
        _tablas_creadas = True
    tablas = ", ".join(f'"{tabla.name}"' for tabla in db.metadata.sorted_tables)
    db.session.execute(text(f"TRUNCATE TABLE {tablas} RESTART IDENTITY CASCADE"))
    db.session.commit()


@pytest.fixture(autouse=True)
def isolated_database():
    from app import app, db

    with app.app_context():
        db.session.remove()
        if USA_POSTGRESQL:
            vaciar_tablas_postgresql(db)
            yield
            db.session.remove()
        else:
            db.drop_all()
            db.create_all()
            yield
            db.session.remove()
            db.drop_all()


def pytest_sessionfinish(session, exitstatus):
    if USA_POSTGRESQL:
        # Se borra el esquema temporal entero, pasen o fallen los tests.
        _borrar_esquema()
        return
    from app import app, db

    with app.app_context():
        db.session.remove()
        db.engine.dispose()
    for suffix in ("", "-wal", "-shm"):
        path = _database_file + suffix
        if os.path.exists(path):
            os.remove(path)

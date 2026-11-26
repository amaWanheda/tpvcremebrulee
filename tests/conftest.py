import os
import tempfile

import pytest


_database_file = os.path.join(
    tempfile.gettempdir(),
    "tpv-superadmin-tests-{}.db".format(os.getpid())
)
os.environ["DATABASE_URL"] = "sqlite:///" + _database_file.replace("\\", "/")
os.environ["SECRET_KEY"] = "test-secret-" + ("x" * 48)
os.environ["SESSION_COOKIE_SECURE"] = "false"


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


@pytest.fixture(autouse=True)
def isolated_database():
    from app import app, db

    with app.app_context():
        db.session.remove()
        db.drop_all()
        db.create_all()
        yield
        db.session.remove()
        db.drop_all()


def pytest_sessionfinish(session, exitstatus):
    from app import app, db

    with app.app_context():
        db.session.remove()
        db.engine.dispose()
    for suffix in ("", "-wal", "-shm"):
        path = _database_file + suffix
        if os.path.exists(path):
            os.remove(path)

"""Hora única del negocio (America/Bogota) en toda la app.

El servidor de producción (Vercel) funciona en UTC: sin esto, desde las
19:00 de Colombia todo quedaría con la fecha del día siguiente.
"""

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import DateTime

import hora_negocio
import models
from app import db
from hora_negocio import ahora_negocio, hoy_negocio
from models import Caja, Cuenta, MovimientoDisponibilidad, Producto, Venta

from tests.test_anulacion_cobros import cliente_de, cobrar
from tests.test_superadmin_crud import crear_usuario


RAIZ = Path(__file__).resolve().parent.parent

# 02:00 UTC del 26 de noviembre = 21:00 del 25 en Bogotá (UTC-5).
INSTANTE_UTC = datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)
DIA_BOGOTA = date(2026, 11, 25)


@pytest.fixture
def servidor_en_utc(monkeypatch):
    """Fija el reloj en un instante en que UTC ya va por el día siguiente."""
    monkeypatch.setattr(hora_negocio, "_ahora_utc", lambda: INSTANTE_UTC)


def test_ahora_y_hoy_son_de_bogota_aunque_utc_vaya_un_dia_por_delante(servidor_en_utc):
    assert INSTANTE_UTC.date() == date(2026, 11, 26)
    assert ahora_negocio() == datetime(2026, 11, 25, 21, 0)
    assert ahora_negocio().tzinfo is None
    assert hoy_negocio() == DIA_BOGOTA


def test_no_depende_de_la_variable_tz(monkeypatch, servidor_en_utc):
    import time

    for zona in ("UTC", "Asia/Tokyo"):
        monkeypatch.setenv("TZ", zona)
        if hasattr(time, "tzset"):
            time.tzset()
        assert ahora_negocio() == datetime(2026, 11, 25, 21, 0)
    monkeypatch.delenv("TZ")
    if hasattr(time, "tzset"):
        time.tzset()


def test_venta_de_las_21_queda_con_la_fecha_de_ese_dia_y_entra_en_su_arqueo(servidor_en_utc):
    cajero = crear_usuario("Cajero")
    caja = Caja(apertura=10000, usuario_id=cajero.id)
    producto = Producto(nombre="Croissant", precio=4000, categoria="Panes")
    db.session.add_all([caja, producto])
    db.session.commit()
    assert caja.fecha == datetime(2026, 11, 25, 21, 0)

    cliente = cliente_de(cajero)
    cuenta_id = cliente.post("/api/cuentas", json={"nombre": "Mesa 1"}).get_json()["cuenta"]["id"]
    assert cliente.post(f"/api/cuentas/{cuenta_id}/productos", json={"producto_id": producto.id}).status_code == 200
    cobrar(cliente, db.session.get(Cuenta, cuenta_id), efectivo=4000)

    db.session.expire_all()
    cuenta = db.session.get(Cuenta, cuenta_id)
    assert cuenta.fecha_creacion.date() == DIA_BOGOTA
    assert cuenta.fecha_cierre == datetime(2026, 11, 25, 21, 0)
    assert [venta.fecha.date() for venta in Venta.query] == [DIA_BOGOTA]

    admin = cliente_de(crear_usuario("Administrador"))
    arqueo = admin.get(f"/api/supervision/arqueo-diario?tipo_periodo=dia&fecha={DIA_BOGOTA}")
    assert arqueo.status_code == 200, arqueo.get_json()
    assert arqueo.get_json()["totales"]["ventas_total"] == 4000
    # El 26 todavía es futuro en Colombia.
    manana = admin.get("/api/supervision/arqueo-diario?tipo_periodo=dia&fecha=2026-11-26")
    assert manana.status_code == 400
    assert "futura" in manana.get_json()["mensaje"]


def test_reinicio_diario_usa_el_mismo_dia(servidor_en_utc):
    reiniciar = Producto(nombre="Torta", precio=9500, categoria="Postres", ilimitado=False,
                         cantidad_disponible=4, reinicio_diario=True,
                         fecha_disponibilidad=DIA_BOGOTA - timedelta(days=1))
    de_hoy = Producto(nombre="Pan", precio=800, categoria="Panes", ilimitado=False,
                      cantidad_disponible=6, reinicio_diario=True, fecha_disponibilidad=DIA_BOGOTA)
    db.session.add_all([reiniciar, de_hoy])
    db.session.commit()

    cliente = cliente_de(crear_usuario("Cajero"))
    datos = {p["nombre"]: p for p in cliente.get("/api/productos").get_json()}
    # Lo del 25 por la noche sigue siendo de hoy, aunque en UTC ya sea el 26.
    assert datos["Pan"]["cantidad_disponible"] == 6
    assert datos["Torta"]["cantidad_disponible"] == 0

    db.session.expire_all()
    assert db.session.get(Producto, reiniciar.id).fecha_disponibilidad == DIA_BOGOTA
    assert db.session.get(Producto, de_hoy.id).fecha_disponibilidad == DIA_BOGOTA
    movimiento = MovimientoDisponibilidad.query.one()
    assert movimiento.fecha == datetime(2026, 11, 25, 21, 0)


def test_las_plantillas_reciben_la_hora_del_negocio(servidor_en_utc):
    html = cliente_de(crear_usuario("Administrador")).get("/supervision-cajas").get_data(as_text=True)
    assert 'ahora: "2026-11-25T21:00:00"' in html
    assert "function hoyNegocioIso()" in html


def test_todas_las_fechas_por_defecto_usan_la_hora_del_negocio():
    columnas = [
        (modelo.__name__, columna.name, columna.default)
        for modelo in vars(models).values()
        if isinstance(modelo, type) and issubclass(modelo, models.db.Model) and hasattr(modelo, "__table__")
        for columna in modelo.__table__.columns
        if isinstance(columna.type, DateTime) and columna.default is not None
    ]
    assert len(columnas) >= 14
    for modelo, columna, defecto in columnas:
        assert getattr(defecto.arg, "__wrapped__", defecto.arg).__name__ == "ahora_negocio", (modelo, columna)


def test_no_queda_ningun_reloj_del_servidor():
    prohibido = re.compile(r"datetime\.now\(|datetime\.today\(|date\.today\(|utcnow\(|default=datetime\.now")
    archivos = [p for p in RAIZ.glob("*.py")] + list((RAIZ / "tests").glob("*.py"))
    for archivo in archivos:
        if archivo.name in ("hora_negocio.py", "test_hora_negocio.py"):
            continue
        texto = archivo.read_text(encoding="utf-8")
        assert not prohibido.search(texto), archivo.name

    # El frontend no decide "hoy" con el reloj del navegador.
    for archivo in [*RAIZ.glob("templates/*.html"), *RAIZ.glob("static/js/*.js")]:
        assert "new Date()" not in archivo.read_text(encoding="utf-8"), archivo.name

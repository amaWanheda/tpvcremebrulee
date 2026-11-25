from datetime import datetime, timedelta

import pytest

from app import app, db
from hora_negocio import ahora_negocio
from models import Caja, Cuenta, DetalleCuenta, Gasto, Venta

from tests.test_anulacion_cobros import (
    anular,
    cliente_de,
    cobrar,
    crear_cuenta_abierta,
    preparar_caja,
)
from tests.test_superadmin_crud import crear_usuario


URL = "/api/supervision/cajas"


def caja_en_lista(cliente, caja_id, **parametros):
    respuesta = cliente.get(URL, query_string=parametros)
    assert respuesta.status_code == 200, respuesta.get_json()
    return next(
        caja for caja in respuesta.get_json()["cajas"]
        if caja["id"] == caja_id
    )


@pytest.fixture
def escenario():
    """Caja con 8.000 en efectivo (Mesa 1) y 4.000 mixto (Mesa 2)."""
    cajero, caja, producto = preparar_caja(apertura=10000)
    cliente_cajero = cliente_de(cajero)

    mesa_1 = crear_cuenta_abierta(cajero, producto, 2, "Mesa 1")
    cobrar(cliente_cajero, mesa_1, efectivo=8000)
    mesa_2 = crear_cuenta_abierta(cajero, producto, 1, "Mesa 2")
    cobrar(cliente_cajero, mesa_2, efectivo=1000, tarjeta=3000)

    return {
        "cajero": cajero,
        "cliente_cajero": cliente_cajero,
        "caja_id": caja.id,
        "producto": producto,
        "mesa_1_id": mesa_1.id,
        "mesa_2_id": mesa_2.id,
        "admin": cliente_de(crear_usuario("Administrador")),
    }


def cerrar(cliente_cajero, desglose):
    respuesta = cliente_cajero.post("/api/caja/cierre", json={
        "desglose_efectivo": desglose,
        "desactivar_electronicos": True,
    })
    assert respuesta.status_code == 200, respuesta.get_json()


# ---------- total_ventas y diferencia ----------

def test_caja_abierta_devuelve_ventas_hasta_el_momento_y_sin_diferencia(escenario):
    caja = caja_en_lista(escenario["admin"], escenario["caja_id"])

    assert caja["abierta"] is True
    assert caja["total_ventas"] == 12000
    assert caja["ventas"] == 12000
    assert caja["ventas_efectivo"] == 9000
    assert caja["ventas_tarjeta"] == 3000
    assert caja["esperada"] == 19000
    assert caja["diferencia"] is None


def test_caja_cerrada_cuadrada(escenario):
    # Esperado: 10.000 + 9.000 = 19.000.
    cerrar(escenario["cliente_cajero"], {"10000": 1, "5000": 1, "2000": 2})

    caja = caja_en_lista(escenario["admin"], escenario["caja_id"])

    assert caja["abierta"] is False
    assert caja["total_ventas"] == 12000
    assert caja["diferencia"] == 0


@pytest.mark.parametrize(("desglose", "diferencia"), [
    ({"20000": 1, "500": 1}, 1500),      # sobrante
    ({"5000": 1, "2000": 2}, -10000),    # faltante
])
def test_caja_cerrada_con_diferencia(escenario, desglose, diferencia):
    cerrar(escenario["cliente_cajero"], desglose)

    caja = caja_en_lista(escenario["admin"], escenario["caja_id"])

    assert caja["diferencia"] == diferencia


def test_excluye_las_cuentas_anuladas(escenario):
    assert anular(escenario["admin"], escenario["mesa_1_id"]).status_code == 200

    caja = caja_en_lista(escenario["admin"], escenario["caja_id"])

    assert caja["total_ventas"] == 4000
    assert caja["ventas_efectivo"] == 1000
    assert caja["esperada"] == 11000


def test_anular_en_caja_cerrada_actualiza_la_diferencia_de_la_lista(escenario):
    cerrar(escenario["cliente_cajero"], {"10000": 1, "5000": 1, "2000": 2})
    assert caja_en_lista(escenario["admin"], escenario["caja_id"])["diferencia"] == 0

    assert anular(escenario["admin"], escenario["mesa_1_id"]).status_code == 200

    caja = caja_en_lista(escenario["admin"], escenario["caja_id"])
    assert caja["total_ventas"] == 4000
    # Contado 19.000; esperado ahora 10.000 + 1.000 = 11.000.
    assert caja["diferencia"] == 8000


def test_suma_ventas_directas_y_resta_gastos(escenario):
    caja_id = escenario["caja_id"]
    db.session.add_all([
        Venta(producto="Pan", precio=1500, metodo_pago="Transferencia",
              usuario_id=escenario["cajero"].id, caja_id=caja_id),
        # Las ventas de tipo "Cuenta" ya están en los pagos de la cuenta.
        Venta(producto="Pan", precio=99999, metodo_pago="Cuenta",
              usuario_id=escenario["cajero"].id, caja_id=caja_id),
        Gasto(valor=2500, categoria="Insumos", concepto="Leche",
              usuario_id=escenario["cajero"].id, caja_id=caja_id),
    ])
    db.session.commit()

    caja = caja_en_lista(escenario["admin"], caja_id)

    assert caja["ventas_transferencia"] == 1500
    assert caja["total_ventas"] == 13500
    assert caja["gastos"] == 2500
    assert caja["esperada"] == 10000 + 9000 - 2500


def test_cada_caja_tiene_sus_propios_totales():
    cajero_a, caja_a, producto = preparar_caja(apertura=0)
    cajero_b = crear_usuario("Cajero")
    caja_b = Caja(apertura=0, usuario_id=cajero_b.id)
    db.session.add(caja_b)
    db.session.commit()

    cuenta_a = crear_cuenta_abierta(cajero_a, producto, 3, "A")
    cobrar(cliente_de(cajero_a), cuenta_a, transferencia=12000)
    cuenta_b = crear_cuenta_abierta(cajero_b, producto, 1, "B")
    cobrar(cliente_de(cajero_b), cuenta_b, efectivo=4000)

    admin = cliente_de(crear_usuario("Administrador"))
    assert caja_en_lista(admin, caja_a.id)["total_ventas"] == 12000
    assert caja_en_lista(admin, caja_b.id)["total_ventas"] == 4000
    # El filtro por usuario sigue funcionando con la consulta agregada.
    filtradas = admin.get(URL, query_string={"usuario_id": cajero_b.id}).get_json()
    assert [caja["id"] for caja in filtradas["cajas"]] == [caja_b.id]


# ---------- Sin N+1 ----------

def contar_consultas(cliente, url):
    from sqlalchemy import event

    consultas = []

    def contar(conn, cursor, sentencia, *args):
        consultas.append(sentencia)

    event.listen(db.engine, "before_cursor_execute", contar)
    try:
        assert cliente.get(url).status_code == 200
    finally:
        event.remove(db.engine, "before_cursor_execute", contar)
    return len(consultas)


def test_el_numero_de_consultas_no_crece_con_las_cajas():
    admin = cliente_de(crear_usuario("Administrador"))

    def crear_cajas(cantidad):
        for _ in range(cantidad):
            cajero, caja, producto = preparar_caja()
            cuenta = crear_cuenta_abierta(cajero, producto, 1, "Mesa")
            cobrar(cliente_de(cajero), cuenta, efectivo=4000)

    crear_cajas(2)
    con_dos = contar_consultas(admin, URL)
    crear_cajas(6)
    con_ocho = contar_consultas(admin, URL)

    assert con_ocho == con_dos


# ---------- Paginación ----------

def test_cajas_de_diez_en_diez():
    cajero = crear_usuario("Cajero")
    inicio = ahora_negocio() - timedelta(days=30)
    db.session.add_all([
        Caja(apertura=0, usuario_id=cajero.id, abierta=False,
             fecha=inicio + timedelta(hours=indice))
        for indice in range(23)
    ])
    db.session.commit()
    admin = cliente_de(crear_usuario("Administrador"))

    primera = admin.get(URL).get_json()
    assert primera["paginacion"]["por_pagina"] == 10
    assert primera["paginacion"]["total_paginas"] == 3
    assert len(primera["cajas"]) == 10

    ultima = admin.get(URL, query_string={"pagina": 3}).get_json()
    assert len(ultima["cajas"]) == 3
    assert ultima["paginacion"]["tiene_siguiente"] is False


def test_cuentas_cobradas_de_diez_en_diez():
    cajero, caja, producto = preparar_caja()
    cliente_cajero = cliente_de(cajero)
    for indice in range(15):
        cuenta = crear_cuenta_abierta(cajero, producto, 1, f"Mesa {indice}")
        cobrar(cliente_cajero, cuenta, efectivo=4000)
    admin = cliente_de(crear_usuario("Administrador"))
    url = f"/api/supervision/cajas/{caja.id}/detalle"

    primera = admin.get(url).get_json()
    assert primera["paginacion_cuentas"]["por_pagina"] == 10
    assert primera["paginacion_cuentas"]["total_paginas"] == 2
    assert len(primera["cuentas"]) == 10

    segunda = admin.get(url, query_string={"pagina_cuentas": 2}).get_json()
    assert len(segunda["cuentas"]) == 5

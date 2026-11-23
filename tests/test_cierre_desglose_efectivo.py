import pytest

from app import app, db
from models import Caja

from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


def cajero_con_caja_abierta(apertura=50000):
    cajero = crear_usuario("Cajero")
    caja = Caja(apertura=apertura, usuario_id=cajero.id)
    db.session.add(caja)
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, cajero)
    return cliente, caja.id


def cerrar(cliente, **datos):
    datos.setdefault("desactivar_electronicos", True)
    return cliente.post("/api/caja/cierre", json=datos)


def test_cierre_con_desglose_valido_calcula_total_y_guarda_json():
    cliente, caja_id = cajero_con_caja_abierta(apertura=50000)

    respuesta = cerrar(cliente, desglose_efectivo={
        "100000": 2,
        "20000": 1,
        "500": 3,
        "50": 0,
    })

    assert respuesta.status_code == 200, respuesta.get_json()
    datos = respuesta.get_json()
    assert datos["cierre_efectivo"] == 221500
    assert datos["desglose_efectivo"] == {"100000": 2, "20000": 1, "500": 3}

    caja = db.session.get(Caja, caja_id)
    assert caja.abierta is False
    assert caja.cierre_efectivo == 221500
    assert caja.cierre_real == 221500
    assert caja.cierre_desglose_efectivo == {"100000": 2, "20000": 1, "500": 3}
    # Sin ventas ni gastos: esperado = apertura.
    assert caja.diferencia == 221500 - 50000


def test_el_total_enviado_por_el_cliente_se_ignora():
    cliente, caja_id = cajero_con_caja_abierta()

    respuesta = cerrar(
        cliente,
        cierre_efectivo=999999999,
        desglose_efectivo={"50000": 1},
    )

    assert respuesta.status_code == 200
    assert respuesta.get_json()["cierre_efectivo"] == 50000
    assert db.session.get(Caja, caja_id).cierre_efectivo == 50000


def test_cierre_con_desglose_vacio_tiene_total_cero():
    cliente, caja_id = cajero_con_caja_abierta(apertura=0)

    respuesta = cerrar(cliente, desglose_efectivo={})

    assert respuesta.status_code == 200
    caja = db.session.get(Caja, caja_id)
    assert caja.cierre_efectivo == 0
    assert caja.cierre_desglose_efectivo == {}
    assert caja.diferencia == 0


def test_cierre_sin_desglose_se_rechaza():
    cliente, caja_id = cajero_con_caja_abierta()

    respuesta = cerrar(cliente, cierre_efectivo=50000)

    assert respuesta.status_code == 400
    assert db.session.get(Caja, caja_id).abierta is True


@pytest.mark.parametrize("desglose", [
    {"300": 1},
    {"100000.0": 1},
    {"abc": 1},
    {"1": 5},
])
def test_denominacion_no_permitida_se_rechaza(desglose):
    cliente, caja_id = cajero_con_caja_abierta()

    respuesta = cerrar(cliente, desglose_efectivo=desglose)

    assert respuesta.status_code == 400
    assert "denominación" in respuesta.get_json()["mensaje"]
    assert db.session.get(Caja, caja_id).abierta is True


@pytest.mark.parametrize("cantidad", [-1, 2.5, 1.0, "3", True, None, 10001])
def test_cantidad_negativa_decimal_o_no_entera_se_rechaza(cantidad):
    cliente, caja_id = cajero_con_caja_abierta()

    respuesta = cerrar(cliente, desglose_efectivo={"10000": cantidad})

    assert respuesta.status_code == 400
    caja = db.session.get(Caja, caja_id)
    assert caja.abierta is True
    assert caja.cierre_desglose_efectivo is None


@pytest.mark.parametrize("desglose", [[["1000", 2]], "1000", 5])
def test_desglose_que_no_es_objeto_se_rechaza(desglose):
    cliente, caja_id = cajero_con_caja_abierta()

    respuesta = cerrar(cliente, desglose_efectivo=desglose)

    assert respuesta.status_code == 400
    assert db.session.get(Caja, caja_id).abierta is True


def test_cierre_mantiene_transferencias_y_tarjeta():
    cliente, caja_id = cajero_con_caja_abierta(apertura=0)

    respuesta = cliente.post("/api/caja/cierre", json={
        "desglose_efectivo": {"2000": 4},
        "cierre_transferencia": 15000,
        "cierre_tarjeta": 7000,
        "desactivar_electronicos": False,
    })

    assert respuesta.status_code == 200
    datos = respuesta.get_json()
    assert datos["cierre_efectivo"] == 8000
    assert datos["cierre_transferencia"] == 15000
    assert datos["cierre_tarjeta"] == 7000
    assert datos["recaudo_neto"] == 30000


def test_supervision_muestra_el_desglose_de_la_caja_cerrada():
    cliente_cajero, caja_id = cajero_con_caja_abierta()
    cerrar(cliente_cajero, desglose_efectivo={"1000": 7})

    caja_antigua = Caja(
        apertura=0,
        usuario_id=crear_usuario("Cajero").id,
        abierta=False,
        cierre_efectivo=1000,
    )
    db.session.add(caja_antigua)
    db.session.commit()

    admin = crear_usuario("Administrador")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    detalle = cliente.get(f"/api/supervision/cajas/{caja_id}/detalle").get_json()
    assert detalle["caja"]["cierre_desglose_efectivo"] == {"1000": 7}

    detalle = cliente.get(
        f"/api/supervision/cajas/{caja_antigua.id}/detalle"
    ).get_json()
    assert detalle["caja"]["cierre_desglose_efectivo"] is None

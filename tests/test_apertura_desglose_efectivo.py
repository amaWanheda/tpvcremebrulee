import pytest

from app import app, db
from models import Caja

from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


def cliente_cajero():
    cajero = crear_usuario("Cajero")
    cliente = app.test_client()
    iniciar_sesion(cliente, cajero)
    return cliente, cajero


def abrir(cliente, **datos):
    return cliente.post("/api/caja/apertura", json=datos)


def caja_de(usuario):
    return Caja.query.filter_by(usuario_id=usuario.id).one_or_none()


def test_apertura_con_desglose_valido_calcula_total_y_guarda_json():
    cliente, cajero = cliente_cajero()

    respuesta = abrir(cliente, desglose_efectivo={
        "50000": 1,
        "10000": 2,
        "1000": 5,
        "50": 4,
        "200": 0,
    })

    assert respuesta.status_code == 200, respuesta.get_json()
    datos = respuesta.get_json()
    assert datos["apertura"] == 75200
    assert datos["desglose_efectivo"] == {
        "50000": 1, "10000": 2, "1000": 5, "50": 4
    }

    caja = caja_de(cajero)
    assert caja.abierta is True
    assert caja.apertura == 75200
    assert caja.apertura_desglose_efectivo == {
        "50000": 1, "10000": 2, "1000": 5, "50": 4
    }
    assert caja.cierre_desglose_efectivo is None


def test_apertura_ignora_el_total_enviado_por_el_cliente():
    cliente, cajero = cliente_cajero()

    respuesta = abrir(
        cliente,
        apertura=999999999,
        desglose_efectivo={"20000": 3},
    )

    assert respuesta.status_code == 200
    assert respuesta.get_json()["apertura"] == 60000
    assert caja_de(cajero).apertura == 60000


def test_apertura_con_desglose_vacio_abre_con_cero():
    cliente, cajero = cliente_cajero()

    respuesta = abrir(cliente, desglose_efectivo={})

    assert respuesta.status_code == 200
    caja = caja_de(cajero)
    assert caja.apertura == 0
    assert caja.apertura_desglose_efectivo == {}


def test_apertura_sin_desglose_se_rechaza():
    cliente, cajero = cliente_cajero()

    respuesta = abrir(cliente, apertura=50000)

    assert respuesta.status_code == 400
    assert caja_de(cajero) is None


@pytest.mark.parametrize("desglose", [
    {"300": 1},
    {"25000": 1},
    {"abc": 1},
])
def test_apertura_con_denominacion_no_permitida_se_rechaza(desglose):
    cliente, cajero = cliente_cajero()

    respuesta = abrir(cliente, desglose_efectivo=desglose)

    assert respuesta.status_code == 400
    assert "denominación" in respuesta.get_json()["mensaje"]
    assert caja_de(cajero) is None


@pytest.mark.parametrize("cantidad", [-1, 2.5, 1.0, "3", True, None, 10001])
def test_apertura_con_cantidad_negativa_decimal_o_no_entera_se_rechaza(cantidad):
    cliente, cajero = cliente_cajero()

    respuesta = abrir(cliente, desglose_efectivo={"5000": cantidad})

    assert respuesta.status_code == 400
    assert caja_de(cajero) is None


def test_apertura_y_cierre_guardan_cada_uno_su_desglose():
    cliente, cajero = cliente_cajero()

    assert abrir(cliente, desglose_efectivo={"10000": 5}).status_code == 200
    respuesta = cliente.post("/api/caja/cierre", json={
        "desglose_efectivo": {"50000": 1, "500": 2},
        "desactivar_electronicos": True,
    })
    assert respuesta.status_code == 200

    caja = caja_de(cajero)
    assert caja.apertura == 50000
    assert caja.apertura_desglose_efectivo == {"10000": 5}
    assert caja.cierre_efectivo == 51000
    assert caja.cierre_desglose_efectivo == {"50000": 1, "500": 2}
    assert caja.diferencia == 1000

    admin = crear_usuario("Administrador")
    cliente_admin = app.test_client()
    iniciar_sesion(cliente_admin, admin)
    detalle = cliente_admin.get(
        f"/api/supervision/cajas/{caja.id}/detalle"
    ).get_json()["caja"]
    assert detalle["apertura_desglose_efectivo"] == {"10000": 5}
    assert detalle["cierre_desglose_efectivo"] == {"50000": 1, "500": 2}


def test_supervision_devuelve_null_en_cajas_antiguas():
    cajero = crear_usuario("Cajero")
    caja = Caja(apertura=30000, usuario_id=cajero.id)
    db.session.add(caja)
    db.session.commit()

    admin = crear_usuario("Administrador")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    detalle = cliente.get(
        f"/api/supervision/cajas/{caja.id}/detalle"
    ).get_json()["caja"]
    assert detalle["apertura_desglose_efectivo"] is None
    assert detalle["apertura"] == 30000

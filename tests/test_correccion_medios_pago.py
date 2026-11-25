from datetime import date, datetime, timedelta

import pytest

from app import app, db
from hora_negocio import ahora_negocio, hoy_negocio
from models import Auditoria, Caja, ConciliacionFondo, Cuenta, DetalleCuenta, Venta

from tests.test_anulacion_cobros import (
    anular,
    cliente_de,
    cobrar,
    crear_cuenta_abierta,
    preparar_caja,
)
from tests.test_superadmin_crud import crear_usuario


MOTIVO = "Se marcó efectivo pero pagó por transferencia"


def corregir(cliente, cuenta_id, efectivo=0, transferencia=0, tarjeta=0, motivo=MOTIVO):
    return cliente.post(
        f"/api/supervision/cuentas/{cuenta_id}/medios-pago",
        json={
            "pago_efectivo": efectivo,
            "pago_transferencia": transferencia,
            "pago_tarjeta": tarjeta,
            "motivo": motivo,
        },
    )


@pytest.fixture
def escenario():
    """Caja con dos cuentas: 8.000 en efectivo (recibió 10.000) y 4.000 mixto."""
    cajero, caja, producto = preparar_caja(apertura=10000)
    cliente_cajero = cliente_de(cajero)

    cuenta_efectivo = crear_cuenta_abierta(cajero, producto, 2, "Mesa 1")
    respuesta = cliente_cajero.post(
        f"/api/cuentas/{cuenta_efectivo.id}/confirmar",
        json={
            "pagos": {"Efectivo": 8000, "Transferencia": 0, "Tarjeta": 0},
            "efectivo_recibido": 10000,
        },
    )
    assert respuesta.status_code == 200, respuesta.get_json()

    cuenta_mixta = crear_cuenta_abierta(cajero, producto, 1, "Mesa 2")
    cobrar(cliente_cajero, cuenta_mixta, efectivo=1000, tarjeta=3000)

    return {
        "cajero": cajero,
        "cliente_cajero": cliente_cajero,
        "caja_id": caja.id,
        "producto": producto,
        "cuenta_efectivo_id": cuenta_efectivo.id,
        "cuenta_mixta_id": cuenta_mixta.id,
    }


def cuenta(cuenta_id):
    db.session.expire_all()
    return db.session.get(Cuenta, cuenta_id)


def assert_sin_cambios(cuenta_id):
    actual = cuenta(cuenta_id)
    assert actual.pago_efectivo == 8000
    assert actual.pago_transferencia == 0
    assert actual.metodo_pago == "Efectivo"
    assert actual.efectivo_recibido == 10000
    assert Auditoria.query.filter_by(accion="corregir_medios_pago").count() == 0


# ---------- Permisos ----------

@pytest.mark.parametrize("rol", ["Administrador", "SuperAdmin"])
def test_admin_y_superadmin_pueden_corregir(escenario, rol):
    cliente = cliente_de(crear_usuario(rol))
    respuesta = corregir(cliente, escenario["cuenta_efectivo_id"], transferencia=8000)

    assert respuesta.status_code == 200, respuesta.get_json()
    datos = respuesta.get_json()
    assert datos["metodo_pago"] == "Transferencia"

    corregida = cuenta(escenario["cuenta_efectivo_id"])
    assert corregida.pago_efectivo == 0
    assert corregida.pago_transferencia == 8000
    assert corregida.pago_tarjeta == 0
    assert corregida.metodo_pago == "Transferencia"
    # Sin efectivo: igual que confirmar_cuenta sin efectivo.
    assert corregida.efectivo_recibido == 0
    assert corregida.cambio_devuelto == 0
    # No cambia nada más.
    assert corregida.estado == "confirmada"
    assert corregida.caja_id == escenario["caja_id"]
    assert corregida.usuario_id == escenario["cajero"].id
    assert DetalleCuenta.query.filter_by(cuenta_id=corregida.id).one().cantidad == 2
    assert Venta.query.filter_by(cuenta_id=corregida.id).count() == 2


@pytest.mark.parametrize("rol", ["Cajero", "Consulta"])
def test_cajero_y_consulta_reciben_403(escenario, rol):
    respuesta = corregir(
        cliente_de(crear_usuario(rol)),
        escenario["cuenta_efectivo_id"],
        transferencia=8000,
    )
    assert respuesta.status_code == 403
    assert_sin_cambios(escenario["cuenta_efectivo_id"])


def test_el_cajero_duenio_tampoco_puede_corregir(escenario):
    respuesta = corregir(
        escenario["cliente_cajero"],
        escenario["cuenta_efectivo_id"],
        transferencia=8000,
    )
    assert respuesta.status_code == 403
    assert_sin_cambios(escenario["cuenta_efectivo_id"])


def test_la_pantalla_del_cajero_no_muestra_la_correccion(escenario):
    html = escenario["cliente_cajero"].get("/dashboard").get_data(as_text=True)
    assert "Corregir medios de pago" not in html
    assert "medios-pago" not in html


# ---------- Validaciones ----------

@pytest.mark.parametrize(
    "importes",
    [
        {"efectivo": 7000},
        {"transferencia": 9000},
        {"efectivo": 4000, "tarjeta": 4000.5},
        {},
    ],
)
def test_suma_que_no_cuadra_con_el_total_da_error(escenario, importes):
    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
        **importes,
    )
    assert respuesta.status_code == 400
    assert "total de la cuenta" in respuesta.get_json()["mensaje"]
    assert_sin_cambios(escenario["cuenta_efectivo_id"])


@pytest.mark.parametrize(
    "importes",
    [
        {"efectivo": -1000, "transferencia": 9000},
        {"transferencia": 10000, "tarjeta": -2000},
    ],
)
def test_importes_negativos_dan_error(escenario, importes):
    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
        **importes,
    )
    assert respuesta.status_code == 400
    assert_sin_cambios(escenario["cuenta_efectivo_id"])


@pytest.mark.parametrize("valor", ["abc", True, None, [8000]])
def test_importes_no_numericos_dan_error(escenario, valor):
    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
        transferencia=valor,
    )
    assert respuesta.status_code == 400
    assert_sin_cambios(escenario["cuenta_efectivo_id"])


def test_desglose_igual_al_actual_da_error(escenario):
    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_mixta_id"],
        efectivo=1000,
        tarjeta=3000,
    )
    assert respuesta.status_code == 400
    assert "igual al actual" in respuesta.get_json()["mensaje"]
    assert Auditoria.query.filter_by(accion="corregir_medios_pago").count() == 0


@pytest.mark.parametrize("motivo", [None, "", "   ", "corto", 12345678901])
def test_motivo_vacio_o_corto_se_rechaza(escenario, motivo):
    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
        transferencia=8000,
        motivo=motivo,
    )
    assert respuesta.status_code == 400
    assert "motivo" in respuesta.get_json()["mensaje"]
    assert_sin_cambios(escenario["cuenta_efectivo_id"])


def test_motivo_demasiado_largo_se_rechaza(escenario):
    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
        transferencia=8000,
        motivo="x" * 251,
    )
    assert respuesta.status_code == 400
    assert "250" in respuesta.get_json()["mensaje"]


@pytest.mark.parametrize("estado", ["abierta", "cancelada", "transferida"])
def test_solo_se_corrigen_cuentas_confirmadas(escenario, estado):
    nueva = crear_cuenta_abierta(escenario["cajero"], escenario["producto"])
    nueva.estado = estado
    db.session.commit()

    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        nueva.id,
        transferencia=8000,
    )
    assert respuesta.status_code == 409
    assert "Solo se pueden corregir cuentas cobradas" in respuesta.get_json()["mensaje"]


def test_no_se_puede_corregir_una_cuenta_anulada(escenario):
    cliente = cliente_de(crear_usuario("Administrador"))
    assert anular(cliente, escenario["cuenta_efectivo_id"]).status_code == 200

    respuesta = corregir(cliente, escenario["cuenta_efectivo_id"], transferencia=8000)
    assert respuesta.status_code == 409
    assert "anulada" in respuesta.get_json()["mensaje"]
    assert cuenta(escenario["cuenta_efectivo_id"]).pago_efectivo == 8000


def test_cuenta_inexistente_devuelve_404():
    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        9999,
        transferencia=8000,
    )
    assert respuesta.status_code == 404


# ---------- Periodo conciliado ----------

def registrar_conciliacion(usuario, fecha):
    db.session.add(ConciliacionFondo(
        fecha=fecha,
        efectivo_calculado=0,
        efectivo_real=0,
        diferencia_efectivo=0,
        banco_calculado=0,
        banco_real=0,
        diferencia_banco=0,
        motivo="Conciliación de prueba",
        usuario_id=usuario.id,
    ))
    db.session.commit()


def test_se_bloquea_si_el_periodo_esta_conciliado(escenario):
    admin = crear_usuario("Administrador")
    registrar_conciliacion(admin, ahora_negocio() + timedelta(seconds=1))

    respuesta = corregir(cliente_de(admin), escenario["cuenta_efectivo_id"], transferencia=8000)

    assert respuesta.status_code == 409
    assert "concilió" in respuesta.get_json()["mensaje"]
    assert_sin_cambios(escenario["cuenta_efectivo_id"])


def test_la_anulacion_tambien_se_bloquea_si_el_periodo_esta_conciliado(escenario):
    admin = crear_usuario("Administrador")
    registrar_conciliacion(admin, ahora_negocio() + timedelta(seconds=1))

    respuesta = anular(cliente_de(admin), escenario["cuenta_efectivo_id"])

    assert respuesta.status_code == 409
    assert "concilió" in respuesta.get_json()["mensaje"]
    assert cuenta(escenario["cuenta_efectivo_id"]).estado == "confirmada"


def test_una_conciliacion_anterior_al_cobro_no_bloquea(escenario):
    admin = crear_usuario("Administrador")
    cobrada = cuenta(escenario["cuenta_efectivo_id"]).fecha_cierre
    registrar_conciliacion(admin, cobrada - timedelta(hours=1))

    cliente = cliente_de(admin)
    assert corregir(cliente, escenario["cuenta_efectivo_id"], transferencia=8000).status_code == 200
    assert anular(cliente, escenario["cuenta_mixta_id"]).status_code == 200


# ---------- Totales ----------

def test_tras_corregir_cambian_los_totales_por_metodo(escenario):
    admin = crear_usuario("Administrador")
    cliente = cliente_de(admin)
    caja_id = escenario["caja_id"]
    hoy = hoy_negocio().isoformat()

    def detalle():
        return cliente.get(f"/api/supervision/cajas/{caja_id}/detalle").get_json()

    def arqueo():
        return cliente.get(
            f"/api/supervision/arqueo-diario?tipo_periodo=dia&fecha={hoy}"
        ).get_json()["totales"]

    def fondo():
        return cliente.get("/api/fondo/resumen").get_json()

    antes = detalle()["caja"]
    assert antes["ventas_efectivo"] == 9000
    assert antes["ventas_transferencia"] == 0
    assert antes["ventas_tarjeta"] == 3000
    assert antes["ventas"] == 12000
    assert arqueo()["ventas_efectivo"] == 9000
    assert fondo()["ventas_efectivo_historicas"] == 9000
    assert fondo()["ventas_banco_historicas"] == 3000

    # Mesa 1: 8.000 efectivo → 5.000 transferencia + 3.000 tarjeta.
    respuesta = corregir(
        cliente,
        escenario["cuenta_efectivo_id"],
        transferencia=5000,
        tarjeta=3000,
    )
    assert respuesta.status_code == 200, respuesta.get_json()
    assert respuesta.get_json()["metodo_pago"] == "Mixto"

    despues = detalle()
    caja = despues["caja"]
    assert caja["ventas_efectivo"] == 1000
    assert caja["ventas_transferencia"] == 5000
    assert caja["ventas_tarjeta"] == 6000
    assert caja["ventas"] == 12000  # El total no cambia.
    assert caja["esperada"] == 10000 + 1000
    assert caja["numero_cuentas"] == 2

    corregida = next(
        item for item in despues["cuentas"]
        if item["id"] == escenario["cuenta_efectivo_id"]
    )
    assert corregida["total"] == 8000
    assert corregida["metodo_pago"] == "Mixto"
    assert corregida["correccion_pago"]["usuario"] == admin.usuario
    assert corregida["correccion_pago"]["motivo"] == MOTIVO
    sin_corregir = next(
        item for item in despues["cuentas"]
        if item["id"] == escenario["cuenta_mixta_id"]
    )
    assert sin_corregir["correccion_pago"] is None

    totales_arqueo = arqueo()
    assert totales_arqueo["ventas_efectivo"] == 1000
    assert totales_arqueo["ventas_total"] == 12000

    resumen_fondo = fondo()
    assert resumen_fondo["ventas_historicas"] == 12000
    assert resumen_fondo["ventas_efectivo_historicas"] == 1000
    assert resumen_fondo["ventas_banco_historicas"] == 11000

    caja_cajero = escenario["cliente_cajero"].get("/api/caja").get_json()
    assert caja_cajero["esperada"] == 11000


def test_con_efectivo_registra_recibido_exacto_y_cambio_cero(escenario):
    # Mesa 2: 1.000 efectivo + 3.000 tarjeta → todo efectivo.
    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_mixta_id"],
        efectivo=4000,
    )
    assert respuesta.status_code == 200, respuesta.get_json()

    corregida = cuenta(escenario["cuenta_mixta_id"])
    assert corregida.metodo_pago == "Efectivo"
    assert corregida.pago_efectivo == 4000
    assert corregida.efectivo_recibido == 4000
    assert corregida.cambio_devuelto == 0


def test_en_caja_cerrada_se_recalcula_la_diferencia(escenario):
    respuesta = escenario["cliente_cajero"].post("/api/caja/cierre", json={
        "desglose_efectivo": {"10000": 1, "5000": 2},  # 20.000 contados
        "desactivar_electronicos": True,
    })
    assert respuesta.status_code == 200
    # Esperado: 10.000 apertura + 9.000 efectivo = 19.000.
    assert db.session.get(Caja, escenario["caja_id"]).diferencia == 1000

    respuesta = corregir(
        cliente_de(crear_usuario("SuperAdmin")),
        escenario["cuenta_efectivo_id"],
        transferencia=8000,
    )
    assert respuesta.status_code == 200
    assert respuesta.get_json()["caja_diferencia"] == 9000

    db.session.expire_all()
    caja = db.session.get(Caja, escenario["caja_id"])
    # Esperado tras corregir: 10.000 + 1.000 = 11.000; contado sigue en 20.000.
    assert caja.diferencia == 9000
    assert caja.cierre_efectivo == 20000

    registro = Auditoria.query.filter_by(accion="corregir_medios_pago").one()
    assert registro.valores_anteriores["caja_diferencia"] == 1000
    assert registro.valores_nuevos["caja_diferencia"] == 9000


# ---------- Auditoría y transacción ----------

def test_se_crea_el_registro_de_auditoria(escenario):
    admin = crear_usuario("Administrador")
    respuesta = corregir(
        cliente_de(admin),
        escenario["cuenta_efectivo_id"],
        transferencia=8000,
    )
    assert respuesta.status_code == 200

    registro = Auditoria.query.filter_by(
        entidad="cuenta",
        entidad_id=str(escenario["cuenta_efectivo_id"]),
    ).one()
    assert registro.accion == "corregir_medios_pago"
    assert registro.usuario_id == admin.id
    assert registro.motivo == MOTIVO
    assert registro.valores_anteriores == {
        "pago_efectivo": 8000,
        "pago_transferencia": 0,
        "pago_tarjeta": 0,
        "metodo_pago": "Efectivo",
        "efectivo_recibido": 10000,
        "cambio_devuelto": 2000,
    }
    assert registro.valores_nuevos == {
        "pago_efectivo": 0,
        "pago_transferencia": 8000,
        "pago_tarjeta": 0,
        "metodo_pago": "Transferencia",
        "efectivo_recibido": 0,
        "cambio_devuelto": 0,
    }


def test_si_falla_la_auditoria_no_se_corrige_nada(escenario, monkeypatch):
    import app as modulo_app
    from sqlalchemy.exc import SQLAlchemyError

    def fallar(*args, **kwargs):
        raise SQLAlchemyError("fallo simulado")

    monkeypatch.setattr(modulo_app, "registrar_auditoria", fallar)

    respuesta = corregir(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
        transferencia=8000,
    )

    assert respuesta.status_code == 500
    assert_sin_cambios(escenario["cuenta_efectivo_id"])

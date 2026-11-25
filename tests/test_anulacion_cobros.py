from datetime import date, datetime, timedelta

import pytest

from app import app, db, rellenar_cuenta_id_ventas
from hora_negocio import hoy_negocio
from models import Auditoria, Caja, Cuenta, DetalleCuenta, Producto, Venta

from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


def cliente_de(usuario):
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)
    return cliente


def preparar_caja(apertura=10000):
    cajero = crear_usuario("Cajero", nombre="Cajera")
    caja = Caja(apertura=apertura, usuario_id=cajero.id)
    producto = Producto(nombre="Croissant", precio=4000, categoria="Panes")
    db.session.add_all([caja, producto])
    db.session.commit()
    return cajero, caja, producto


def crear_cuenta_abierta(cajero, producto, cantidad=2, nombre="Mesa 1"):
    cuenta = Cuenta(nombre=nombre, usuario_id=cajero.id, estado="abierta")
    db.session.add(cuenta)
    db.session.flush()
    db.session.add(DetalleCuenta(
        cuenta_id=cuenta.id,
        producto_id=producto.id,
        producto_nombre=producto.nombre,
        precio_unitario=producto.precio,
        cantidad=cantidad,
    ))
    db.session.commit()
    return cuenta


def cobrar(cliente_cajero, cuenta, efectivo=0, transferencia=0, tarjeta=0):
    respuesta = cliente_cajero.post(
        f"/api/cuentas/{cuenta.id}/confirmar",
        json={
            "pagos": {
                "Efectivo": efectivo,
                "Transferencia": transferencia,
                "Tarjeta": tarjeta,
            },
            "efectivo_recibido": efectivo,
        },
    )
    assert respuesta.status_code == 200, respuesta.get_json()


def anular(cliente, cuenta_id, motivo="El cliente devolvió el pedido completo"):
    return cliente.post(
        f"/api/supervision/cuentas/{cuenta_id}/anular",
        json={"motivo": motivo},
    )


@pytest.fixture
def escenario():
    """Caja con dos cuentas cobradas: 8.000 en efectivo y 4.000 mixto."""
    cajero, caja, producto = preparar_caja(apertura=10000)
    cliente_cajero = cliente_de(cajero)

    cuenta_efectivo = crear_cuenta_abierta(cajero, producto, 2, "Mesa 1")
    cobrar(cliente_cajero, cuenta_efectivo, efectivo=8000)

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


def test_las_ventas_nuevas_guardan_cuenta_id(escenario):
    ventas = Venta.query.order_by(Venta.id).all()
    assert len(ventas) == 3
    assert [venta.cuenta_id for venta in ventas] == [
        escenario["cuenta_efectivo_id"],
        escenario["cuenta_efectivo_id"],
        escenario["cuenta_mixta_id"],
    ]


@pytest.mark.parametrize("rol", ["Administrador", "SuperAdmin"])
def test_admin_y_superadmin_pueden_anular(escenario, rol):
    usuario = crear_usuario(rol)
    respuesta = anular(cliente_de(usuario), escenario["cuenta_efectivo_id"])

    assert respuesta.status_code == 200, respuesta.get_json()
    cuenta = db.session.get(Cuenta, escenario["cuenta_efectivo_id"])
    assert cuenta.estado == "anulada"
    assert cuenta.anulada_por_id == usuario.id
    assert cuenta.fecha_anulacion is not None
    assert cuenta.motivo_anulacion == "El cliente devolvió el pedido completo"
    # No se borra nada.
    assert DetalleCuenta.query.filter_by(cuenta_id=cuenta.id).count() == 1
    assert Venta.query.filter_by(cuenta_id=cuenta.id).count() == 2


@pytest.mark.parametrize("rol", ["Cajero", "Consulta"])
def test_cajero_y_consulta_reciben_403(escenario, rol):
    usuario = crear_usuario(rol)
    respuesta = anular(cliente_de(usuario), escenario["cuenta_efectivo_id"])

    assert respuesta.status_code == 403
    assert db.session.get(Cuenta, escenario["cuenta_efectivo_id"]).estado == "confirmada"


def test_el_cajero_duenio_de_la_cuenta_tampoco_puede_anular(escenario):
    respuesta = anular(escenario["cliente_cajero"], escenario["cuenta_efectivo_id"])
    assert respuesta.status_code == 403


def test_la_pantalla_del_cajero_no_muestra_la_anulacion(escenario):
    html = escenario["cliente_cajero"].get("/dashboard").get_data(as_text=True)
    assert "Anular cobro" not in html
    assert "/anular" not in html


def test_no_se_puede_anular_dos_veces(escenario):
    cliente = cliente_de(crear_usuario("Administrador"))
    assert anular(cliente, escenario["cuenta_efectivo_id"]).status_code == 200

    respuesta = anular(cliente, escenario["cuenta_efectivo_id"])
    assert respuesta.status_code == 409
    assert "ya fue anulado" in respuesta.get_json()["mensaje"]
    assert Auditoria.query.filter_by(accion="anular_cobro").count() == 1


@pytest.mark.parametrize("estado", ["abierta", "cancelada", "transferida"])
def test_solo_se_anulan_cuentas_confirmadas(escenario, estado):
    cuenta = crear_cuenta_abierta(escenario["cajero"], escenario["producto"])
    cuenta.estado = estado
    db.session.commit()

    respuesta = anular(cliente_de(crear_usuario("Administrador")), cuenta.id)

    assert respuesta.status_code == 409
    assert "Solo se pueden anular cuentas cobradas" in respuesta.get_json()["mensaje"]
    assert db.session.get(Cuenta, cuenta.id).estado == estado


def test_cuenta_inexistente_devuelve_404():
    respuesta = anular(cliente_de(crear_usuario("Administrador")), 9999)
    assert respuesta.status_code == 404


@pytest.mark.parametrize("motivo", [None, "", "   ", "corto", "123456789", "  a    b  ", 12345678901])
def test_motivo_vacio_o_corto_se_rechaza(escenario, motivo):
    cliente = cliente_de(crear_usuario("Administrador"))
    respuesta = cliente.post(
        f"/api/supervision/cuentas/{escenario['cuenta_efectivo_id']}/anular",
        json={"motivo": motivo},
    )

    assert respuesta.status_code == 400
    assert "motivo" in respuesta.get_json()["mensaje"]
    assert db.session.get(Cuenta, escenario["cuenta_efectivo_id"]).estado == "confirmada"


def test_motivo_demasiado_largo_se_rechaza(escenario):
    respuesta = anular(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
        motivo="x" * 251,
    )
    assert respuesta.status_code == 400
    assert "250" in respuesta.get_json()["mensaje"]


def test_tras_anular_los_totales_de_caja_arqueo_y_fondo_la_excluyen(escenario):
    admin = crear_usuario("Administrador")
    cliente = cliente_de(admin)
    caja_id = escenario["caja_id"]
    hoy = hoy_negocio().isoformat()

    def detalle():
        return cliente.get(
            f"/api/supervision/cajas/{caja_id}/detalle"
        ).get_json()

    def arqueo():
        return cliente.get(
            f"/api/supervision/arqueo-diario?tipo_periodo=dia&fecha={hoy}"
        ).get_json()["totales"]

    def fondo():
        return cliente.get("/api/fondo/resumen").get_json()

    antes_detalle = detalle()
    assert antes_detalle["caja"]["ventas_efectivo"] == 9000
    assert antes_detalle["caja"]["ventas"] == 12000
    assert antes_detalle["caja"]["numero_cuentas"] == 2
    assert arqueo()["ventas_total"] == 12000
    assert fondo()["ventas_historicas"] == 12000

    assert anular(cliente, escenario["cuenta_efectivo_id"]).status_code == 200

    despues = detalle()
    assert despues["caja"]["ventas_efectivo"] == 1000
    assert despues["caja"]["ventas_tarjeta"] == 3000
    assert despues["caja"]["ventas"] == 4000
    assert despues["caja"]["esperada"] == 10000 + 1000
    assert despues["caja"]["numero_cuentas"] == 1
    # La anulada sigue en el listado, marcada y con los datos de anulación.
    anulada = next(
        cuenta for cuenta in despues["cuentas"]
        if cuenta["id"] == escenario["cuenta_efectivo_id"]
    )
    assert anulada["estado"] == "anulada"
    assert anulada["anulacion"]["usuario"] == admin.usuario
    assert anulada["anulacion"]["motivo"] == "El cliente devolvió el pedido completo"
    assert despues["paginacion_cuentas"]["total_registros"] == 2

    totales_arqueo = arqueo()
    assert totales_arqueo["ventas_efectivo"] == 1000
    assert totales_arqueo["ventas_total"] == 4000

    resumen_fondo = fondo()
    assert resumen_fondo["ventas_historicas"] == 4000
    assert resumen_fondo["ventas_efectivo_historicas"] == 1000

    movimientos = cliente.get("/api/fondo/movimientos?tipo=Venta").get_json()
    nombres = {mov["concepto"] for mov in movimientos["movimientos"]}
    assert "Mesa 1" not in nombres

    # El cajero tampoco la ve en su caja ni en el efectivo esperado.
    caja_cajero = escenario["cliente_cajero"].get("/api/caja").get_json()
    assert caja_cajero["esperada"] == 11000


def test_el_cierre_posterior_no_incluye_la_cuenta_anulada(escenario):
    assert anular(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
    ).status_code == 200

    respuesta = escenario["cliente_cajero"].post("/api/caja/cierre", json={
        "desglose_efectivo": {"10000": 1, "1000": 1},
        "desactivar_electronicos": True,
    })

    assert respuesta.status_code == 200
    assert respuesta.get_json()["cantidad_cuentas_cobradas"] == 1
    assert db.session.get(Caja, escenario["caja_id"]).diferencia == 0


def test_anular_en_caja_cerrada_recalcula_la_diferencia(escenario):
    respuesta = escenario["cliente_cajero"].post("/api/caja/cierre", json={
        "desglose_efectivo": {"10000": 1, "5000": 2},  # 20.000 contados
        "desactivar_electronicos": True,
    })
    assert respuesta.status_code == 200
    caja = db.session.get(Caja, escenario["caja_id"])
    # Esperado: 10.000 apertura + 9.000 efectivo = 19.000.
    assert caja.diferencia == 1000

    admin = crear_usuario("SuperAdmin")
    respuesta = anular(cliente_de(admin), escenario["cuenta_efectivo_id"])
    assert respuesta.status_code == 200
    assert respuesta.get_json()["caja_diferencia"] == 9000

    db.session.expire_all()
    caja = db.session.get(Caja, escenario["caja_id"])
    # Esperado tras anular: 10.000 + 1.000 = 11.000; contado sigue en 20.000.
    assert caja.diferencia == 9000
    assert caja.cierre_efectivo == 20000

    registro = Auditoria.query.filter_by(accion="anular_cobro").one()
    assert registro.valores_anteriores["caja_diferencia"] == 1000
    assert registro.valores_nuevos["caja_diferencia"] == 9000


def test_se_crea_el_registro_de_auditoria(escenario):
    admin = crear_usuario("Administrador")
    assert anular(cliente_de(admin), escenario["cuenta_mixta_id"]).status_code == 200

    registro = Auditoria.query.filter_by(
        entidad="cuenta",
        entidad_id=str(escenario["cuenta_mixta_id"]),
    ).one()
    assert registro.accion == "anular_cobro"
    assert registro.usuario_id == admin.id
    assert registro.motivo == "El cliente devolvió el pedido completo"
    assert registro.valores_anteriores["estado"] == "confirmada"
    assert registro.valores_anteriores["total"] == 4000
    assert registro.valores_anteriores["pago_efectivo"] == 1000
    assert registro.valores_anteriores["pago_tarjeta"] == 3000
    assert registro.valores_nuevos["estado"] == "anulada"
    assert registro.valores_nuevos["anulada_por_id"] == admin.id
    # Caja abierta: no hay diferencia que recalcular.
    assert "caja_diferencia" not in registro.valores_anteriores


def test_si_falla_la_auditoria_no_se_anula_nada(escenario, monkeypatch):
    import app as modulo_app
    from sqlalchemy.exc import SQLAlchemyError

    def fallar(*args, **kwargs):
        raise SQLAlchemyError("fallo simulado")

    monkeypatch.setattr(modulo_app, "registrar_auditoria", fallar)

    respuesta = anular(
        cliente_de(crear_usuario("Administrador")),
        escenario["cuenta_efectivo_id"],
    )

    assert respuesta.status_code == 500
    db.session.expire_all()
    cuenta = db.session.get(Cuenta, escenario["cuenta_efectivo_id"])
    assert cuenta.estado == "confirmada"
    assert cuenta.fecha_anulacion is None
    assert Auditoria.query.filter_by(accion="anular_cobro").count() == 0


def test_relleno_de_cuenta_id_solo_asocia_coincidencias_inequivocas():
    cajero, caja, producto = preparar_caja()
    otro = Producto(nombre="Pan", precio=1500, categoria="Panes")
    db.session.add(otro)
    db.session.flush()
    base = datetime(2026, 1, 10, 9, 0, 0)

    def cuenta_antigua(nombre, cierre, productos):
        cuenta = Cuenta(
            nombre=nombre,
            usuario_id=cajero.id,
            estado="confirmada",
            caja_id=caja.id,
            fecha_cierre=cierre,
        )
        db.session.add(cuenta)
        db.session.flush()
        for prod, cantidad in productos:
            db.session.add(DetalleCuenta(
                cuenta_id=cuenta.id,
                producto_id=prod.id,
                producto_nombre=prod.nombre,
                precio_unitario=prod.precio,
                cantidad=cantidad,
            ))
        return cuenta

    def venta(prod, fecha):
        registro = Venta(
            producto=prod.nombre,
            precio=prod.precio,
            metodo_pago="Cuenta",
            usuario_id=cajero.id,
            caja_id=caja.id,
            fecha=fecha,
        )
        db.session.add(registro)
        return registro

    # A: coincide exactamente (2 croissants + 1 pan, 1 s después).
    cuenta_a = cuenta_antigua("A", base, [(producto, 2), (otro, 1)])
    ventas_a = [
        venta(producto, base + timedelta(seconds=1)),
        venta(producto, base + timedelta(seconds=1)),
        venta(otro, base + timedelta(seconds=1)),
    ]
    # B y C: cerradas con 3 s de diferencia -> ventanas solapadas (ambiguo).
    cierre_b = base + timedelta(hours=1)
    cuenta_b = cuenta_antigua("B", cierre_b, [(producto, 1)])
    cuenta_c = cuenta_antigua("C", cierre_b + timedelta(seconds=3), [(producto, 1)])
    ventas_bc = [
        venta(producto, cierre_b),
        venta(producto, cierre_b + timedelta(seconds=3)),
    ]
    # D: falta una unidad -> los productos no cuadran.
    cierre_d = base + timedelta(hours=2)
    cuenta_antigua("D", cierre_d, [(producto, 2)])
    venta_d = venta(producto, cierre_d)
    # Venta directa antigua: nunca se toca.
    directa = Venta(
        producto="Pan", precio=1500, metodo_pago="Efectivo",
        usuario_id=cajero.id, caja_id=caja.id, fecha=base,
    )
    db.session.add(directa)
    db.session.commit()

    assert rellenar_cuenta_id_ventas() == 3

    db.session.expire_all()
    assert {db.session.get(Venta, v.id).cuenta_id for v in ventas_a} == {cuenta_a.id}
    assert all(db.session.get(Venta, v.id).cuenta_id is None for v in ventas_bc)
    assert db.session.get(Venta, venta_d.id).cuenta_id is None
    assert db.session.get(Venta, directa.id).cuenta_id is None
    assert cuenta_b.id and cuenta_c.id

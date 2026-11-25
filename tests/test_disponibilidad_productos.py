"""Disponibilidad de productos de la carta (parte 1): modelo, reglas,
configuración y datos para el cajero."""

from datetime import date, timedelta

import pytest
from sqlalchemy import update

import app as modulo_app
from app import (
    UMBRAL_POCAS_UNIDADES,
    app,
    asegurar_disponibilidad_del_dia,
    db,
    hoy_negocio,
    reservar_unidades,
)
from models import Auditoria, Caja, Cuenta, DetalleCuenta, MovimientoDisponibilidad, Producto

from tests.test_anulacion_cobros import anular, cliente_de, cobrar
from tests.test_superadmin_crud import crear_usuario, imagen_png


# ---------- Utilidades ----------

def nuevo_cajero(nombre="Cajera"):
    cajero = crear_usuario("Cajero", nombre=nombre)
    db.session.add(Caja(apertura=10000, usuario_id=cajero.id))
    db.session.commit()
    return cajero, cliente_de(cajero)


def nuevo_producto(nombre="Croissant", precio=4000, **disponibilidad):
    producto = Producto(nombre=nombre, precio=precio, categoria="Panes", **disponibilidad)
    db.session.add(producto)
    db.session.commit()
    return producto


def con_cantidad(cantidad, **extra):
    return nuevo_producto(ilimitado=False, cantidad_disponible=cantidad,
                          fecha_disponibilidad=hoy_negocio(), **extra)


def abrir_cuenta(cliente, nombre="Mesa 1"):
    respuesta = cliente.post("/api/cuentas", json={"nombre": nombre})
    assert respuesta.status_code == 200, respuesta.get_json()
    return respuesta.get_json()["cuenta"]["id"]


def anadir(cliente, cuenta_id, producto):
    return cliente.post(f"/api/cuentas/{cuenta_id}/productos", json={"producto_id": producto.id})


def cantidad_de(producto):
    db.session.expire_all()
    return db.session.get(Producto, producto.id).cantidad_disponible


def lineas(cuenta_id):
    db.session.expire_all()
    return {d.producto_id: d.cantidad for d in DetalleCuenta.query.filter_by(cuenta_id=cuenta_id)}


# ---------- Modelo ----------

def test_por_defecto_es_ilimitado():
    producto = nuevo_producto()
    assert producto.ilimitado is True
    assert producto.cantidad_disponible == 0
    assert producto.reinicio_diario is False
    assert producto.fecha_disponibilidad is None


def test_la_cantidad_no_puede_ser_negativa():
    producto = con_cantidad(1)
    with pytest.raises(Exception):
        db.session.execute(
            update(Producto).where(Producto.id == producto.id).values(cantidad_disponible=-1)
        )
        db.session.commit()
    db.session.rollback()


def test_hoy_usa_la_zona_horaria_del_negocio():
    assert modulo_app.ZONA_HORARIA_NEGOCIO.key == "America/Bogota"
    assert isinstance(hoy_negocio(), date)


# ---------- Ilimitado ----------

def test_producto_ilimitado_se_anade_sin_limite_y_no_cambia_nada():
    _, cliente = nuevo_cajero()
    producto = nuevo_producto()
    cuenta_id = abrir_cuenta(cliente)

    for _ in range(5):
        assert anadir(cliente, cuenta_id, producto).status_code == 200
    assert lineas(cuenta_id) == {producto.id: 5}
    db.session.expire_all()
    producto = db.session.get(Producto, producto.id)
    assert producto.ilimitado is True and producto.cantidad_disponible == 0
    assert MovimientoDisponibilidad.query.count() == 0


# ---------- Con cantidad ----------

def test_anadir_descuenta_y_al_llegar_a_cero_queda_agotado():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(2)
    cuenta_id = abrir_cuenta(cliente)

    assert anadir(cliente, cuenta_id, producto).status_code == 200
    assert cantidad_de(producto) == 1
    assert anadir(cliente, cuenta_id, producto).status_code == 200
    assert cantidad_de(producto) == 0

    datos = {p["id"]: p for p in cliente.get("/api/productos").get_json()}
    assert datos[producto.id]["agotado"] is True
    assert datos[producto.id]["cantidad_disponible"] == 0
    assert datos[producto.id]["ilimitado"] is False


def test_anadir_sin_unidades_da_409_sin_tocar_la_cuenta():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(1)
    cuenta_id = abrir_cuenta(cliente)
    assert anadir(cliente, cuenta_id, producto).status_code == 200

    respuesta = anadir(cliente, cuenta_id, producto)
    assert respuesta.status_code == 409
    datos = respuesta.get_json()
    assert datos["mensaje"] == "Croissant está agotado"
    assert datos["cantidad_disponible"] == 0
    assert datos["agotado"] is True
    assert lineas(cuenta_id) == {producto.id: 1}
    assert cantidad_de(producto) == 0


def test_aumentar_mas_de_lo_que_queda_da_409_con_las_que_quedan():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(3)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    detalle = DetalleCuenta.query.filter_by(cuenta_id=cuenta_id).one()

    respuesta = cliente.patch(f"/api/cuentas/{cuenta_id}/productos/{detalle.id}", json={"cantidad": 5})
    assert respuesta.status_code == 409
    assert respuesta.get_json()["mensaje"] == "Solo quedan 2 de Croissant"
    assert respuesta.get_json()["cantidad_disponible"] == 2
    assert lineas(cuenta_id) == {producto.id: 1}
    assert cantidad_de(producto) == 2

    # Aumentar dentro de lo disponible sí descuenta.
    assert cliente.patch(f"/api/cuentas/{cuenta_id}/productos/{detalle.id}", json={"cantidad": 3}).status_code == 200
    assert lineas(cuenta_id) == {producto.id: 3}
    assert cantidad_de(producto) == 0


def test_reducir_eliminar_y_cancelar_devuelven_unidades():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(10)
    cuenta_id = abrir_cuenta(cliente)
    for _ in range(4):
        anadir(cliente, cuenta_id, producto)
    assert cantidad_de(producto) == 6
    detalle_id = DetalleCuenta.query.filter_by(cuenta_id=cuenta_id).one().id

    # Reducir.
    assert cliente.patch(f"/api/cuentas/{cuenta_id}/productos/{detalle_id}", json={"cantidad": 1}).status_code == 200
    assert cantidad_de(producto) == 9
    # Reducir a 0 (elimina la línea).
    assert cliente.patch(f"/api/cuentas/{cuenta_id}/productos/{detalle_id}", json={"cantidad": 0}).status_code == 200
    assert cantidad_de(producto) == 10
    assert lineas(cuenta_id) == {}

    # Eliminar la línea.
    anadir(cliente, cuenta_id, producto)
    anadir(cliente, cuenta_id, producto)
    detalle_id = DetalleCuenta.query.filter_by(cuenta_id=cuenta_id).one().id
    assert cantidad_de(producto) == 8
    assert cliente.delete(f"/api/cuentas/{cuenta_id}/productos/{detalle_id}").status_code == 200
    assert cantidad_de(producto) == 10

    # Cancelar la cuenta.
    otro = con_cantidad(5, nombre="Torta")
    anadir(cliente, cuenta_id, producto)
    anadir(cliente, cuenta_id, otro)
    anadir(cliente, cuenta_id, otro)
    assert (cantidad_de(producto), cantidad_de(otro)) == (9, 3)
    assert cliente.post(f"/api/cuentas/{cuenta_id}/cancelar").status_code == 200
    assert (cantidad_de(producto), cantidad_de(otro)) == (10, 5)


def test_devolver_no_toca_productos_ilimitados():
    _, cliente = nuevo_cajero()
    producto = nuevo_producto()
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    assert cliente.post(f"/api/cuentas/{cuenta_id}/cancelar").status_code == 200
    assert cantidad_de(producto) == 0


def test_cobrar_no_cambia_y_anular_no_devuelve():
    cajero, cliente = nuevo_cajero()
    producto = con_cantidad(5)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    anadir(cliente, cuenta_id, producto)
    assert cantidad_de(producto) == 3

    cobrar(cliente, db.session.get(Cuenta, cuenta_id), efectivo=8000)
    assert cantidad_de(producto) == 3

    respuesta = anular(cliente_de(crear_usuario("Administrador")), cuenta_id)
    assert respuesta.status_code == 200, respuesta.get_json()
    assert cantidad_de(producto) == 3


def test_transferir_la_cuenta_no_cambia_la_disponibilidad():
    _, cliente = nuevo_cajero()
    destino, _ = nuevo_cajero("Destino")
    producto = con_cantidad(5)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)

    respuesta = cliente.post(f"/api/cuentas/{cuenta_id}/transferir", json={"destinatario_id": destino.id})
    assert respuesta.status_code == 200, respuesta.get_json()
    assert cantidad_de(producto) == 4


def test_cambiar_de_modo_no_toca_las_cuentas_abiertas():
    _, cliente = nuevo_cajero()
    admin = cliente_de(crear_usuario("Administrador"))
    producto = con_cantidad(5)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    anadir(cliente, cuenta_id, producto)

    # Con cantidad → ilimitado: las unidades de la cuenta siguen igual.
    assert admin.patch(f"/api/productos/{producto.id}/disponibilidad", json={"ilimitado": True}).status_code == 200
    assert lineas(cuenta_id) == {producto.id: 2}
    # Quitar una línea con el producto ilimitado no devuelve nada.
    detalle_id = DetalleCuenta.query.filter_by(cuenta_id=cuenta_id).one().id
    cliente.patch(f"/api/cuentas/{cuenta_id}/productos/{detalle_id}", json={"cantidad": 1})
    assert cantidad_de(producto) == 0

    # Ilimitado → con cantidad: lo que fija el admin es lo disponible.
    respuesta = admin.patch(f"/api/productos/{producto.id}/disponibilidad",
                            json={"ilimitado": False, "cantidad_disponible": 7})
    assert respuesta.status_code == 200
    assert lineas(cuenta_id) == {producto.id: 1}
    assert cantidad_de(producto) == 7


# ---------- Dos cajas a la vez ----------

def test_dos_cajas_por_la_ultima_unidad_solo_una_la_consigue():
    _, cliente_a = nuevo_cajero("Ana")
    _, cliente_b = nuevo_cajero("Beto")
    producto = con_cantidad(1)
    cuenta_a = abrir_cuenta(cliente_a, "Mesa A")
    cuenta_b = abrir_cuenta(cliente_b, "Mesa B")

    estados = sorted([anadir(cliente_a, cuenta_a, producto).status_code,
                      anadir(cliente_b, cuenta_b, producto).status_code])
    assert estados == [200, 409]
    assert cantidad_de(producto) == 0
    assert DetalleCuenta.query.filter_by(producto_id=producto.id).count() == 1


def test_el_update_condicional_no_se_fia_de_lo_leido():
    """Una caja leyó "queda 1"; otra se la lleva antes de que reserve."""
    producto = con_cantidad(1)
    leido = db.session.get(Producto, producto.id)
    assert leido.cantidad_disponible == 1

    # La otra caja, en su propia conexión y transacción.
    with db.engine.begin() as otra_caja:
        resultado = otra_caja.execute(
            update(Producto.__table__)
            .where(Producto.__table__.c.id == producto.id,
                   Producto.__table__.c.ilimitado.is_(False),
                   Producto.__table__.c.cantidad_disponible >= 1)
            .values(cantidad_disponible=Producto.__table__.c.cantidad_disponible - 1)
        )
        assert resultado.rowcount == 1

    # Esta caja aún "ve" 1 en memoria, pero el UPDATE no afecta a ninguna fila.
    with app.test_request_context():
        assert reservar_unidades(leido, 1) == 0
    db.session.rollback()
    assert cantidad_de(producto) == 0


# ---------- Reinicio diario ----------

def test_reinicio_diario_con_fecha_de_ayer_queda_en_cero_y_se_registra():
    cajero, cliente = nuevo_cajero()
    ayer = hoy_negocio() - timedelta(days=1)
    producto = nuevo_producto(ilimitado=False, cantidad_disponible=6, reinicio_diario=True,
                              fecha_disponibilidad=ayer)
    sin_reinicio = nuevo_producto("Pan", ilimitado=False, cantidad_disponible=4,
                                  reinicio_diario=False, fecha_disponibilidad=ayer)

    datos = {p["id"]: p for p in cliente.get("/api/productos").get_json()}
    assert datos[producto.id]["cantidad_disponible"] == 0
    assert datos[producto.id]["agotado"] is True
    assert datos[sin_reinicio.id]["cantidad_disponible"] == 4

    db.session.expire_all()
    assert db.session.get(Producto, producto.id).fecha_disponibilidad == hoy_negocio()
    assert db.session.get(Producto, sin_reinicio.id).fecha_disponibilidad == ayer
    movimientos = MovimientoDisponibilidad.query.all()
    assert [(m.producto_id, m.tipo, m.cantidad_anterior, m.cantidad_nueva, m.usuario_id)
            for m in movimientos] == [(producto.id, "reinicio_diario", 6, 0, None)]

    # Una segunda consulta el mismo día no vuelve a reiniciar ni registrar.
    cliente.get("/api/productos")
    assert MovimientoDisponibilidad.query.count() == 1


def test_reinicio_diario_al_reservar_y_sin_tocar_cuentas_abiertas():
    cajero, cliente = nuevo_cajero()
    producto = con_cantidad(5, reinicio_diario=True)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    assert cantidad_de(producto) == 4

    # Pasa la noche.
    producto = db.session.get(Producto, producto.id)
    producto.fecha_disponibilidad = hoy_negocio() - timedelta(days=1)
    db.session.commit()

    respuesta = anadir(cliente, cuenta_id, producto)
    assert respuesta.status_code == 409
    assert respuesta.get_json()["mensaje"] == "Croissant está agotado"
    # La unidad de la cuenta abierta sigue ahí.
    assert lineas(cuenta_id) == {producto.id: 1}


def test_la_linea_guarda_la_fecha_de_la_ultima_reserva():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(5)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    detalle = DetalleCuenta.query.filter_by(cuenta_id=cuenta_id).one()
    assert detalle.fecha_reserva == hoy_negocio()

    detalle.fecha_reserva = hoy_negocio() - timedelta(days=1)
    db.session.commit()
    assert cliente.patch(f"/api/cuentas/{cuenta_id}/productos/{detalle.id}", json={"cantidad": 2}).status_code == 200
    db.session.expire_all()
    assert db.session.get(DetalleCuenta, detalle.id).fecha_reserva == hoy_negocio()


@pytest.mark.parametrize("accion", ["reducir", "eliminar", "cancelar"])
def test_con_reinicio_diario_lo_reservado_ayer_no_se_devuelve(accion):
    _, cliente = nuevo_cajero()
    producto = con_cantidad(5, reinicio_diario=True)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    anadir(cliente, cuenta_id, producto)
    detalle = DetalleCuenta.query.filter_by(cuenta_id=cuenta_id).one()

    # Pasa la noche: la línea es de ayer y hoy el admin fija 5 nuevas.
    ayer = hoy_negocio() - timedelta(days=1)
    detalle.fecha_reserva = ayer
    producto = db.session.get(Producto, producto.id)
    producto.fecha_disponibilidad = ayer
    db.session.commit()
    admin = cliente_de(crear_usuario("Administrador"))
    assert cliente.get("/api/productos").status_code == 200  # aplica el reinicio
    assert cantidad_de(producto) == 0
    assert admin.patch(f"/api/productos/{producto.id}/disponibilidad",
                       json={"cantidad_disponible": 5}).status_code == 200

    if accion == "reducir":
        respuesta = cliente.patch(f"/api/cuentas/{cuenta_id}/productos/{detalle.id}", json={"cantidad": 1})
    elif accion == "eliminar":
        respuesta = cliente.delete(f"/api/cuentas/{cuenta_id}/productos/{detalle.id}")
    else:
        respuesta = cliente.post(f"/api/cuentas/{cuenta_id}/cancelar")
    assert respuesta.status_code == 200
    # Lo de ayer ya no existe: la cantidad de hoy no sube.
    assert cantidad_de(producto) == 5


def test_sin_reinicio_diario_o_con_fecha_nula_si_se_devuelve():
    _, cliente = nuevo_cajero()
    sin_reinicio = con_cantidad(5)
    linea_antigua = con_cantidad(5, nombre="Torta", reinicio_diario=True)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, sin_reinicio)
    anadir(cliente, cuenta_id, linea_antigua)
    ayer = hoy_negocio() - timedelta(days=1)
    for detalle in DetalleCuenta.query.filter_by(cuenta_id=cuenta_id):
        # Sin reinicio: aunque sea de ayer, se devuelve. NULL cuenta como hoy.
        detalle.fecha_reserva = ayer if detalle.producto_id == sin_reinicio.id else None
    db.session.commit()

    assert cliente.post(f"/api/cuentas/{cuenta_id}/cancelar").status_code == 200
    assert (cantidad_de(sin_reinicio), cantidad_de(linea_antigua)) == (5, 5)


def test_asegurar_en_bloque_una_sola_actualizacion():
    ayer = hoy_negocio() - timedelta(days=1)
    for i in range(5):
        nuevo_producto(f"P{i}", ilimitado=False, cantidad_disponible=i + 1,
                       reinicio_diario=True, fecha_disponibilidad=ayer)
    sentencias = []

    from sqlalchemy import event

    def contar(_conn, _cursor, sentencia, *_):
        sentencias.append(sentencia.split()[0].upper())

    event.listen(db.engine, "before_cursor_execute", contar)
    try:
        asegurar_disponibilidad_del_dia()
        db.session.commit()
    finally:
        event.remove(db.engine, "before_cursor_execute", contar)

    assert sentencias.count("UPDATE") == 1
    assert sentencias.count("SELECT") == 1
    assert {p.cantidad_disponible for p in Producto.query} == {0}
    assert MovimientoDisponibilidad.query.count() == 5


# ---------- Configuración ----------

@pytest.mark.parametrize("rol", ["Administrador", "SuperAdmin"])
def test_admin_y_superadmin_configuran(rol):
    usuario = crear_usuario(rol)
    cliente = cliente_de(usuario)
    producto = nuevo_producto()

    respuesta = cliente.patch(f"/api/productos/{producto.id}/disponibilidad",
                              json={"ilimitado": False, "cantidad_disponible": 12, "reinicio_diario": True})
    assert respuesta.status_code == 200, respuesta.get_json()
    assert respuesta.get_json()["producto"] == {
        "id": producto.id, "ilimitado": False, "cantidad_disponible": 12,
        "reinicio_diario": True, "agotado": False,
    }
    db.session.expire_all()
    producto = db.session.get(Producto, producto.id)
    assert producto.fecha_disponibilidad == hoy_negocio()

    movimiento = MovimientoDisponibilidad.query.one()
    assert (movimiento.tipo, movimiento.cantidad_anterior, movimiento.cantidad_nueva, movimiento.usuario_id) == (
        "cambio_modo", 0, 12, usuario.id)
    auditoria = Auditoria.query.filter_by(entidad="producto").one()
    assert auditoria.accion == "editar"
    assert auditoria.valores_anteriores["ilimitado"] is True
    assert auditoria.valores_nuevos["cantidad_disponible"] == 12
    assert auditoria.valores_nuevos["reinicio_diario"] is True

    # Fijar otra cantidad.
    assert cliente.patch(f"/api/productos/{producto.id}/disponibilidad",
                         json={"cantidad_disponible": 20}).status_code == 200
    ultimo = MovimientoDisponibilidad.query.order_by(MovimientoDisponibilidad.id.desc()).first()
    assert (ultimo.tipo, ultimo.cantidad_anterior, ultimo.cantidad_nueva) == ("fijar", 12, 20)

    # Solo el reinicio: auditoría sí, movimiento no.
    assert cliente.patch(f"/api/productos/{producto.id}/disponibilidad",
                         json={"reinicio_diario": False}).status_code == 200
    assert MovimientoDisponibilidad.query.count() == 2
    assert Auditoria.query.filter_by(entidad="producto").count() == 3

    # Sin cambios.
    assert cliente.patch(f"/api/productos/{producto.id}/disponibilidad",
                         json={"cantidad_disponible": 20}).status_code == 400


@pytest.mark.parametrize("rol", ["Cajero", "Consulta"])
def test_cajero_y_consulta_no_pueden_configurar(rol):
    cliente = cliente_de(crear_usuario(rol))
    producto = nuevo_producto()

    respuestas = [
        cliente.patch(f"/api/productos/{producto.id}/disponibilidad",
                      json={"ilimitado": False, "cantidad_disponible": 5}),
        cliente.patch(f"/api/productos/{producto.id}",
                      json={"ilimitado": False, "cantidad_disponible": 5}),
        cliente.patch(f"/api/superadmin/productos/{producto.id}",
                      json={"ilimitado": False, "cantidad_disponible": 5}),
    ]
    assert [r.status_code for r in respuestas] == [403, 403, 403]
    db.session.expire_all()
    assert db.session.get(Producto, producto.id).ilimitado is True
    assert MovimientoDisponibilidad.query.count() == 0


def test_el_administrador_no_cambia_la_disponibilidad_por_la_edicion_completa():
    cliente = cliente_de(crear_usuario("Administrador"))
    producto = nuevo_producto()
    respuesta = cliente.patch(f"/api/productos/{producto.id}",
                              json={"ilimitado": False, "cantidad_disponible": 5})
    assert respuesta.status_code == 403


@pytest.mark.parametrize("cuerpo, mensaje", [
    ({"ilimitado": False}, "Indica la cantidad disponible ahora"),
    ({"ilimitado": False, "cantidad_disponible": -1}, "número entero"),
    ({"ilimitado": False, "cantidad_disponible": 2.5}, "número entero"),
    ({"ilimitado": False, "cantidad_disponible": "abc"}, "número entero"),
    ({"ilimitado": False, "cantidad_disponible": True}, "número entero"),
    ({"ilimitado": "quizá"}, "no es válida"),
    ({"precio": 10}, "no son válidos"),
])
def test_validacion_de_la_configuracion(cuerpo, mensaje):
    cliente = cliente_de(crear_usuario("Administrador"))
    producto = nuevo_producto()
    respuesta = cliente.patch(f"/api/productos/{producto.id}/disponibilidad", json=cuerpo)
    assert respuesta.status_code == 400
    assert mensaje in respuesta.get_json()["mensaje"]


def test_crear_producto_con_cantidad_registra_fijar():
    usuario = crear_usuario("SuperAdmin")
    cliente = cliente_de(usuario)
    import io
    respuesta = cliente.post("/api/superadmin/productos", data={
        "nombre": "Brownie", "categoria": "Postres", "precio": "8500",
        "ilimitado": "false", "cantidad_disponible": "9", "reinicio_diario": "true",
        "imagen": (io.BytesIO(imagen_png()), "brownie.png"),
    }, content_type="multipart/form-data")
    assert respuesta.status_code == 200, respuesta.get_json()
    producto = db.session.get(Producto, respuesta.get_json()["id"])
    assert (producto.ilimitado, producto.cantidad_disponible, producto.reinicio_diario) == (False, 9, True)
    assert producto.fecha_disponibilidad == hoy_negocio()
    movimiento = MovimientoDisponibilidad.query.one()
    assert (movimiento.tipo, movimiento.cantidad_anterior, movimiento.cantidad_nueva, movimiento.usuario_id) == (
        "fijar", 0, 9, usuario.id)
    auditoria = Auditoria.query.filter_by(entidad="producto", accion="crear").one()
    assert auditoria.valores_nuevos["cantidad_disponible"] == 9


def test_crear_producto_sin_disponibilidad_sigue_ilimitado():
    cliente = cliente_de(crear_usuario("SuperAdmin"))
    import io
    respuesta = cliente.post("/api/superadmin/productos", data={
        "nombre": "Pan", "categoria": "Panes", "precio": "800",
        "imagen": (io.BytesIO(imagen_png()), "pan.png"),
    }, content_type="multipart/form-data")
    assert respuesta.status_code == 200
    producto = db.session.get(Producto, respuesta.get_json()["id"])
    assert producto.ilimitado is True
    assert MovimientoDisponibilidad.query.count() == 0


def test_superadmin_edita_la_disponibilidad_en_el_formulario():
    usuario = crear_usuario("SuperAdmin")
    cliente = cliente_de(usuario)
    producto = con_cantidad(4)
    respuesta = cliente.patch(f"/api/superadmin/productos/{producto.id}", data={
        "nombre": "Croissant grande", "cantidad_disponible": "10",
    }, content_type="multipart/form-data")
    assert respuesta.status_code == 200, respuesta.get_json()
    db.session.expire_all()
    producto = db.session.get(Producto, producto.id)
    assert (producto.nombre, producto.cantidad_disponible) == ("Croissant grande", 10)
    assert MovimientoDisponibilidad.query.one().tipo == "fijar"

    # Editar solo el nombre no toca la cantidad (aunque se haya vendido).
    producto.cantidad_disponible = 7
    db.session.commit()
    assert cliente.patch(f"/api/superadmin/productos/{producto.id}",
                         json={"nombre": "Croissant"}).status_code == 200
    assert cantidad_de(producto) == 7


# ---------- Datos para el frontend ----------

def test_api_productos_lista_agotados_al_final_de_su_categoria():
    _, cliente = nuevo_cajero()
    agotado = nuevo_producto("Almojábana", ilimitado=False, cantidad_disponible=0)
    nuevo_producto("Pandebono")
    nuevo_producto("Croissant", ilimitado=False, cantidad_disponible=2)

    datos = cliente.get("/api/productos").get_json()
    assert [p["nombre"] for p in datos] == ["Croissant", "Pandebono", "Almojábana"]
    assert datos[-1]["id"] == agotado.id and datos[-1]["agotado"] is True
    assert {"ilimitado", "cantidad_disponible", "agotado"} <= set(datos[0])


def test_cuentas_marcan_las_lineas_sin_unidades():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(1)
    pan = nuevo_producto("Pan")
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    anadir(cliente, cuenta_id, pan)

    items = cliente.get("/api/cuentas").get_json()["cuentas"][0]["items"]
    marcas = {item["nombre"]: item["sin_unidades"] for item in items}
    assert marcas == {"Croissant": True, "Pan": False}


def test_umbral_expuesto_en_las_plantillas():
    assert UMBRAL_POCAS_UNIDADES == 3
    _, cliente = nuevo_cajero()
    html = cliente.get("/dashboard").get_data(as_text=True)
    assert "window.UMBRAL_POCAS_UNIDADES = 3;" in html
    admin = cliente_de(crear_usuario("Administrador"))
    html = admin.get("/productos").get_data(as_text=True)
    assert "window.UMBRAL_POCAS_UNIDADES = 3;" in html

from app import app, db
from models import (
    Caja,
    Compra,
    Cuenta,
    DetalleCuenta,
    EntradaFondo,
    Gasto,
    Producto,
    TransferenciaCuenta,
    Usuario,
)

from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


def test_setup_usa_el_usuario_indicado(monkeypatch):
    monkeypatch.setenv("SETUP_TOKEN", "t" * 40)
    cliente = app.test_client()

    respuesta = cliente.post(
        "/setup",
        json={"nombre": "Dueño", "usuario": "mi.usuario", "password": "secreto1"},
        headers={"X-Setup-Token": "t" * 40},
    )

    assert respuesta.status_code == 200
    usuario = Usuario.query.one()
    assert usuario.usuario == "mi.usuario"
    assert usuario.rol == "SuperAdmin"


def test_setup_exige_usuario(monkeypatch):
    monkeypatch.setenv("SETUP_TOKEN", "t" * 40)
    cliente = app.test_client()

    respuesta = cliente.post(
        "/setup",
        json={"nombre": "Dueño", "password": "secreto1"},
        headers={"X-Setup-Token": "t" * 40},
    )

    assert respuesta.status_code == 400
    assert Usuario.query.count() == 0


def test_endpoint_venta_directa_eliminado():
    cajero = crear_usuario("Cajero")
    cliente = app.test_client()
    iniciar_sesion(cliente, cajero)

    respuesta = cliente.post(
        "/api/venta",
        json={"producto": "Pan", "precio": 1000},
    )

    assert respuesta.status_code in (404, 405)


def test_entrada_de_fondo_suma_al_saldo_y_aparece_en_movimientos():
    admin = crear_usuario("Administrador")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    respuesta = cliente.post("/api/fondo/entradas", json={
        "concepto": "Inversión inicial",
        "categoria": "Inversión de capital",
        "valor": 500000,
        "destino_fondo": "Banco",
    })
    assert respuesta.status_code == 200, respuesta.get_json()

    resumen = cliente.get("/api/fondo/resumen").get_json()
    assert resumen["banco_actual"] == 500000
    assert resumen["efectivo_actual"] == 0
    assert resumen["entradas_historicas"] == 500000

    movimientos = cliente.get(
        "/api/fondo/movimientos?tipo=Entrada+manual"
    ).get_json()
    assert movimientos["paginacion"]["total_registros"] == 1
    assert movimientos["movimientos"][0]["entrada"] == 500000
    assert movimientos["movimientos"][0]["destino"] == "Banco"


def test_entrada_de_fondo_valida_categoria_y_rol():
    admin = crear_usuario("Administrador")
    cajero = crear_usuario("Cajero")
    cliente = app.test_client()

    iniciar_sesion(cliente, admin)
    respuesta = cliente.post("/api/fondo/entradas", json={
        "concepto": "X",
        "categoria": "Inventada",
        "valor": 100,
        "destino_fondo": "Efectivo",
    })
    assert respuesta.status_code == 400

    iniciar_sesion(cliente, cajero)
    respuesta = cliente.post("/api/fondo/entradas", json={
        "concepto": "X",
        "categoria": "Préstamo",
        "valor": 100,
        "destino_fondo": "Efectivo",
    })
    assert respuesta.status_code == 403
    assert EntradaFondo.query.count() == 0


def test_compra_sin_saldo_se_rechaza_y_con_saldo_se_registra():
    admin = crear_usuario("Administrador")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    compra = {
        "tipo_producto": "nuevo",
        "nombre": "Mantequilla",
        "unidad": "kg",
        "categoria": "Lácteos",
        "cantidad": 2,
        "precio": 30000,
        "metodo_pago": "Efectivo",
    }
    respuesta = cliente.post("/api/inventario/compras", json=compra)
    assert respuesta.status_code == 400
    assert "efectivo" in respuesta.get_json()["mensaje"].lower()
    assert Compra.query.count() == 0

    cliente.post("/api/fondo/entradas", json={
        "concepto": "Aporte",
        "categoria": "Aporte de socio",
        "valor": 30000,
        "destino_fondo": "Efectivo",
    })
    respuesta = cliente.post("/api/inventario/compras", json=compra)
    assert respuesta.status_code == 200, respuesta.get_json()
    assert Compra.query.count() == 1


def test_gasto_de_caja_no_supera_el_efectivo_de_la_caja():
    cajero = crear_usuario("Cajero")
    db.session.add(Caja(apertura=10000, usuario_id=cajero.id))
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, cajero)

    respuesta = cliente.post("/api/gasto", json={
        "concepto": "Taxi",
        "categoria": "Transporte",
        "valor": 15000,
    })
    assert respuesta.status_code == 400
    assert Gasto.query.count() == 0

    respuesta = cliente.post("/api/gasto", json={
        "concepto": "Taxi",
        "categoria": "Transporte",
        "valor": 10000,
    })
    assert respuesta.status_code == 200
    assert Gasto.query.count() == 1


def test_supervision_ve_historial_de_transferencias_pendientes_y_recibidas():
    admin = crear_usuario("Administrador")
    cajero_a = crear_usuario("Cajero", nombre="Ana")
    cajero_b = crear_usuario("Cajero", nombre="Beto")
    for cajero in (cajero_a, cajero_b):
        db.session.add(Caja(apertura=0, usuario_id=cajero.id))
    producto = Producto(nombre="Pan", precio=2000, categoria="Panes")
    db.session.add(producto)
    db.session.commit()

    cuentas = []
    for nombre in ("Mesa 1", "Mesa 2"):
        cuenta = Cuenta(nombre=nombre, usuario_id=cajero_a.id)
        db.session.add(cuenta)
        db.session.flush()
        db.session.add(DetalleCuenta(
            cuenta_id=cuenta.id,
            producto_id=producto.id,
            producto_nombre="Pan",
            precio_unitario=2000,
            cantidad=2,
        ))
        cuentas.append(cuenta)
    db.session.commit()

    cliente_a = app.test_client()
    iniciar_sesion(cliente_a, cajero_a)
    for cuenta in cuentas:
        respuesta = cliente_a.post(
            f"/api/cuentas/{cuenta.id}/transferir",
            json={"destinatario_id": cajero_b.id},
        )
        assert respuesta.status_code == 200

    cliente_b = app.test_client()
    iniciar_sesion(cliente_b, cajero_b)
    primera = TransferenciaCuenta.query.filter_by(
        cuenta_id=cuentas[0].id
    ).one()
    assert cliente_b.post(
        f"/api/cuentas/transferencias/{primera.id}/aceptar"
    ).status_code == 200

    cliente_admin = app.test_client()
    iniciar_sesion(cliente_admin, admin)
    datos = cliente_admin.get(
        "/api/supervision/transferencias-cuentas"
    ).get_json()

    assert datos["pendientes"] == 1
    por_cuenta = {t["cuenta"]: t for t in datos["transferencias"]}
    assert por_cuenta["Mesa 1"]["estado"] == "aceptada"
    assert por_cuenta["Mesa 1"]["fecha_recepcion"]
    assert por_cuenta["Mesa 2"]["estado"] == "pendiente"
    assert por_cuenta["Mesa 2"]["fecha_recepcion"] is None
    assert por_cuenta["Mesa 2"]["remitente"] == "Ana"
    assert por_cuenta["Mesa 2"]["destinatario"] == "Beto"
    assert por_cuenta["Mesa 2"]["total"] == 4000
    # Las pendientes aparecen primero.
    assert datos["transferencias"][0]["estado"] == "pendiente"

    solo_pendientes = cliente_admin.get(
        "/api/supervision/transferencias-cuentas?estado=pendiente"
    ).get_json()
    assert [t["cuenta"] for t in solo_pendientes["transferencias"]] == ["Mesa 2"]

    iniciar_sesion(cliente_a, cajero_a)
    assert cliente_a.get(
        "/api/supervision/transferencias-cuentas"
    ).status_code == 403


def test_no_se_puede_crear_ni_promover_otro_superadmin():
    superadmin = crear_usuario("SuperAdmin")
    cajero = crear_usuario("Cajero")
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    crear = cliente.post("/api/usuarios", json={
        "nombre": "Otro",
        "usuario": "otro.sa",
        "password": "secreto1",
        "rol": "SuperAdmin",
    })
    promover = cliente.patch(
        f"/api/superadmin/usuarios/{cajero.id}",
        json={"rol": "SuperAdmin"},
    )

    assert crear.status_code == 409
    assert promover.status_code == 409
    assert Usuario.query.filter_by(rol="SuperAdmin").count() == 1
    assert db.session.get(Usuario, cajero.id).rol == "Cajero"


def test_el_superadmin_no_se_puede_degradar_archivar_ni_desactivar():
    superadmin = crear_usuario("SuperAdmin")
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)
    url = f"/api/superadmin/usuarios/{superadmin.id}"

    assert cliente.patch(url, json={"rol": "Administrador"}).status_code == 409
    assert cliente.patch(url, json={"archivado": True}).status_code == 409
    assert cliente.post(
        f"/api/usuarios/{superadmin.id}/estado",
        json={"activo": False},
    ).status_code == 409

    usuario = db.session.get(Usuario, superadmin.id)
    assert (usuario.rol, usuario.activo, usuario.archivado) == (
        "SuperAdmin", True, False
    )
    # Editar su nombre (enviando su mismo rol y estado) sigue funcionando.
    respuesta = cliente.patch(url, json={
        "nombre": "Dueño",
        "rol": "SuperAdmin",
        "activo": True,
    })
    assert respuesta.status_code == 200


def test_cantidad_por_linea_de_cuenta_maximo_999():
    cajero = crear_usuario("Cajero")
    producto = Producto(nombre="Pan", precio=2000, categoria="Panes")
    db.session.add_all([producto, Caja(apertura=0, usuario_id=cajero.id)])
    db.session.commit()
    cuenta = Cuenta(nombre="Mesa", usuario_id=cajero.id)
    db.session.add(cuenta)
    db.session.flush()
    detalle = DetalleCuenta(
        cuenta_id=cuenta.id,
        producto_id=producto.id,
        producto_nombre="Pan",
        precio_unitario=2000,
        cantidad=1,
    )
    db.session.add(detalle)
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, cajero)
    url = f"/api/cuentas/{cuenta.id}/productos/{detalle.id}"

    assert cliente.patch(url, json={"cantidad": 1000}).status_code == 400
    assert cliente.patch(url, json={"cantidad": 999}).status_code == 200
    assert cliente.post(
        f"/api/cuentas/{cuenta.id}/productos",
        json={"producto_id": producto.id},
    ).status_code == 400
    assert db.session.get(DetalleCuenta, detalle.id).cantidad == 999


def test_endpoints_obsoletos_eliminados():
    admin = crear_usuario("Administrador")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    for metodo, url in (
        ("get", "/api/resumen"),
        ("get", "/api/dashboard"),
        ("get", "/api/ventas"),
        ("get", "/api/gastos"),
        ("get", "/api/compras"),
        ("post", "/api/compras"),
        ("get", "/api/consumos"),
        ("post", "/api/consumos"),
    ):
        respuesta = getattr(cliente, metodo)(url, json={})
        assert respuesta.status_code in (404, 405), url


def test_historial_inventario_tolera_pagina_cero_o_negativa():
    admin = crear_usuario("Administrador")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    for pagina in ("0", "-5"):
        respuesta = cliente.get(f"/inventario/historial?pagina={pagina}")
        assert respuesta.status_code == 200

import io
import secrets

import pytest
from PIL import Image
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash

from app import app, db
from models import (
    AjusteInventario,
    Auditoria,
    Caja,
    Cuenta,
    DetalleCuenta,
    Inventario,
    Producto,
    Usuario,
    VersionSesionUsuario,
)
from werkzeug.security import check_password_hash


def crear_usuario(rol, nombre="Usuario de prueba"):
    usuario = Usuario(
        nombre=nombre,
        usuario="usuario-{}".format(secrets.token_hex(4)),
        password_hash=generate_password_hash("password-seguro"),
        rol=rol,
        activo=True,
    )
    db.session.add(usuario)
    db.session.flush()
    db.session.add(VersionSesionUsuario(
        usuario_id=usuario.id,
        token=secrets.token_urlsafe(32),
    ))
    db.session.commit()
    return usuario


def imagen_png(ancho=320, alto=240, color=(200, 120, 40)):
    salida = io.BytesIO()
    Image.new("RGB", (ancho, alto), color).save(salida, format="PNG")
    return salida.getvalue()


def iniciar_sesion(cliente, usuario):
    version = db.session.get(VersionSesionUsuario, usuario.id)
    with cliente.session_transaction() as sesion:
        sesion["usuario_id"] = usuario.id
        sesion["auth_token"] = version.token
        sesion["rol"] = usuario.rol
        sesion["usuario"] = usuario.usuario


@pytest.mark.parametrize(
    ("rol", "recurso"),
    [
        (rol, recurso)
        for rol in ("Administrador", "Cajero", "Consulta")
        for recurso in ("productos", "inventario", "usuarios")
    ],
)
def test_roles_no_superadmin_reciben_403_en_api_protegida(rol, recurso):
    usuario = crear_usuario(rol)
    if recurso == "productos":
        registro = Producto(nombre="Producto", precio=100, categoria="Otros")
        payload = {"precio": 200}
    elif recurso == "inventario":
        registro = Inventario(
            nombre="Harina",
            stock=0,
            categoria="Insumos",
            unidad="kg",
            precio_compra=0,
            precio_unitario=0,
        )
        payload = {"nombre": "Harina modificada"}
    else:
        registro = crear_usuario("Cajero", "Usuario objetivo")
        payload = {"nombre": "Nombre modificado"}
    if recurso != "usuarios":
        db.session.add(registro)
        db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)

    respuesta = cliente.patch(
        "/api/superadmin/{}/{}".format(recurso, registro.id),
        json=payload,
    )

    expected_status = (
        200
        if rol == "Administrador" and recurso == "productos"
        else 403
    )
    assert respuesta.status_code == expected_status
    assert respuesta.json["ok"] is (expected_status == 200)


def test_api_superadmin_requiere_sesion():
    respuesta = app.test_client().patch(
        "/api/superadmin/productos/1",
        json={"precio": 200},
    )

    assert respuesta.status_code == 401
    assert respuesta.json["ok"] is False


def test_vistas_administrativas_renderizan_para_superadmin():
    superadmin = crear_usuario("SuperAdmin")
    db.session.add_all([
        Producto(nombre="Producto", precio=100, categoria="Otros"),
        Inventario(
            nombre="Harina",
            stock=0,
            categoria="Insumos",
            unidad="kg",
            precio_compra=0,
            precio_unitario=0,
        ),
    ])
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    for ruta in (
        "/productos",
        "/inventario",
        "/usuarios",
        "/superadmin/auditoria",
    ):
        respuesta = cliente.get(ruta)
        assert respuesta.status_code == 200, ruta
        if ruta == "/inventario":
            html = respuesta.get_data(as_text=True)
            assert "Stock mínimo" not in html
            assert "stock_minimo" not in html


def productos_de_la_carta(html):
    import json

    inicio = html.index("const PRODUCTOS_CARTA = ") + len("const PRODUCTOS_CARTA = ")
    fin = html.index(";\n", inicio)
    return json.loads(html[inicio:fin])


def test_carta_agrupa_por_categoria_con_desactivados_al_final():
    superadmin = crear_usuario("SuperAdmin")
    db.session.add_all([
        Producto(nombre="Americano", precio=2500, categoria="Bebidas", activo=False),
        Producto(nombre="Latte", precio=4000, categoria="Bebidas"),
        Producto(nombre="Cappuccino", precio=3800, categoria="Bebidas"),
        Producto(nombre="Pan", precio=2000, categoria="Panes"),
    ])
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    respuesta = cliente.get("/productos")
    productos = productos_de_la_carta(respuesta.get_data(as_text=True))

    assert respuesta.status_code == 200
    bebidas = [p["nombre"] for p in productos if p["categoria"] == "Bebidas"]
    assert bebidas == ["Cappuccino", "Latte", "Americano"]
    assert {p["nombre"] for p in productos} == {
        "Americano", "Latte", "Cappuccino", "Pan"
    }
    assert all(
        set(p) >= {"id", "precio", "activo", "imagen_url", "tiene_historial"}
        for p in productos
    )


def test_carta_marca_productos_con_historial_solo_para_superadmin():
    superadmin = crear_usuario("SuperAdmin")
    admin = crear_usuario("Administrador")
    vendido = Producto(nombre="Vendido", precio=100, categoria="Otros")
    nuevo = Producto(nombre="Nuevo", precio=100, categoria="Otros")
    db.session.add_all([vendido, nuevo])
    db.session.flush()
    caja = Caja(apertura=0, usuario_id=superadmin.id)
    db.session.add(caja)
    db.session.flush()
    cuenta = Cuenta(nombre="Mesa", usuario_id=superadmin.id, caja_id=caja.id)
    db.session.add(cuenta)
    db.session.flush()
    db.session.add(DetalleCuenta(
        cuenta_id=cuenta.id,
        producto_id=vendido.id,
        producto_nombre="Vendido",
        precio_unitario=100,
        cantidad=1,
    ))
    db.session.commit()

    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)
    carta = {
        p["nombre"]: p
        for p in productos_de_la_carta(
            cliente.get("/productos").get_data(as_text=True)
        )
    }
    assert carta["Vendido"]["tiene_historial"] is True
    assert carta["Nuevo"]["tiene_historial"] is False

    iniciar_sesion(cliente, admin)
    html = cliente.get("/productos").get_data(as_text=True)
    assert all(
        p["tiene_historial"] is False for p in productos_de_la_carta(html)
    )
    assert 'id="modalEditarProducto"' not in html


def test_admin_accede_a_equipo_y_ve_solo_acciones_permitidas():
    admin = crear_usuario("Administrador")
    cajero = crear_usuario("Cajero")
    superadmin = crear_usuario("SuperAdmin")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    for ruta in ("/usuarios", "/productos", "/inventario"):
        assert cliente.get(ruta).status_code == 200

    respuesta = cliente.get("/api/usuarios")
    permisos = {
        registro["rol"]: registro
        for registro in respuesta.json
    }

    assert respuesta.status_code == 200
    assert permisos["Cajero"]["puede_editar_nombre"] is True
    assert permisos["Cajero"]["puede_cambiar_estado"] is True
    assert permisos["Cajero"]["puede_cambiar_password"] is True
    assert permisos["Administrador"]["puede_editar"] is False
    assert permisos["Administrador"]["puede_editar_nombre"] is True
    assert permisos["Administrador"]["puede_cambiar_estado"] is False
    assert permisos["Administrador"]["puede_cambiar_password"] is True
    assert permisos["Administrador"]["puede_eliminar"] is False
    assert permisos["SuperAdmin"]["puede_editar_nombre"] is False
    assert permisos["SuperAdmin"]["puede_cambiar_estado"] is False
    assert db.session.get(Usuario, superadmin.id) is not None
    assert db.session.get(Usuario, cajero.id) is not None


def test_superadmin_filtra_auditoria_por_admin_o_todos_los_cambios():
    superadmin = crear_usuario("SuperAdmin")
    admin_uno = crear_usuario("Administrador", "Admin Uno")
    admin_dos = crear_usuario("Administrador", "Admin Dos")
    cajero = crear_usuario("Cajero")
    for actor in (admin_uno, admin_dos, superadmin, cajero):
        db.session.add(Auditoria(
            usuario_id=actor.id,
            entidad="producto",
            entidad_id=str(actor.id),
            accion="editar",
            valores_anteriores={"precio": 10},
            valores_nuevos={"precio": 20},
        ))
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    todos_usuarios = cliente.get("/api/superadmin/auditoria")
    solo_admins = cliente.get(
        "/api/superadmin/auditoria?administrador_id=todos"
    )
    admin_especifico = cliente.get(
        "/api/superadmin/auditoria?administrador_id={}".format(admin_uno.id)
    )
    todos_los_cambios = cliente.get(
        "/api/superadmin/auditoria?administrador_id=all"
    )
    usuario_no_admin = cliente.get(
        "/api/superadmin/auditoria?administrador_id={}".format(cajero.id)
    )

    assert todos_usuarios.status_code == 200
    assert todos_usuarios.json["paginacion"]["total_registros"] == 4
    assert {
        administrador["id"]
        for administrador in todos_usuarios.json["administradores"]
    } == {admin_uno.id, admin_dos.id}
    assert admin_especifico.status_code == 200
    assert admin_especifico.json["paginacion"]["total_registros"] == 1
    assert admin_especifico.json["registros"][0]["usuario"] == admin_uno.usuario
    assert solo_admins.status_code == 200
    assert solo_admins.json["paginacion"]["total_registros"] == 2
    assert todos_los_cambios.status_code == 200
    assert todos_los_cambios.json["paginacion"]["total_registros"] == 4
    assert usuario_no_admin.status_code == 404

    pagina = cliente.get("/superadmin/auditoria")
    assert pagina.status_code == 200
    assert b"filtroAdministrador" in pagina.data
    assert b"Todos los usuarios" in pagina.data


def test_sesion_se_invalida_al_restablecer_contrasena_propia():
    superadmin = crear_usuario("SuperAdmin")
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    respuesta = cliente.patch(
        "/api/superadmin/usuarios/{}".format(superadmin.id),
        json={"password": "nueva-password"},
    )

    assert respuesta.status_code == 200
    assert respuesta.json["sesion_cerrada"] is True
    assert cliente.get("/api/superadmin/auditoria").status_code == 401


def test_no_permite_eliminar_usuario_con_caja_historica():
    superadmin = crear_usuario("SuperAdmin")
    usuario_operativo = crear_usuario("Cajero")
    db.session.add(Caja(
        apertura=100,
        usuario_id=usuario_operativo.id,
    ))
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    respuesta = cliente.delete(
        "/api/superadmin/usuarios/{}".format(usuario_operativo.id)
    )

    assert respuesta.status_code == 409
    assert db.session.get(Usuario, usuario_operativo.id) is not None


def test_admin_puede_crear_producto_editar_solo_precio_y_cambiar_estado():
    admin = crear_usuario("Administrador")
    producto = Producto(nombre="Producto", precio=100, categoria="Otros")
    db.session.add(producto)
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    crear = cliente.post(
        "/api/superadmin/productos",
        data={
            "nombre": "Nuevo",
            "categoria": "Panes",
            "precio": "200",
            "imagen": (io.BytesIO(imagen_png()), "nuevo.png"),
        },
        content_type="multipart/form-data",
    )
    editar_precio = cliente.patch(
        "/api/productos/{}".format(producto.id),
        json={"precio": 250},
    )
    editar_categoria = cliente.patch(
        "/api/productos/{}".format(producto.id),
        json={"precio": 300, "categoria": "Bebidas"},
    )
    desactivar = cliente.post(
        "/api/productos/{}/desactivar".format(producto.id)
    )
    activar = cliente.post(
        "/api/productos/{}/activar".format(producto.id)
    )

    assert crear.status_code == 200 and crear.json["ok"]
    assert editar_precio.status_code == 200 and editar_precio.json["ok"]
    assert editar_categoria.status_code == 403
    assert desactivar.status_code == 200 and desactivar.json["ok"]
    assert activar.status_code == 200 and activar.json["ok"]
    assert db.session.get(Producto, producto.id).precio == 250
    assert db.session.get(Producto, producto.id).categoria == "Otros"
    assert db.session.get(Producto, producto.id).activo is True


def test_admin_puede_agregar_inventario_y_ajustar_stock_y_precio():
    admin = crear_usuario("Administrador")
    articulo = Inventario(
        nombre="Harina",
        stock=2,
        categoria="Insumos",
        unidad="kg",
        precio_compra=20,
        precio_unitario=10,
    )
    db.session.add(articulo)
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    crear = cliente.post(
        "/api/superadmin/inventario",
        json={
            "nombre": "Azucar",
            "unidad": "kg",
            "categoria": "Insumos",
            "cantidad": 1,
            "precio_unitario": 5,
        },
    )
    ajustar_stock = cliente.post(
        "/api/inventario/{}/ajuste".format(articulo.id),
        json={
            "stock_nuevo": 4,
            "precio_unitario": 10,
            "categoria": "Insumos",
            "tipo_motivo": "correccion_error",
            "comentario": "Se registraron 2 kg de menos",
        },
    )
    cambiar_precio = cliente.post(
        "/api/inventario/{}/ajuste".format(articulo.id),
        json={
            "stock_nuevo": 4,
            "precio_unitario": 11,
            "categoria": "Insumos",
            "tipo_motivo": "correccion_error",
            "comentario": "Precio mal digitado en la factura",
        },
    )
    cambiar_categoria = cliente.post(
        "/api/inventario/{}/ajuste".format(articulo.id),
        json={
            "stock_nuevo": 4,
            "precio_unitario": 10,
            "categoria": "Otra",
            "motivo": "Cambio de categoría",
        },
    )

    assert crear.status_code == 200 and crear.json["ok"]
    assert ajustar_stock.status_code == 200 and ajustar_stock.json["ok"]
    assert cambiar_precio.status_code == 200 and cambiar_precio.json["ok"]
    assert cambiar_categoria.status_code == 403
    assert db.session.get(Inventario, articulo.id).stock == 4
    assert db.session.get(Inventario, articulo.id).precio_unitario == 11
    assert db.session.get(Inventario, articulo.id).categoria == "Insumos"


def test_inventario_muestra_total_general_y_total_de_categoria():
    superadmin = crear_usuario("SuperAdmin")
    db.session.add_all([
        Inventario(
            nombre="Harina",
            stock=2,
            categoria="Insumos",
            unidad="kg",
            precio_compra=1000,
            precio_unitario=1000,
        ),
        Inventario(
            nombre="Azúcar",
            stock=3,
            categoria="Insumos",
            unidad="kg",
            precio_compra=500,
            precio_unitario=500,
        ),
        Inventario(
            nombre="Caja",
            stock=1,
            categoria="Empaques",
            unidad="unidad",
            precio_compra=4000,
            precio_unitario=4000,
        ),
    ])
    db.session.commit()

    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)
    respuesta = cliente.get("/inventario?categoria=Insumos")
    html = respuesta.get_data(as_text=True)

    assert respuesta.status_code == 200
    assert "Valor total de todo el inventario" in html
    assert "Valor filtrado" in html
    assert "7.500 COP" in html
    assert "3.500 COP" in html
    assert html.index("Valor total de todo el inventario") < html.index(
        "<thead>"
    )


def test_cambio_solo_de_precio_se_registra_y_aparece_en_historial():
    admin = crear_usuario("Administrador")
    articulo = Inventario(
        nombre="Harina",
        stock=2,
        categoria="Insumos",
        unidad="kg",
        precio_compra=20,
        precio_unitario=10,
    )
    db.session.add(articulo)
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    respuesta = cliente.post(
        "/api/inventario/{}/ajuste".format(articulo.id),
        json={
            "stock_nuevo": 2,
            "precio_unitario": 15,
            "categoria": "Insumos",
            "tipo_motivo": "correccion_error",
            "comentario": "Actualización del costo por unidad",
        },
    )

    assert respuesta.status_code == 200
    assert respuesta.json["ok"] is True
    assert db.session.get(Inventario, articulo.id).stock == 2
    assert db.session.get(Inventario, articulo.id).precio_unitario == 15

    ajuste = AjusteInventario.query.filter_by(
        inventario_id=articulo.id
    ).one()
    assert ajuste.stock_anterior == 2
    assert ajuste.stock_nuevo == 2
    assert ajuste.precio_unitario_anterior == 10
    assert ajuste.precio_unitario_nuevo == 15
    assert ajuste.usuario_id == admin.id
    assert ajuste.motivo == "Actualización del costo por unidad"
    assert ajuste.tipo_motivo == "correccion_error"
    auditoria = Auditoria.query.filter_by(
        entidad="inventario",
        entidad_id=str(articulo.id),
        accion="ajustar",
    ).one()
    assert auditoria.usuario_id == admin.id
    assert auditoria.valores_anteriores["precio_unitario"] == 10
    assert auditoria.valores_nuevos["precio_unitario"] == 15
    assert auditoria.motivo == "Corrección de error · Actualización del costo por unidad"

    historial = cliente.get("/inventario/historial?movimiento=precio")
    assert historial.status_code == 200
    assert "Cambio de precio" in historial.get_data(as_text=True)
    assert "$10 COP" in historial.get_data(as_text=True)
    assert "$15 COP" in historial.get_data(as_text=True)
    assert ajuste.motivo in historial.get_data(as_text=True)


def test_admin_gestiona_usuarios_solo_con_permisos_de_cajero_y_consulta():
    admin = crear_usuario("Administrador")
    cajero = crear_usuario("Cajero")
    otro_admin = crear_usuario("Administrador", "Otro admin")
    superadmin = crear_usuario("SuperAdmin")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    crear_cajero = cliente.post(
        "/api/usuarios",
        json={
            "nombre": "Cajero nuevo",
            "usuario": "cajero-nuevo",
            "password": "password123",
            "rol": "Cajero",
        },
    )
    crear_admin = cliente.post(
        "/api/usuarios",
        json={
            "nombre": "Admin nuevo",
            "usuario": "admin-nuevo",
            "password": "password123",
            "rol": "Administrador",
        },
    )
    cambiar_nombre = cliente.post(
        "/api/usuarios/{}/nombre".format(cajero.id),
        json={"nombre": "Cajero renombrado"},
    )
    cambiar_nombre_admin = cliente.post(
        "/api/usuarios/{}/nombre".format(otro_admin.id),
        json={"nombre": "No permitido"},
    )
    cambiar_nombre_propio = cliente.post(
        "/api/usuarios/{}/nombre".format(admin.id),
        json={"nombre": "Admin renombrado"},
    )
    cambiar_nombre_superadmin = cliente.post(
        "/api/usuarios/{}/nombre".format(superadmin.id),
        json={"nombre": "No permitido"},
    )
    cambiar_estado = cliente.post(
        "/api/usuarios/{}/estado".format(cajero.id),
        json={"activo": False},
    )
    cambiar_estado_admin = cliente.post(
        "/api/usuarios/{}/estado".format(otro_admin.id),
        json={"activo": False},
    )
    cambiar_estado_superadmin = cliente.post(
        "/api/usuarios/{}/estado".format(superadmin.id),
        json={"activo": False},
    )
    cambiar_password_cajero = cliente.post(
        "/api/usuarios/{}/password".format(cajero.id),
        json={"password": "nueva-password"},
    )
    cambiar_password_admin = cliente.post(
        "/api/usuarios/{}/password".format(otro_admin.id),
        json={"password": "nueva-password"},
    )

    assert crear_cajero.status_code == 200 and crear_cajero.json["ok"]
    assert crear_admin.status_code == 403
    assert cambiar_nombre.status_code == 200
    assert cambiar_nombre_admin.status_code == 403
    assert cambiar_nombre_propio.status_code == 200
    assert cambiar_nombre_superadmin.status_code == 403
    assert cambiar_estado.status_code == 200
    assert cambiar_estado_admin.status_code == 403
    assert cambiar_estado_superadmin.status_code == 403
    assert cambiar_password_cajero.status_code == 200
    assert cambiar_password_admin.status_code == 403
    assert db.session.get(Usuario, cajero.id).nombre == "Cajero renombrado"
    assert db.session.get(Usuario, cajero.id).activo is False
    assert db.session.get(Usuario, otro_admin.id).activo is True
    assert db.session.get(Usuario, superadmin.id).activo is True
    assert db.session.get(Usuario, admin.id).nombre == "Admin renombrado"
    assert check_password_hash(
        db.session.get(Usuario, cajero.id).password_hash,
        "nueva-password",
    )


def test_admin_puede_cambiar_su_propia_contrasena_y_se_cierra_sesion():
    admin = crear_usuario("Administrador")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    respuesta = cliente.post(
        "/api/usuarios/{}/password".format(admin.id),
        json={"password": "mi-password-nueva"},
    )

    assert respuesta.status_code == 200
    assert respuesta.json["sesion_cerrada"] is True
    assert check_password_hash(
        db.session.get(Usuario, admin.id).password_hash,
        "mi-password-nueva",
    )


def test_admin_no_puede_desactivar_al_superadmin():
    admin = crear_usuario("Administrador")
    superadmin = crear_usuario("SuperAdmin")
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    respuesta = cliente.post(
        "/api/usuarios/{}/estado".format(superadmin.id),
        json={"activo": False},
    )

    assert respuesta.status_code == 403
    assert db.session.get(Usuario, superadmin.id).activo is True


def test_superadmin_edita_y_audita_sin_alterar_precio_historico():
    superadmin = crear_usuario("SuperAdmin")
    producto = Producto(nombre="Producto", precio=100, categoria="Otros")
    db.session.add(producto)
    db.session.flush()
    cuenta = Cuenta(
        nombre="Cuenta histórica",
        usuario_id=superadmin.id,
        estado="abierta",
    )
    db.session.add(cuenta)
    db.session.flush()
    detalle = DetalleCuenta(
        cuenta_id=cuenta.id,
        producto_id=producto.id,
        producto_nombre=producto.nombre,
        precio_unitario=100,
        cantidad=1,
    )
    db.session.add(detalle)
    db.session.commit()

    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)
    respuesta = cliente.patch(
        "/api/superadmin/productos/{}".format(producto.id),
        json={"precio": 250},
    )

    assert respuesta.status_code == 200
    assert respuesta.json["ok"] is True
    assert db.session.get(Producto, producto.id).precio == 250
    assert db.session.get(DetalleCuenta, detalle.id).precio_unitario == 100
    auditoria = Auditoria.query.filter_by(
        entidad="producto",
        entidad_id=str(producto.id),
        accion="editar",
    ).one()
    assert auditoria.valores_anteriores["precio"] == 100
    assert auditoria.valores_nuevos["precio"] == 250


def test_no_permite_eliminar_producto_con_detalle_historico():
    superadmin = crear_usuario("SuperAdmin")
    producto = Producto(nombre="Producto", precio=100, categoria="Otros")
    db.session.add(producto)
    db.session.flush()
    cuenta = Cuenta(
        nombre="Cuenta histórica",
        usuario_id=superadmin.id,
        estado="abierta",
    )
    db.session.add(cuenta)
    db.session.flush()
    db.session.add(DetalleCuenta(
        cuenta_id=cuenta.id,
        producto_id=producto.id,
        producto_nombre=producto.nombre,
        precio_unitario=100,
        cantidad=1,
    ))
    db.session.commit()

    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)
    respuesta = cliente.delete(
        "/api/superadmin/productos/{}".format(producto.id)
    )

    assert respuesta.status_code == 409
    assert db.session.get(Producto, producto.id) is not None


def test_no_permite_eliminar_inventario_con_ajustes():
    superadmin = crear_usuario("SuperAdmin")
    articulo = Inventario(
        nombre="Harina",
        stock=0,
        categoria="Insumos",
        unidad="kg",
        precio_compra=0,
        precio_unitario=0,
    )
    db.session.add(articulo)
    db.session.flush()
    db.session.add(AjusteInventario(
        inventario_id=articulo.id,
        producto=articulo.nombre,
        stock_anterior=0,
        stock_nuevo=0,
        variacion=0,
        unidad=articulo.unidad,
        motivo="Ajuste de apertura",
        usuario_id=superadmin.id,
    ))
    db.session.commit()

    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)
    respuesta = cliente.delete(
        "/api/superadmin/inventario/{}".format(articulo.id)
    )

    assert respuesta.status_code == 409
    assert db.session.get(Inventario, articulo.id) is not None


def test_no_permite_desactivar_ni_eliminar_al_ultimo_superadmin():
    superadmin = crear_usuario("SuperAdmin")
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    desactivar = cliente.patch(
        "/api/superadmin/usuarios/{}".format(superadmin.id),
        json={"activo": False},
    )
    eliminar = cliente.delete(
        "/api/superadmin/usuarios/{}".format(superadmin.id)
    )

    assert desactivar.status_code == 409
    assert eliminar.status_code == 409
    assert db.session.get(Usuario, superadmin.id).activo is True


def test_fallo_de_commit_hace_rollback_y_no_guarda_auditoria(monkeypatch):
    superadmin = crear_usuario("SuperAdmin")
    producto = Producto(nombre="Producto", precio=100, categoria="Otros")
    db.session.add(producto)
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    def fallar_commit(_session):
        raise SQLAlchemyError("fallo simulado")

    monkeypatch.setattr(Session, "commit", fallar_commit)
    respuesta = cliente.patch(
        "/api/superadmin/productos/{}".format(producto.id),
        json={"precio": 250},
    )

    assert respuesta.status_code == 500
    assert db.session.get(Producto, producto.id).precio == 100
    assert Auditoria.query.filter_by(
        entidad="producto",
        entidad_id=str(producto.id),
    ).count() == 0

from io import BytesIO
import json
import secrets
from urllib.error import HTTPError

import pytest
from PIL import Image
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import create_engine, inspect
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
from migrations.product_image_url import upgrade as migrar_imagen_producto
from product_storage import StorageError, preparar_imagen_producto
import product_storage


def crear_imagen_prueba(formato="JPEG", tamano=(40, 30)):
    imagen = Image.new("RGB", tamano, color=(150, 40, 60))
    archivo = BytesIO()
    imagen.save(archivo, format=formato)
    return archivo.getvalue()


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

    ruta = (
        "/api/productos/{}".format(registro.id)
        if rol == "Administrador" and recurso == "productos"
        else "/api/superadmin/{}/{}".format(recurso, registro.id)
    )
    respuesta = cliente.patch(
        ruta,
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


def test_migracion_imagen_producto_es_repetible_en_sqlite():
    motor = create_engine("sqlite://")
    try:
        with motor.begin() as conexion:
            conexion.exec_driver_sql(
                "CREATE TABLE producto (id INTEGER PRIMARY KEY)"
            )

        migrar_imagen_producto(motor)
        migrar_imagen_producto(motor)

        columnas = {
            columna["name"]
            for columna in inspect(motor).get_columns("producto")
        }
        assert "imagen_url" in columnas
    finally:
        motor.dispose()


def test_creacion_producto_exige_imagen_y_rechaza_archivos_invalidos(
    monkeypatch
):
    superadmin = crear_usuario("SuperAdmin")
    monkeypatch.setattr(
        "app.subir_imagen_producto",
        lambda contenido: "https://example.supabase.co/image.webp"
    )
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)
    campos = {
        "nombre": "Producto",
        "categoria": "Panes",
        "precio": "100",
    }

    sin_imagen = cliente.post(
        "/api/productos",
        data=campos,
    )
    imagen_mayor_a_dos_mb = crear_imagen_prueba() + bytes(
        2 * 1024 * 1024 + 1
    )
    imagen_grande_aceptada = cliente.post(
        "/api/productos",
        data={
            **campos,
            "imagen": (
                BytesIO(imagen_mayor_a_dos_mb),
                "grande.jpg",
            ),
        },
    )
    no_es_imagen = cliente.post(
        "/api/productos",
        data={
            **campos,
            "imagen": (BytesIO(b"contenido falso"), "falso.jpg"),
        },
    )
    url_arbitraria = cliente.post(
        "/api/productos",
        data={
            **campos,
            "imagen_url": "https://attacker.invalid/image.jpg",
            "imagen": (
                BytesIO(crear_imagen_prueba()),
                "producto.jpg",
            ),
        },
    )

    assert sin_imagen.status_code == 400
    assert "obligatoria" in sin_imagen.json["mensaje"]
    assert imagen_grande_aceptada.status_code == 200
    assert imagen_grande_aceptada.json["ok"] is True
    assert no_es_imagen.status_code == 400
    assert url_arbitraria.status_code == 400
    assert Producto.query.count() == 1


def test_superadmin_crea_producto_con_imagen_y_audita(monkeypatch):
    superadmin = crear_usuario("SuperAdmin")
    imagen_url = (
        "https://example.supabase.co/storage/v1/object/public/productos/"
        "12345678-1234-1234-1234-123456789012.webp"
    )
    monkeypatch.setattr(
        "app.subir_imagen_producto",
        lambda contenido: imagen_url
    )
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    respuesta = cliente.post(
        "/api/productos",
        data={
            "nombre": "Producto con imagen",
            "categoria": "Panes",
            "precio": "3500",
            "imagen": (BytesIO(crear_imagen_prueba()), "pan.jpg"),
        },
    )

    producto = db.session.get(Producto, respuesta.json["id"])
    auditoria = Auditoria.query.filter_by(
        entidad="producto",
        entidad_id=str(producto.id),
        accion="crear",
    ).one()
    assert respuesta.status_code == 200 and respuesta.json["ok"]
    assert producto.imagen_url == imagen_url
    assert auditoria.usuario_id == superadmin.id
    assert auditoria.fecha is not None
    assert auditoria.valores_nuevos["imagen_url"] == imagen_url


def test_pillow_optimiza_y_comprueba_contenido_real_de_imagen():
    from werkzeug.datastructures import FileStorage

    imagen_webp = preparar_imagen_producto(FileStorage(
        stream=BytesIO(crear_imagen_prueba(tamano=(1200, 900))),
        filename="nombre-original.jpg",
        content_type="image/jpeg",
    ))
    with Image.open(BytesIO(imagen_webp)) as imagen:
        assert imagen.format == "WEBP"
        assert imagen.size == (800, 600)

    with pytest.raises(ValueError, match="no coincide"):
        preparar_imagen_producto(FileStorage(
            stream=BytesIO(crear_imagen_prueba("PNG")),
            filename="falso.jpg",
            content_type="image/jpeg",
        ))


def test_storage_crea_bucket_publico_y_subida_usa_uuid(
    monkeypatch
):
    class RespuestaStorage:
        status = 200

        def __init__(self, contenido=b""):
            self.contenido = contenido

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return self.contenido

    llamadas = []

    def fake_urlopen(solicitud, timeout):
        llamadas.append(solicitud)
        if solicitud.method == "GET":
            raise HTTPError(
                solicitud.full_url,
                404,
                "Bucket no existe",
                {},
                BytesIO(b"")
            )
        if solicitud.full_url.endswith("/storage/v1/bucket"):
            payload = json.loads(solicitud.data)
            assert payload["public"] is True
            assert "file_size_limit" not in payload
            return RespuestaStorage(b'{"public": true, "file_size_limit": null}')
        return RespuestaStorage()

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "solo-en-servidor")
    monkeypatch.setattr(product_storage, "urlopen", fake_urlopen)

    url = product_storage.subir_imagen_producto(b"webp-optimizado")

    assert len(llamadas) == 3
    assert llamadas[0].full_url.endswith("/storage/v1/bucket/productos")
    assert llamadas[1].method == "POST"
    assert llamadas[2].method == "POST"
    assert "/storage/v1/object/productos/" in llamadas[2].full_url
    assert llamadas[2].data == b"webp-optimizado"
    nombre = url.rsplit("/", 1)[-1]
    assert nombre.endswith(".webp")
    assert len(nombre) == 41
    assert "solo-en-servidor" not in url


def test_storage_hace_publico_un_bucket_existente(
    monkeypatch
):
    class RespuestaStorage:
        status = 200

        def __init__(self, contenido=b"{}"):
            self.contenido = contenido

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return self.contenido

    metodos = []

    def fake_urlopen(solicitud, timeout):
        metodos.append(solicitud.method)
        if solicitud.method == "GET":
            return RespuestaStorage(
                b'{"public": false, "file_size_limit": 2097152}'
            )
        if solicitud.method == "PUT":
            payload = json.loads(solicitud.data)
            assert payload["public"] is True
            assert payload["file_size_limit"] is None
        return RespuestaStorage()

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "solo-en-servidor")
    monkeypatch.setattr(product_storage, "urlopen", fake_urlopen)

    product_storage._asegurar_bucket_publico()

    assert metodos == ["GET", "PUT"]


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
        if ruta == "/productos":
            html = respuesta.get_data(as_text=True)
            assert 'alt="Imagen de Producto"' in html
            campo_imagen = html.split('id="imagen"', 1)[1].split(">", 1)[0]
            assert "required" in campo_imagen.split()
            assert 'id="editarProductoImagen"' in html

    productos_api = cliente.get("/api/productos")
    assert productos_api.status_code == 200
    assert productos_api.json[0]["imagen_url"].endswith(
        "/static/img/productos/default.webp"
    )
    assert cliente.get(
        "/static/img/productos/default.webp"
    ).status_code == 200


def test_administrador_ve_miniaturas_pero_no_selector_de_imagen():
    admin = crear_usuario("Administrador")
    db.session.add(Producto(
        nombre="Producto",
        precio=100,
        categoria="Otros",
    ))
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    respuesta = cliente.get("/productos")
    html = respuesta.get_data(as_text=True)

    assert respuesta.status_code == 200
    assert 'alt="Imagen de Producto"' in html
    assert 'id="imagen"' in html
    assert 'id="editarProductoImagen"' not in html


def test_filtro_de_producto_actualiza_la_lista_y_el_selector():
    superadmin = crear_usuario("SuperAdmin")
    producto_filtrado = Producto(
        nombre="Producto elegido",
        precio=100,
        categoria="Otros",
    )
    producto_no_filtrado = Producto(
        nombre="Producto oculto",
        precio=200,
        categoria="Otros",
    )
    db.session.add_all([producto_filtrado, producto_no_filtrado])
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    respuesta = cliente.get(
        "/productos?producto={}".format(producto_filtrado.id)
    )
    html = respuesta.get_data(as_text=True)
    filas = html.split("<tbody>", 1)[1].split("</tbody>", 1)[0]

    assert respuesta.status_code == 200
    assert "Producto elegido" in filas
    assert "Producto oculto" not in filas
    assert (
        "document.getElementById('filtroCategoriaProducto').value=''; "
        "this.form.submit()"
    ) in html
    assert (
        "document.getElementById('filtroProducto').value=''; "
        "this.form.submit()"
    ) in html
    assert 'value="{}"'.format(producto_filtrado.id) in html
    assert "selected" in html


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


def test_admin_puede_crear_producto_editar_solo_precio_y_cambiar_estado(
    monkeypatch
):
    admin = crear_usuario("Administrador")
    producto = Producto(nombre="Producto", precio=100, categoria="Otros")
    db.session.add(producto)
    db.session.commit()
    monkeypatch.setattr(
        "app.subir_imagen_producto",
        lambda contenido: (
            "https://example.supabase.co/storage/v1/object/public/"
            "productos/12345678-1234-1234-1234-123456789012.webp"
        )
    )
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)

    crear = cliente.post(
        "/api/superadmin/productos",
        data={
            "nombre": "Nuevo",
            "categoria": "Panes",
            "precio": "200",
            "imagen": (BytesIO(crear_imagen_prueba()), "nuevo.jpg"),
        },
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
    edicion_superadmin = cliente.patch(
        "/api/superadmin/productos/{}".format(producto.id),
        json={"precio": 275},
    )
    editar_imagen_admin = cliente.patch(
        "/api/productos/{}".format(producto.id),
        data={
            "precio": "275",
            "imagen": (BytesIO(crear_imagen_prueba()), "nueva.jpg"),
        },
    )

    assert crear.status_code == 200 and crear.json["ok"]
    assert crear.json["imagen_url"].endswith(
        "12345678-1234-1234-1234-123456789012.webp"
    )
    assert editar_precio.status_code == 200 and editar_precio.json["ok"]
    assert editar_categoria.status_code == 403
    assert edicion_superadmin.status_code == 403
    assert editar_imagen_admin.status_code == 403
    assert desactivar.status_code == 200 and desactivar.json["ok"]
    assert activar.status_code == 200 and activar.json["ok"]
    assert db.session.get(Producto, producto.id).precio == 250
    assert db.session.get(Producto, producto.id).categoria == "Otros"
    assert db.session.get(Producto, producto.id).activo is True


def test_superadmin_reemplaza_imagen_despues_de_actualizar_producto(
    monkeypatch
):
    superadmin = crear_usuario("SuperAdmin")
    imagen_anterior = (
        "https://example.supabase.co/storage/v1/object/public/productos/"
        "12345678-1234-1234-1234-123456789012.webp"
    )
    imagen_nueva = (
        "https://example.supabase.co/storage/v1/object/public/productos/"
        "87654321-4321-4321-4321-210987654321.webp"
    )
    producto = Producto(
        nombre="Producto",
        precio=100,
        categoria="Otros",
        imagen_url=imagen_anterior,
    )
    db.session.add(producto)
    db.session.commit()
    id_producto = producto.id
    eliminadas = []

    def subir(contenido):
        with Image.open(BytesIO(contenido)) as imagen:
            assert imagen.format == "WEBP"
        return imagen_nueva

    def eliminar(url):
        assert url == imagen_anterior
        db.session.expire_all()
        assert db.session.get(Producto, id_producto).imagen_url == imagen_nueva
        eliminadas.append(url)
        return True

    monkeypatch.setattr("app.subir_imagen_producto", subir)
    monkeypatch.setattr("app.eliminar_imagen_producto", eliminar)
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    respuesta = cliente.patch(
        "/api/superadmin/productos/{}".format(id_producto),
        data={
            "nombre": "Producto editado",
            "categoria": "Panes",
            "precio": "250",
            "activo": "true",
            "imagen": (BytesIO(crear_imagen_prueba()), "nueva.jpg"),
        },
    )

    db.session.expire_all()
    producto_actualizado = db.session.get(Producto, id_producto)
    auditoria = Auditoria.query.filter_by(
        entidad="producto",
        entidad_id=str(id_producto),
        accion="cambiar_imagen",
    ).one()
    assert respuesta.status_code == 200 and respuesta.json["ok"]
    assert producto_actualizado.imagen_url == imagen_nueva
    assert producto_actualizado.precio == 250
    assert eliminadas == [imagen_anterior]
    assert auditoria.valores_anteriores["precio"] == 100
    assert auditoria.valores_nuevos["precio"] == 250
    assert auditoria.valores_anteriores["imagen_url"] == imagen_anterior
    assert auditoria.valores_nuevos["imagen_url"] == imagen_nueva


def test_fallo_al_eliminar_imagen_anterior_revierte_el_reemplazo(
    monkeypatch
):
    superadmin = crear_usuario("SuperAdmin")
    imagen_anterior = (
        "https://example.supabase.co/storage/v1/object/public/productos/"
        "12345678-1234-1234-1234-123456789012.webp"
    )
    imagen_nueva = (
        "https://example.supabase.co/storage/v1/object/public/productos/"
        "87654321-4321-4321-4321-210987654321.webp"
    )
    producto = Producto(
        nombre="Producto",
        precio=100,
        categoria="Otros",
        imagen_url=imagen_anterior,
    )
    db.session.add(producto)
    db.session.commit()
    id_producto = producto.id
    eliminadas = []

    monkeypatch.setattr(
        "app.subir_imagen_producto",
        lambda contenido: imagen_nueva
    )

    def eliminar(url):
        eliminadas.append(url)
        if url == imagen_anterior:
            raise StorageError("fallo simulado")
        return True

    monkeypatch.setattr("app.eliminar_imagen_producto", eliminar)
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    respuesta = cliente.patch(
        "/api/superadmin/productos/{}".format(id_producto),
        data={
            "nombre": "Producto editado",
            "categoria": "Panes",
            "precio": "250",
            "activo": "true",
            "imagen": (BytesIO(crear_imagen_prueba()), "nueva.jpg"),
        },
    )

    db.session.expire_all()
    producto_revertido = db.session.get(Producto, id_producto)
    assert respuesta.status_code == 502
    assert producto_revertido.imagen_url == imagen_anterior
    assert producto_revertido.nombre == "Producto"
    assert producto_revertido.precio == 100
    assert eliminadas == [imagen_anterior, imagen_nueva]
    assert Auditoria.query.filter_by(
        entidad="producto",
        entidad_id=str(id_producto),
        accion="cambiar_imagen",
    ).count() == 0


def test_no_elimina_una_imagen_de_storage_compartida(monkeypatch):
    superadmin = crear_usuario("SuperAdmin")
    imagen_compartida = (
        "https://example.supabase.co/storage/v1/object/public/productos/"
        "12345678-1234-1234-1234-123456789012.webp"
    )
    imagen_nueva = (
        "https://example.supabase.co/storage/v1/object/public/productos/"
        "87654321-4321-4321-4321-210987654321.webp"
    )
    productos = [
        Producto(
            nombre=nombre,
            precio=100,
            categoria="Otros",
            imagen_url=imagen_compartida,
        )
        for nombre in ("Producto 1", "Producto 2")
    ]
    db.session.add_all(productos)
    db.session.commit()
    id_producto = productos[0].id
    id_producto_compartido = productos[1].id
    eliminadas = []
    monkeypatch.setattr(
        "app.subir_imagen_producto",
        lambda contenido: imagen_nueva
    )
    monkeypatch.setattr(
        "app.eliminar_imagen_producto",
        lambda url: eliminadas.append(url)
    )
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)

    respuesta = cliente.patch(
        "/api/superadmin/productos/{}".format(id_producto),
        data={
            "nombre": "Producto editado",
            "categoria": "Panes",
            "precio": "250",
            "activo": "true",
            "imagen": (BytesIO(crear_imagen_prueba()), "nueva.jpg"),
        },
    )

    db.session.expire_all()
    assert respuesta.status_code == 200
    assert db.session.get(
        Producto,
        id_producto_compartido
    ).imagen_url == imagen_compartida
    assert eliminadas == []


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
            "motivo": "Conteo",
        },
    )
    cambiar_precio = cliente.post(
        "/api/inventario/{}/ajuste".format(articulo.id),
        json={
            "stock_nuevo": 4,
            "precio_unitario": 11,
            "categoria": "Insumos",
            "motivo": "Cambio de precio",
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
    assert "Valor total de Insumos" in html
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
            "motivo": "Actualización del costo por unidad",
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
    auditoria = Auditoria.query.filter_by(
        entidad="inventario",
        entidad_id=str(articulo.id),
        accion="ajustar",
    ).one()
    assert auditoria.usuario_id == admin.id
    assert auditoria.valores_anteriores["precio_unitario"] == 10
    assert auditoria.valores_nuevos["precio_unitario"] == 15
    assert auditoria.motivo == "Actualización del costo por unidad"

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

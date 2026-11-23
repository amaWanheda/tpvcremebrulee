import io
import json

import pytest
from PIL import Image
from sqlalchemy.exc import SQLAlchemyError

import almacenamiento_imagenes
from almacenamiento_imagenes import (
    ImagenNoValida,
    procesar_imagen_producto,
    ruta_desde_url,
)
from app import app, db
from models import Auditoria, Producto

from tests.test_superadmin_crud import crear_usuario, imagen_png, iniciar_sesion

URL_ANTIGUA = (
    "https://ejemplo.supabase.co/storage/v1/object/public/"
    "productos/productos/" + "a" * 32 + ".webp"
)


class ArchivoFalso:
    """Imita el FileStorage de Werkzeug para probar el procesado."""

    def __init__(self, contenido, nombre="foto.png"):
        self.filename = nombre
        self.stream = io.BytesIO(contenido)


def formulario(**campos):
    datos = {
        "nombre": "Croissant",
        "categoria": "Panes",
        "precio": "3500",
        "imagen": (io.BytesIO(imagen_png()), "croissant.png"),
    }
    datos.update(campos)
    return {k: v for k, v in datos.items() if v is not None}


def cliente_con(rol):
    usuario = crear_usuario(rol)
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)
    return cliente, usuario


def crear_producto_con_imagen(url=URL_ANTIGUA):
    producto = Producto(
        nombre="Café",
        precio=2500,
        categoria="Bebidas",
        imagen_url=url,
    )
    db.session.add(producto)
    db.session.commit()
    return producto


# --- Creación -------------------------------------------------------------

@pytest.mark.parametrize("rol", ["SuperAdmin", "Administrador"])
def test_crear_producto_con_imagen(rol, almacenamiento):
    cliente, usuario = cliente_con(rol)

    respuesta = cliente.post(
        "/api/superadmin/productos",
        data=formulario(),
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 200, respuesta.get_json()
    producto = Producto.query.one()
    url_subida, contenido = almacenamiento.subidas[0]
    assert producto.imagen_url == url_subida
    assert respuesta.get_json()["imagen_url"] == url_subida
    # Lo que se sube es WEBP 800x600, no el archivo original.
    with Image.open(io.BytesIO(contenido)) as subida:
        assert subida.format == "WEBP"
        assert subida.size == (800, 600)
    auditoria = Auditoria.query.filter_by(
        entidad="producto",
        accion="crear",
    ).one()
    assert auditoria.usuario_id == usuario.id
    assert auditoria.valores_nuevos["imagen_url"] == url_subida


def test_no_se_puede_crear_sin_imagen(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")

    sin_archivo = cliente.post(
        "/api/superadmin/productos",
        data=formulario(imagen=None),
        content_type="multipart/form-data",
    )
    en_json = cliente.post(
        "/api/superadmin/productos",
        json={"nombre": "Pan", "categoria": "Panes", "precio": 2000},
    )

    assert sin_archivo.status_code == 400
    assert "imagen" in sin_archivo.get_json()["mensaje"].lower()
    assert en_json.status_code == 400
    assert Producto.query.count() == 0
    assert almacenamiento.subidas == []


def test_no_acepta_url_de_imagen_enviada_por_el_navegador(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")

    respuesta = cliente.post(
        "/api/superadmin/productos",
        data=formulario(imagen_url="https://malicioso.example/x.webp"),
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 400
    assert Producto.query.count() == 0


def test_rechaza_imagen_mayor_de_2_mb(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    grande = b"\x89PNG" + b"0" * (2 * 1024 * 1024 + 10)

    respuesta = cliente.post(
        "/api/superadmin/productos",
        data=formulario(imagen=(io.BytesIO(grande), "grande.png")),
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 400
    assert "2 MB" in respuesta.get_json()["mensaje"]
    assert almacenamiento.subidas == []


def test_rechaza_solicitud_demasiado_grande(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    enorme = b"0" * (4 * 1024 * 1024)

    respuesta = cliente.post(
        "/api/superadmin/productos",
        data=formulario(imagen=(io.BytesIO(enorme), "enorme.png")),
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 413
    assert respuesta.get_json()["ok"] is False


@pytest.mark.parametrize(
    ("contenido", "nombre"),
    [
        (b"esto no es una imagen", "falsa.png"),
        (b"", "vacia.jpg"),
        (imagen_png()[:60], "truncada.png"),
        (b"GIF89a" + b"\x00" * 50, "animacion.gif"),
    ],
)
def test_rechaza_archivos_que_no_son_imagenes_validas(
    contenido, nombre, almacenamiento
):
    cliente, _ = cliente_con("SuperAdmin")

    respuesta = cliente.post(
        "/api/superadmin/productos",
        data=formulario(imagen=(io.BytesIO(contenido), nombre)),
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 400
    assert almacenamiento.subidas == []
    assert Producto.query.count() == 0


def test_rechaza_gif_aunque_sea_imagen_real():
    salida = io.BytesIO()
    Image.new("RGB", (10, 10)).save(salida, format="GIF")

    with pytest.raises(ImagenNoValida):
        procesar_imagen_producto(ArchivoFalso(salida.getvalue(), "x.png"))


def test_fallo_de_storage_no_crea_producto(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    almacenamiento.fallar_subida = True

    respuesta = cliente.post(
        "/api/superadmin/productos",
        data=formulario(),
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 503
    assert Producto.query.count() == 0


# --- Procesado de la imagen ------------------------------------------------

def test_procesado_recorta_centrado_y_quita_transparencia():
    salida = io.BytesIO()
    Image.new("RGBA", (1600, 400), (255, 0, 0, 0)).save(salida, format="PNG")

    resultado = procesar_imagen_producto(ArchivoFalso(salida.getvalue()))

    with Image.open(io.BytesIO(resultado)) as imagen:
        assert imagen.format == "WEBP"
        assert imagen.size == (800, 600)
        assert imagen.mode == "RGB"
        # La transparencia se rellena con blanco.
        assert imagen.getpixel((400, 300))[0] > 240


def test_procesado_acepta_jpeg_y_webp():
    for formato in ("JPEG", "WEBP"):
        salida = io.BytesIO()
        Image.new("RGB", (900, 900), (10, 20, 30)).save(salida, format=formato)
        resultado = procesar_imagen_producto(ArchivoFalso(salida.getvalue()))
        with Image.open(io.BytesIO(resultado)) as imagen:
            assert imagen.size == (800, 600)


# --- Edición ----------------------------------------------------------------

def test_superadmin_cambia_la_imagen_y_borra_la_anterior(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    producto = crear_producto_con_imagen()

    respuesta = cliente.patch(
        f"/api/superadmin/productos/{producto.id}",
        data={"imagen": (io.BytesIO(imagen_png()), "nueva.png")},
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 200, respuesta.get_json()
    nueva_url = almacenamiento.subidas[0][0]
    assert db.session.get(Producto, producto.id).imagen_url == nueva_url
    assert almacenamiento.eliminadas == [URL_ANTIGUA]
    auditoria = Auditoria.query.filter_by(accion="editar").one()
    assert auditoria.valores_anteriores["imagen_url"] == URL_ANTIGUA
    assert auditoria.valores_nuevos["imagen_url"] == nueva_url


def test_superadmin_edita_campos_sin_imagen_y_conserva_la_actual(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    producto = crear_producto_con_imagen()

    respuesta = cliente.patch(
        f"/api/superadmin/productos/{producto.id}",
        data={
            "nombre": "Café americano",
            "categoria": "Bebidas",
            "precio": "2800",
            "activo": "false",
        },
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 200, respuesta.get_json()
    actualizado = db.session.get(Producto, producto.id)
    assert actualizado.nombre == "Café americano"
    assert actualizado.precio == 2800
    assert actualizado.activo is False
    assert actualizado.imagen_url == URL_ANTIGUA
    assert almacenamiento.subidas == []
    assert almacenamiento.eliminadas == []


def test_no_borra_imagen_compartida_con_otro_producto(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    producto = crear_producto_con_imagen()
    otro = Producto(
        nombre="Té",
        precio=2000,
        categoria="Bebidas",
        imagen_url=URL_ANTIGUA,
    )
    db.session.add(otro)
    db.session.commit()

    respuesta = cliente.patch(
        f"/api/superadmin/productos/{producto.id}",
        data={"imagen": (io.BytesIO(imagen_png()), "nueva.png")},
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 200
    assert almacenamiento.eliminadas == []
    assert db.session.get(Producto, otro.id).imagen_url == URL_ANTIGUA


def test_si_falla_la_base_se_conserva_la_imagen_anterior(
    almacenamiento, monkeypatch
):
    cliente, _ = cliente_con("SuperAdmin")
    producto = crear_producto_con_imagen()
    producto_id = producto.id

    def commit_fallido():
        raise SQLAlchemyError("fallo simulado")

    monkeypatch.setattr(db.session, "commit", commit_fallido)
    respuesta = cliente.patch(
        f"/api/superadmin/productos/{producto_id}",
        data={"imagen": (io.BytesIO(imagen_png()), "nueva.png")},
        content_type="multipart/form-data",
    )
    monkeypatch.undo()

    assert respuesta.status_code == 500
    nueva_url = almacenamiento.subidas[0][0]
    # La anterior no se toca; la nueva (huérfana) se limpia.
    assert almacenamiento.eliminadas == [nueva_url]
    db.session.expire_all()
    assert db.session.get(Producto, producto_id).imagen_url == URL_ANTIGUA


def test_si_falla_la_subida_al_editar_no_cambia_nada(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    producto = crear_producto_con_imagen()
    almacenamiento.fallar_subida = True

    respuesta = cliente.patch(
        f"/api/superadmin/productos/{producto.id}",
        data={
            "nombre": "Otro nombre",
            "imagen": (io.BytesIO(imagen_png()), "nueva.png"),
        },
        content_type="multipart/form-data",
    )

    assert respuesta.status_code == 503
    db.session.expire_all()
    actual = db.session.get(Producto, producto.id)
    assert actual.imagen_url == URL_ANTIGUA
    assert actual.nombre == "Café"
    assert almacenamiento.eliminadas == []


@pytest.mark.parametrize(
    "ruta",
    ["/api/superadmin/productos/{}", "/api/productos/{}"],
)
def test_admin_recibe_403_al_cambiar_la_imagen(ruta, almacenamiento):
    cliente, _ = cliente_con("Administrador")
    producto = crear_producto_con_imagen()

    con_precio = cliente.patch(
        ruta.format(producto.id),
        data={
            "precio": "3000",
            "imagen": (io.BytesIO(imagen_png()), "nueva.png"),
        },
        content_type="multipart/form-data",
    )
    solo_imagen = cliente.patch(
        ruta.format(producto.id),
        data={"imagen": (io.BytesIO(imagen_png()), "nueva.png")},
        content_type="multipart/form-data",
    )

    assert con_precio.status_code == 403
    assert solo_imagen.status_code == 403
    assert almacenamiento.subidas == []
    actual = db.session.get(Producto, producto.id)
    assert actual.imagen_url == URL_ANTIGUA
    assert actual.precio == 2500


def test_admin_solo_puede_editar_el_precio(almacenamiento):
    cliente, _ = cliente_con("Administrador")
    producto = crear_producto_con_imagen()

    precio = cliente.patch(
        f"/api/productos/{producto.id}",
        json={"precio": 3000},
    )
    nombre = cliente.patch(
        f"/api/productos/{producto.id}",
        data={"precio": "3100", "nombre": "Otro"},
        content_type="multipart/form-data",
    )
    estado = cliente.patch(
        f"/api/productos/{producto.id}",
        json={"precio": 3200, "activo": False},
    )

    assert precio.status_code == 200
    assert nombre.status_code == 403
    assert estado.status_code == 403
    actual = db.session.get(Producto, producto.id)
    assert (actual.precio, actual.nombre, actual.activo) == (3000, "Café", True)
    auditoria = Auditoria.query.filter_by(accion="editar").one()
    assert auditoria.valores_anteriores["precio"] == 2500
    assert auditoria.valores_nuevos["precio"] == 3000


def test_eliminar_producto_borra_su_imagen(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    producto = crear_producto_con_imagen()

    respuesta = cliente.delete(f"/api/superadmin/productos/{producto.id}")

    assert respuesta.status_code == 200
    assert almacenamiento.eliminadas == [URL_ANTIGUA]


# --- Caja y listados ------------------------------------------------------

def test_api_productos_devuelve_imagen_o_default(almacenamiento):
    cliente, _ = cliente_con("Cajero")
    crear_producto_con_imagen()
    db.session.add(Producto(nombre="Pan", precio=2000, categoria="Panes"))
    db.session.commit()

    productos = {
        p["nombre"]: p for p in cliente.get("/api/productos").get_json()
    }

    assert productos["Café"]["imagen_url"] == URL_ANTIGUA
    assert productos["Pan"]["imagen_url"] == (
        "/static/img/productos/default.webp"
    )
    assert cliente.get(productos["Pan"]["imagen_url"]).status_code == 200


def test_lista_administrativa_muestra_miniaturas_escapadas(almacenamiento):
    cliente, _ = cliente_con("SuperAdmin")
    db.session.add(Producto(
        nombre='<script>alert("x")</script>',
        precio=2000,
        categoria="Panes",
    ))
    db.session.commit()

    html = cliente.get("/productos").get_data(as_text=True)

    # Los productos van como JSON escapado y se pintan con textContent.
    assert "const PRODUCTOS_CARTA = " in html
    assert "/static/img/productos/default.webp" in html
    assert '<script>alert("x")</script>' not in html


def test_admin_no_ve_selector_de_imagen_en_edicion(almacenamiento):
    cliente, _ = cliente_con("Administrador")
    crear_producto_con_imagen()

    html = cliente.get("/productos").get_data(as_text=True)

    assert 'id="imagenProducto"' in html
    assert 'id="editarProductoImagen"' not in html
    assert 'id="modalPrecioProducto"' in html
    assert URL_ANTIGUA in html


# --- Cliente de Supabase Storage -------------------------------------------

def test_ruta_desde_url_solo_acepta_imagenes_propias(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://ejemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "clave-secreta")

    assert ruta_desde_url(URL_ANTIGUA) == f"productos/{'a' * 32}.webp"
    assert ruta_desde_url("https://otro.example/productos/x.webp") is None
    assert ruta_desde_url(
        "https://ejemplo.supabase.co/storage/v1/object/public/"
        "productos/../secretos.webp"
    ) is None
    assert ruta_desde_url(None) is None


def test_subida_usa_service_role_y_genera_url_publica(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://ejemplo.supabase.co/")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "clave-secreta")
    llamadas = []

    class Respuesta:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def urlopen_falso(solicitud, timeout):
        llamadas.append(solicitud)
        return Respuesta()

    monkeypatch.setattr(
        almacenamiento_imagenes.urllib.request,
        "urlopen",
        urlopen_falso,
    )

    url = almacenamiento_imagenes.subir_imagen_producto(b"webp")
    assert almacenamiento_imagenes.eliminar_imagen_producto(url) is True

    subida, borrado = llamadas
    ruta = ruta_desde_url(url)
    assert url == (
        "https://ejemplo.supabase.co/storage/v1/object/public/productos/" + ruta
    )
    assert subida.get_method() == "POST"
    assert subida.full_url.endswith("/storage/v1/object/productos/" + ruta)
    assert subida.get_header("Authorization") == "Bearer clave-secreta"
    assert subida.get_header("Content-type") == "image/webp"
    assert borrado.get_method() == "DELETE"
    assert json.loads(borrado.data) == {"prefixes": [ruta]}


def test_sin_configuracion_de_supabase_la_subida_falla_controlada(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    with pytest.raises(almacenamiento_imagenes.ErrorAlmacenamiento):
        almacenamiento_imagenes.subir_imagen_producto(b"webp")
    assert almacenamiento_imagenes.eliminar_imagen_producto(URL_ANTIGUA) is False

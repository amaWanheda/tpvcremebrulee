import io
import json
import os
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy.exc import SQLAlchemyError

import almacenamiento_comprobantes
import almacenamiento_imagenes
import app as modulo_app
from almacenamiento_imagenes import ErrorAlmacenamiento
from app import COMPROBANTE_OBLIGATORIO_DESDE, app, db
from hora_negocio import hoy_negocio
from models import (
    Auditoria,
    Compra,
    CompraComprobante,
    CompraDocumento,
    Inventario,
)

from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


@pytest.fixture(autouse=True)
def almacen_local(tmp_path, monkeypatch):
    """Sin Supabase: los comprobantes van a una carpeta temporal."""

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    carpeta = tmp_path / "comprobantes"
    monkeypatch.setitem(app.config, "CARPETA_COMPROBANTES_LOCAL", str(carpeta))
    return carpeta


def archivos_guardados(carpeta):
    if not carpeta.exists():
        return []
    return [p for p in carpeta.rglob("*") if p.is_file()]


def foto_jpeg(lado=40):
    salida = io.BytesIO()
    Image.new("RGB", (lado, lado), (200, 180, 150)).save(salida, "JPEG")
    return salida.getvalue()


def gif():
    salida = io.BytesIO()
    Image.new("P", (20, 20)).save(salida, "GIF")
    return salida.getvalue()


def pdf(tamano=2000):
    cabecera = b"%PDF-1.4\n1 0 obj << >> endobj\n"
    pie = b"\n%%EOF\n"
    return cabecera + b"0" * max(0, tamano - len(cabecera) - len(pie)) + pie


def cliente_con(rol="Administrador"):
    usuario = crear_usuario(rol)
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)
    return cliente, usuario


def dotar_fondo(cliente, valor=1_000_000, destino="Efectivo"):
    respuesta = cliente.post("/api/fondo/entradas", json={
        "concepto": "Aporte",
        "categoria": "Aporte de socio",
        "valor": valor,
        "destino_fondo": destino,
    })
    assert respuesta.status_code == 200, respuesta.get_json()


def articulo(nombre, stock=0, unidad="kg", precio_unitario=1000):
    item = Inventario(
        nombre=nombre,
        stock=stock,
        categoria="Insumos",
        unidad=unidad,
        precio_compra=stock * precio_unitario,
        precio_unitario=precio_unitario,
    )
    db.session.add(item)
    db.session.commit()
    return item


def registrar(cliente, lineas, archivos=(), **cabecera):
    datos = {
        "metodo_pago": "Efectivo",
        "proveedor": "Molinos del Sur",
        "numero_factura": "FV-1001",
        "lineas": json.dumps(lineas),
    }
    datos.update(cabecera)
    datos["comprobantes"] = [
        (io.BytesIO(contenido), nombre) for contenido, nombre in archivos
    ]
    return cliente.post(
        "/api/inventario/compras",
        data=datos,
        content_type="multipart/form-data",
    )


def linea(item, cantidad, precio):
    return {
        "tipo": "existente",
        "inventario_id": item.id,
        "cantidad": cantidad,
        "precio": precio,
    }


def saldo_efectivo(cliente):
    return cliente.get("/api/fondo/resumen").get_json()["efectivo_actual"]


def nada_creado():
    return (
        CompraDocumento.query.count() == 0
        and Compra.query.count() == 0
        and CompraComprobante.query.count() == 0
    )


# ---------- Registro ----------

def test_compra_de_varias_lineas_con_comprobante(almacen_local):
    cliente, admin = cliente_con("Administrador")
    dotar_fondo(cliente)
    harina = articulo("Harina", stock=10, precio_unitario=2000)
    azucar = articulo("Azúcar", stock=0)

    respuesta = registrar(cliente, [
        linea(harina, 5, 15000),
        linea(azucar, 2.5, 10000),
        {"tipo": "nuevo", "nombre": "Mantequilla", "unidad": "kg",
         "categoria": "Lácteos", "cantidad": 4, "precio": 48000},
    ], archivos=[(foto_jpeg(), "factura.jpg")])

    assert respuesta.status_code == 200, respuesta.get_json()
    cuerpo = respuesta.get_json()
    assert cuerpo["compra"]["total"] == 73000
    assert cuerpo["compra"]["lineas"] == 3
    assert cuerpo["compra"]["comprobantes"] == 1

    documento = CompraDocumento.query.one()
    assert documento.total == 73000
    assert documento.proveedor == "Molinos del Sur"
    assert documento.numero_factura == "FV-1001"
    assert documento.metodo_pago == "Efectivo"
    assert documento.usuario_id == admin.id

    lineas = Compra.query.order_by(Compra.id).all()
    assert [c.producto for c in lineas] == ["Harina", "Azúcar", "Mantequilla"]
    assert all(c.compra_documento_id == documento.id for c in lineas)
    assert all(c.fecha == documento.fecha for c in lineas)
    assert all(c.metodo_pago == "Efectivo" for c in lineas)
    assert sum(c.precio for c in lineas) == 73000

    assert db.session.get(Inventario, harina.id).stock == 15
    # Precio medio ponderado: (10 × 2000 + 15000) / 15
    assert db.session.get(Inventario, harina.id).precio_unitario == pytest.approx(35000 / 15)
    assert db.session.get(Inventario, azucar.id).stock == 2.5
    mantequilla = Inventario.query.filter_by(nombre="Mantequilla").one()
    assert mantequilla.stock == 4 and mantequilla.categoria == "Lácteos"

    comprobante = CompraComprobante.query.one()
    assert comprobante.tipo_mime == "image/jpeg"
    assert comprobante.nombre_original == "factura.jpg"
    assert almacenamiento_comprobantes.RUTA_VALIDA.match(comprobante.ruta)
    hoy = hoy_negocio()
    assert comprobante.ruta.startswith(f"facturas/{hoy.year:04d}/{hoy.month:02d}/")
    assert len(archivos_guardados(almacen_local)) == 1

    auditoria = Auditoria.query.filter_by(entidad="compra").one()
    assert auditoria.accion == "crear"
    assert auditoria.entidad_id == str(documento.id)
    assert auditoria.valores_nuevos["total"] == 73000
    assert auditoria.valores_nuevos["comprobantes"] == 1
    assert [l["producto"] for l in auditoria.valores_nuevos["lineas"]] == [
        "Harina", "Azúcar", "Mantequilla"]
    assert auditoria.valores_nuevos["lineas"][2]["nuevo"] is True


def test_el_fondo_baja_exactamente_el_total():
    cliente, _ = cliente_con("SuperAdmin")
    dotar_fondo(cliente, 200000)
    dotar_fondo(cliente, 100000, destino="Banco")
    harina = articulo("Harina")
    leche = articulo("Leche", unidad="l")

    respuesta = registrar(cliente, [
        linea(harina, 1, 12345.5),
        linea(leche, 3, 20000),
    ])
    assert respuesta.status_code == 200, respuesta.get_json()

    resumen = cliente.get("/api/fondo/resumen").get_json()
    assert resumen["efectivo_actual"] == pytest.approx(200000 - 32345.5)
    assert resumen["banco_actual"] == 100000


def test_comprobante_obligatorio_desde_el_umbral(almacen_local):
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")

    respuesta = registrar(cliente, [linea(harina, 1, COMPROBANTE_OBLIGATORIO_DESDE)])
    assert respuesta.status_code == 400
    assert "obligatorio" in respuesta.get_json()["mensaje"]
    assert nada_creado()

    respuesta = registrar(cliente, [linea(harina, 1, COMPROBANTE_OBLIGATORIO_DESDE - 1)])
    assert respuesta.status_code == 200, respuesta.get_json()
    assert CompraComprobante.query.count() == 0

    respuesta = registrar(
        cliente,
        [linea(harina, 1, COMPROBANTE_OBLIGATORIO_DESDE)],
        archivos=[(pdf(), "factura.pdf")],
    )
    assert respuesta.status_code == 200, respuesta.get_json()
    assert CompraComprobante.query.one().tipo_mime == "application/pdf"


@pytest.mark.parametrize(
    ("archivos", "texto"),
    [
        ([(b"esto no es una foto", "factura.jpg")], "no es una foto"),
        ([(gif(), "animada.gif")], "formato"),
        ([(b"%PDF-1.4" + b"0" * (3 * 1024 * 1024), "enorme.pdf")], "3 MB"),
        ([(foto_jpeg(), f"f{i}.jpg") for i in range(4)], "como máximo 3"),
        ([(pdf(2 * 1024 * 1024 + 200_000), "a.pdf"),
          (pdf(2 * 1024 * 1024 + 200_000), "b.pdf")], "4 MB"),
    ],
    ids=["texto-con-extension-jpg", "gif", "pdf-grande", "cuatro-archivos", "total-grande"],
)
def test_archivos_no_validos(almacen_local, archivos, texto):
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")

    respuesta = registrar(cliente, [linea(harina, 1, 60000)], archivos=archivos)

    assert respuesta.status_code == 400
    assert texto in respuesta.get_json()["mensaje"]
    assert nada_creado()
    assert archivos_guardados(almacen_local) == []


def test_peticion_mayor_que_el_limite_de_vercel(almacen_local):
    cliente, _ = cliente_con()
    harina = articulo("Harina")

    respuesta = registrar(
        cliente,
        [linea(harina, 1, 60000)],
        archivos=[(pdf(2_900_000), "a.pdf"), (pdf(2_900_000), "b.pdf")],
    )

    assert respuesta.status_code == 413
    assert "4 MB" in respuesta.get_json()["mensaje"]
    assert nada_creado()


def test_saldo_insuficiente_con_el_total_no_crea_nada(almacen_local):
    cliente, _ = cliente_con()
    dotar_fondo(cliente, 50000)
    harina = articulo("Harina", stock=1)
    leche = articulo("Leche")

    # Cada línea cabe en el saldo; el total no.
    respuesta = registrar(
        cliente,
        [linea(harina, 1, 30000), linea(leche, 1, 30000)],
        archivos=[(foto_jpeg(), "factura.jpg")],
    )

    assert respuesta.status_code == 400
    assert "efectivo" in respuesta.get_json()["mensaje"].lower()
    assert nada_creado()
    assert db.session.get(Inventario, harina.id).stock == 1
    assert archivos_guardados(almacen_local) == []
    assert saldo_efectivo(cliente) == 50000


def test_fallo_del_almacenamiento_no_crea_nada(almacen_local, monkeypatch):
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")
    subir_real = modulo_app.subir_comprobante
    llamadas = []

    def subir_que_falla_al_segundo(validado, carpeta):
        llamadas.append(validado.nombre_original)
        if len(llamadas) == 2:
            raise ErrorAlmacenamiento("No se pudo guardar el comprobante")
        return subir_real(validado, carpeta)

    monkeypatch.setattr(modulo_app, "subir_comprobante", subir_que_falla_al_segundo)

    respuesta = registrar(
        cliente,
        [linea(harina, 1, 60000)],
        archivos=[(foto_jpeg(), "uno.jpg"), (pdf(), "dos.pdf")],
    )

    assert respuesta.status_code == 502
    assert "no se ha registrado" in respuesta.get_json()["mensaje"]
    assert nada_creado()
    assert db.session.get(Inventario, harina.id).stock == 0
    # El primero sí se había subido: se borra.
    assert archivos_guardados(almacen_local) == []


def test_fallo_de_la_base_de_datos_borra_los_archivos(almacen_local, monkeypatch):
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")

    def commit_fallido():
        raise SQLAlchemyError("fallo simulado")

    monkeypatch.setattr(db.session, "commit", commit_fallido)
    respuesta = registrar(
        cliente,
        [linea(harina, 1, 60000)],
        archivos=[(foto_jpeg(), "uno.jpg"), (pdf(), "dos.pdf")],
    )
    monkeypatch.undo()
    db.session.rollback()

    assert respuesta.status_code == 500
    assert nada_creado()
    assert archivos_guardados(almacen_local) == []


def test_lineas_repetidas_y_datos_no_validos():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")

    casos = [
        ([linea(harina, 1, 1000), linea(harina, 2, 2000)], "repetido"),
        ([linea(harina, 1, 1000),
          {"tipo": "nuevo", "nombre": "harina", "unidad": "kg",
           "categoria": "Insumos", "cantidad": 1, "precio": 1000}], "ya existe"),
        ([], "al menos un producto"),
        ([linea(harina, 0, 1000)], "cantidad"),
        ([linea(harina, 1, 0)], "precio"),
        ([{"tipo": "existente", "inventario_id": 9999,
           "cantidad": 1, "precio": 1000}], "no existe"),
    ]
    for lineas, texto in casos:
        respuesta = registrar(cliente, lineas)
        assert respuesta.status_code == 400, lineas
        assert texto in respuesta.get_json()["mensaje"], respuesta.get_json()

    manana = (hoy_negocio() + timedelta(days=1)).isoformat()
    respuesta = registrar(cliente, [linea(harina, 1, 1000)], fecha=manana)
    assert respuesta.status_code == 400
    assert "futura" in respuesta.get_json()["mensaje"]

    respuesta = registrar(cliente, [linea(harina, 1, 1000)], metodo_pago="Tarjeta")
    assert respuesta.status_code == 400
    assert nada_creado()


def test_fecha_anterior_se_guarda_en_documento_y_lineas():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")
    ayer = hoy_negocio() - timedelta(days=1)

    respuesta = registrar(cliente, [linea(harina, 1, 1000)], fecha=ayer.isoformat())

    assert respuesta.status_code == 200, respuesta.get_json()
    documento = CompraDocumento.query.one()
    assert documento.fecha.date() == ayer
    assert Compra.query.one().fecha == documento.fecha


@pytest.mark.parametrize("rol", ["Cajero", "Consulta"])
def test_cajero_y_consulta_no_registran_ni_ven_comprobantes(rol):
    admin, _ = cliente_con("Administrador")
    dotar_fondo(admin)
    harina = articulo("Harina")
    assert registrar(
        admin, [linea(harina, 1, 60000)], archivos=[(foto_jpeg(), "f.jpg")]
    ).status_code == 200
    documento = CompraDocumento.query.one()

    cliente, _ = cliente_con(rol)
    respuesta = registrar(cliente, [linea(harina, 1, 1000)])
    assert respuesta.status_code == 403
    assert Compra.query.count() == 1

    respuesta = cliente.get(f"/api/compras/{documento.id}/comprobantes")
    assert respuesta.status_code == 403
    assert "url" not in respuesta.get_data(as_text=True)

    comprobante = CompraComprobante.query.one()
    assert cliente.get(comprobante.url).status_code == 403


def test_comprobantes_sin_sesion():
    cliente = app.test_client()
    assert cliente.get("/api/compras/1/comprobantes").status_code == 401
    assert cliente.post("/api/inventario/compras", data={}).status_code == 401


def test_administradores_reciben_las_urls_publicas(monkeypatch):
    """Con Supabase: bucket público "facturas", ruta con uuid y la URL
    pública (sin firmar ni caducar). La service role key nunca sale."""

    monkeypatch.setenv("SUPABASE_URL", "https://ejemplo.supabase.co/")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "clave-secreta-de-servicio")
    monkeypatch.delenv("SUPABASE_BUCKET_FACTURAS", raising=False)
    peticiones = []

    class Respuesta:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def urlopen_falso(solicitud, timeout):
        peticiones.append(solicitud)
        return Respuesta()

    monkeypatch.setattr(
        almacenamiento_imagenes.urllib.request,
        "urlopen",
        urlopen_falso,
    )

    for rol in ("Administrador", "SuperAdmin"):
        cliente, _ = cliente_con(rol)
        if rol == "Administrador":
            dotar_fondo(cliente)
            harina = articulo("Harina")
            respuesta = registrar(
                cliente,
                [linea(harina, 1, 60000)],
                archivos=[(foto_jpeg(), "foto.jpg"), (pdf(), "factura.pdf")],
            )
            assert respuesta.status_code == 200, respuesta.get_json()
            documento = CompraDocumento.query.one()

        respuesta = cliente.get(f"/api/compras/{documento.id}/comprobantes")
        assert respuesta.status_code == 200
        texto = respuesta.get_data(as_text=True)
        assert "clave-secreta-de-servicio" not in texto
        comprobantes = respuesta.get_json()["comprobantes"]
        assert [c["es_pdf"] for c in comprobantes] == [False, True]
        prefijo = "https://ejemplo.supabase.co/storage/v1/object/public/facturas/facturas/"
        for comprobante in comprobantes:
            assert comprobante["url"].startswith(prefijo)
            assert "sign" not in comprobante["url"]
            assert "token" not in comprobante["url"]
            ruta = comprobante["url"][len(prefijo) - len("facturas/"):]
            assert almacenamiento_comprobantes.RUTA_VALIDA.match(ruta)

    subidas = [p for p in peticiones if p.get_method() == "POST"]
    assert len(subidas) == 2
    assert subidas[0].full_url.startswith(
        "https://ejemplo.supabase.co/storage/v1/object/facturas/facturas/")
    assert subidas[0].get_header("Authorization") == "Bearer clave-secreta-de-servicio"
    assert subidas[0].get_header("Content-type") == "image/jpeg"
    assert subidas[1].get_header("Content-type") == "application/pdf"


def test_en_vercel_sin_supabase_no_guarda_en_disco(almacen_local, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")

    respuesta = registrar(cliente, [linea(harina, 1, 60000)], archivos=[(pdf(), "f.pdf")])

    assert respuesta.status_code == 502
    assert nada_creado()
    assert archivos_guardados(almacen_local) == []


def test_comprobante_local_solo_para_administracion(almacen_local):
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")
    contenido = foto_jpeg()
    registrar(cliente, [linea(harina, 1, 60000)], archivos=[(contenido, "f.jpg")])
    comprobante = CompraComprobante.query.one()

    assert comprobante.url.startswith("/compras/comprobantes/local/facturas/")
    respuesta = cliente.get(comprobante.url)
    assert respuesta.status_code == 200
    assert respuesta.data == contenido
    assert cliente.get(
        "/compras/comprobantes/local/../app.py"
    ).status_code == 404


# ---------- Compras antiguas, Fondo e historial ----------

def test_compras_antiguas_sin_documento_siguen_en_el_fondo():
    cliente, _ = cliente_con()
    dotar_fondo(cliente, 100000)
    db.session.add(Compra(producto="Harina", cantidad=5, unidad="kg",
                          precio=15000, metodo_pago="Efectivo"))
    db.session.commit()

    assert saldo_efectivo(cliente) == 85000
    movimientos = cliente.get(
        "/api/fondo/movimientos?tipo=Compra+de+inventario"
    ).get_json()["movimientos"]
    assert len(movimientos) == 1
    assert movimientos[0]["concepto"] == "Harina"
    assert movimientos[0]["salida"] == 15000
    assert movimientos[0]["compra_id"] is None
    assert movimientos[0]["comprobantes"] == 0

    html = cliente.get("/inventario/historial?vista=compras").get_data(as_text=True)
    assert "Harina" in html
    assert "Compra anterior al registro de comprobantes" in html


def test_el_historial_del_fondo_agrupa_por_documento():
    cliente, _ = cliente_con()
    dotar_fondo(cliente, 500000)
    db.session.add(Compra(producto="Sal", cantidad=1, unidad="kg",
                          precio=2000, metodo_pago="Efectivo"))
    db.session.commit()
    harina = articulo("Harina")
    leche = articulo("Leche", unidad="l")
    huevos = articulo("Huevos", unidad="unidades")
    antes = cliente.get("/api/fondo/resumen").get_json()

    respuesta = registrar(cliente, [
        linea(harina, 10, 30000),
        linea(leche, 12, 36000),
        linea(huevos, 30, 15000),
    ], archivos=[(foto_jpeg(), "factura.jpg")])
    assert respuesta.status_code == 200, respuesta.get_json()

    despues = cliente.get("/api/fondo/resumen").get_json()
    assert despues["efectivo_actual"] == antes["efectivo_actual"] - 81000

    movimientos = cliente.get(
        "/api/fondo/movimientos?tipo=Compra+de+inventario"
    ).get_json()["movimientos"]
    assert len(movimientos) == 2
    agrupada = movimientos[0]
    assert agrupada["concepto"] == "Molinos del Sur · 3 productos"
    assert agrupada["salida"] == 81000
    assert agrupada["origen"] == "Efectivo"
    assert agrupada["comprobantes"] == 1
    assert agrupada["compra_id"] == CompraDocumento.query.one().id
    assert "Factura N.º FV-1001" in agrupada["detalle"]
    assert movimientos[1]["concepto"] == "Sal"

    # Filtros por ubicación y categoría siguen funcionando con la fila agrupada.
    banco = cliente.get(
        "/api/fondo/movimientos?tipo=Compra+de+inventario&ubicacion=Banco"
    ).get_json()["movimientos"]
    assert banco == []
    inventario = cliente.get(
        "/api/fondo/movimientos?categoria=Inventario"
    ).get_json()["movimientos"]
    assert len(inventario) == 2


def test_historial_de_compras_una_entrada_por_compra():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")
    leche = articulo("Leche", unidad="l")
    registrar(cliente, [linea(harina, 2, 6000), linea(leche, 1, 3000)],
              archivos=[(foto_jpeg(), "f.jpg")])

    html = cliente.get("/inventario/historial?vista=compras").get_data(as_text=True)
    assert html.count('aria-controls="compraFilad') == 1
    assert "Molinos del Sur" in html
    assert "Factura N.º FV-1001" in html
    assert "2 productos" in html
    assert "📎" in html
    assert 'data-comprobantes-compra="' in html
    assert "$9.000" in html
    assert "$3.000 por kg" in html

    # La pestaña de movimientos sigue mostrando una fila por producto.
    html = cliente.get("/inventario/historial").get_data(as_text=True)
    assert "Movimientos de bodega" in html
    assert html.count("Compra registrada") >= 2


def test_formulario_de_nueva_compra_en_inventario():
    cliente, _ = cliente_con()
    articulo("Harina")

    html = cliente.get("/inventario").get_data(as_text=True)
    assert 'id="modalNuevaCompra"' in html
    assert "modal-fullscreen-md-down" in html
    assert 'accept="image/*,application/pdf"' in html
    assert "capture" not in html
    assert "📷 Añadir foto o PDF" in html
    assert "+ Añadir producto" in html
    configuracion = html.split("window.CONFIG_COMPRA = ", 1)[1].split(";</script>", 1)[0]
    configuracion = json.loads(configuracion)
    assert configuracion["obligatorio_desde"] == COMPROBANTE_OBLIGATORIO_DESDE == 50000
    assert configuracion["maximo_comprobantes"] == 3
    assert configuracion["hoy"] == hoy_negocio().isoformat()
    assert configuracion["productos"][0]["nombre"] == "Harina"
    assert configuracion["productos"][0]["unidad"] == "kg"
    assert "SERVICE_ROLE" not in html and "service_role" not in html

    html = cliente.get("/inventario?compra=nueva").get_data(as_text=True)
    assert "window.ABRIR_NUEVA_COMPRA = true" in html


def test_modal_de_salida_del_fondo_explica_las_compras():
    cliente, _ = cliente_con()
    html = cliente.get("/fondo").get_data(as_text=True)
    assert "Inventario → Nueva compra" in html
    assert "No las registres aquí para no contarlas dos veces." in html

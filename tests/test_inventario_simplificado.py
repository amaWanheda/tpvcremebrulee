import io
import json
from datetime import datetime

import pytest

from app import MENSAJE_PERIODO_CERRADO, app, db
from models import (
    AjusteInventario,
    Auditoria,
    Compra,
    CompraDocumento,
    ConteoInventario,
    ConteoInventarioArticulo,
    ConteoInventarioLinea,
    Inventario,
)

from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


@pytest.fixture(autouse=True)
def almacen_local(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setitem(app.config, "CARPETA_COMPROBANTES_LOCAL", str(tmp_path))


def cliente_con(rol="SuperAdmin"):
    usuario = crear_usuario(rol)
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)
    return cliente, usuario


def articulo(nombre, stock, precio_unitario, unidad="kg", categoria="Insumos"):
    item = Inventario(nombre=nombre, stock=stock, categoria=categoria, unidad=unidad,
                      precio_compra=stock * precio_unitario, precio_unitario=precio_unitario)
    db.session.add(item)
    db.session.commit()
    return item


def dotar_fondo(cliente, valor=2_000_000, destino="Efectivo"):
    assert cliente.post("/api/fondo/entradas", json={
        "concepto": "Aporte", "categoria": "Aporte de socio",
        "valor": valor, "destino_fondo": destino,
    }).status_code == 200


def comprar(cliente, lineas, metodo="Efectivo", proveedor="Molinos del Sur"):
    respuesta = cliente.post(
        "/api/inventario/compras",
        data={
            "metodo_pago": metodo,
            "proveedor": proveedor,
            "lineas": json.dumps(lineas),
            "comprobantes": [(io.BytesIO(b"%PDF-1.4\n%%EOF\n"), "f.pdf")],
        },
        content_type="multipart/form-data",
    )
    assert respuesta.status_code == 200, respuesta.get_json()
    return db.session.get(CompraDocumento, respuesta.get_json()["compra"]["id"])


def linea(item, cantidad, precio):
    return {"tipo": "existente", "inventario_id": item.id, "cantidad": cantidad, "precio": precio}


def anular(cliente, documento, motivo="Se digitó mal el total de la factura"):
    return cliente.post(f"/api/compras/{documento.id}/anular", json={"motivo": motivo})


def recargar(item):
    db.session.expire_all()
    return db.session.get(Inventario, item.id)


def saldos(cliente):
    resumen = cliente.get("/api/fondo/resumen").get_json()
    return resumen["efectivo_actual"], resumen["banco_actual"]


def iniciar_conteo(cliente):
    respuesta = cliente.post("/api/inventario/conteos")
    assert respuesta.status_code == 200, respuesta.get_json()
    return db.session.get(ConteoInventario, respuesta.get_json()["conteo_id"])


def linea_de(conteo, item):
    return ConteoInventarioLinea.query.filter_by(conteo_id=conteo.id, inventario_id=item.id).one()


def guardar(cliente, conteo, item, **datos):
    return cliente.put(f"/api/inventario/conteos/{conteo.id}/lineas/{linea_de(conteo, item).id}",
                       json=datos)


def aplicar(cliente, conteo):
    return cliente.post(f"/api/inventario/conteos/{conteo.id}/aplicar",
                        json={"compras_comprobadas": True})


# ---------- Sin ajuste manual ni «Nuevo artículo» ----------

@pytest.mark.parametrize("rol", ["SuperAdmin", "Administrador"])
def test_la_interfaz_ya_no_ofrece_ajustar_stock_ni_nuevo_articulo(rol):
    cliente, _ = cliente_con(rol)
    articulo("Harina", 10, 2000)
    html = cliente.get("/inventario").get_data(as_text=True)

    for texto in ("Ajustar stock", "modalAjuste", "data-ajuste", "Agregar producto",
                  "modalNuevoProducto", "abrirNuevoProductoBtn", "/ajuste"):
        assert texto not in html
    assert 'data-barra-dispara="abrirNuevaCompraBtn"' in html
    assert "🧾 Nueva compra" in html


def test_compra_con_articulo_nuevo_lo_crea_con_su_cantidad_y_precio():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    documento = comprar(cliente, [{"tipo": "nuevo", "nombre": "Crema de leche", "unidad": "l",
                                   "categoria": "Lácteos", "cantidad": 4, "precio": 56000}])

    item = Inventario.query.filter_by(nombre="Crema de leche").one()
    assert (item.stock, item.precio_unitario, item.unidad, item.categoria) == (4, 14000, "l", "Lácteos")
    compra = Compra.query.filter_by(compra_documento_id=documento.id).one()
    assert compra.inventario_id == item.id
    assert compra.precio_unitario_anterior is None


def test_compra_guarda_el_precio_anterior_de_cada_linea():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 10, 2000)
    documento = comprar(cliente, [linea(harina, 10, 30000)])

    compra = Compra.query.filter_by(compra_documento_id=documento.id).one()
    assert (compra.inventario_id, compra.precio_unitario_anterior) == (harina.id, 2000)
    assert recargar(harina).precio_unitario == 2500


def test_formulario_de_compra_con_precio_unitario_y_aviso():
    cliente, _ = cliente_con()
    articulo("Harina", 10, 3600)
    html = cliente.get("/inventario").get_data(as_text=True)

    assert 'class="form-control compra-precio"' in html
    assert 'class="form-control compra-precio-unitario"' in html
    assert "Precio por unidad" in html
    configuracion = json.loads(html.split("window.CONFIG_COMPRA = ", 1)[1].split(";</script>", 1)[0])
    assert configuracion["variacion_aviso"] == 50
    assert configuracion["productos"][0]["precio_unitario"] == 3600

    with open("static/js/compras.js", encoding="utf-8") as archivo:
        codigo = archivo.read()
    # Total ⇄ unitario con redondeo a pesos y aviso por encima del ±50 %.
    assert "Math.round(unitario * cantidad)" in codigo
    assert "Math.round(total / cantidad)" in codigo
    assert "Antes ${dinero(anterior)}/${unidad} → ahora ${dinero(ahora)}/${unidad}" in codigo
    assert "Math.abs(cambio) > CONFIG.variacion_aviso" in codigo


# ---------- Conteo inicial ----------

def test_conteo_inicial_pide_precio_y_permite_anadir_articulos(reloj):
    reloj.fijar(datetime(2026, 11, 2, 9, 0))  # el inicial, cualquier día
    cliente, superadmin = cliente_con()
    sin_precio = articulo("Bandejas", 0, 0, unidad="und", categoria="Empaques")
    vacio = articulo("Moldes", 0, 0, unidad="und", categoria="Empaques")
    harina = articulo("Harina", 10, 2000)
    conteo = iniciar_conteo(cliente)

    html = cliente.get(f"/inventario/conteos/{conteo.id}/contar").get_data(as_text=True)
    assert "Conteo inicial" in html
    assert html.count('class="form-control conteo-precio"') == 2   # Bandejas y Moldes
    assert "Precio por und" in html
    assert "+ Añadir artículo existente en bodega" in html

    # Un artículo con precio no admite precio en el conteo.
    assert guardar(cliente, conteo, harina, cantidad_contada=9, precio_unitario=5).status_code == 400
    assert guardar(cliente, conteo, harina, cantidad_contada=9).status_code == 200
    # Cantidad > 0 sin precio: no se puede aplicar.
    assert guardar(cliente, conteo, sin_precio, cantidad_contada=40).status_code == 200
    assert guardar(cliente, conteo, vacio, cantidad_contada=0).status_code == 200   # 0: sin precio
    respuesta = aplicar(cliente, conteo)
    assert respuesta.status_code == 400
    assert "Bandejas" in respuesta.get_json()["mensaje"]
    assert "Moldes" not in respuesta.get_json()["mensaje"]
    revisar = cliente.get(f"/inventario/conteos/{conteo.id}/revisar").get_data(as_text=True)
    assert "Falta el precio por unidad" in revisar
    assert guardar(cliente, conteo, sin_precio, precio_unitario=0).status_code == 400
    assert guardar(cliente, conteo, sin_precio, precio_unitario=400).status_code == 200

    # Añadir artículos: mismas reglas de nombre que en compras.
    ruta = f"/api/inventario/conteos/{conteo.id}/articulos"
    nuevo = {"nombre": "Azúcar morena", "categoria": "Secos", "unidad": "kg",
             "cantidad": 6.5, "precio_unitario": 4200}
    assert cliente.post(ruta, json=nuevo).status_code == 200
    assert cliente.post(ruta, json={**nuevo, "nombre": "azúcar MORENA"}).status_code == 400
    assert cliente.post(ruta, json={**nuevo, "nombre": "harina"}).status_code == 400
    for falta in ("nombre", "categoria", "unidad", "cantidad", "precio_unitario"):
        assert cliente.post(ruta, json={**nuevo, "nombre": "Otro", falta: ""}).status_code == 400
    assert cliente.post(ruta, json={**nuevo, "nombre": "Cajas", "unidad": "und",
                                    "cantidad": 2.5}).status_code == 400
    quitar = cliente.post(ruta, json={**nuevo, "nombre": "Para quitar"}).get_json()["articulo"]["id"]
    assert cliente.delete(f"{ruta}/{quitar}").status_code == 200

    revisar = cliente.get(f"/inventario/conteos/{conteo.id}/revisar").get_data(as_text=True)
    assert "Artículos añadidos (1)" in revisar and "Azúcar morena" in revisar

    respuesta = aplicar(cliente, conteo)
    assert respuesta.status_code == 200, respuesta.get_json()
    conteo = db.session.get(ConteoInventario, conteo.id)
    assert conteo.inicial is True
    bandejas = recargar(sin_precio)
    assert (bandejas.stock, bandejas.precio_unitario) == (40, 400)
    assert recargar(vacio).precio_unitario == 0
    assert recargar(harina).stock == 9
    azucar = Inventario.query.filter_by(nombre="Azúcar morena").one()
    assert (azucar.stock, azucar.precio_unitario, azucar.unidad, azucar.categoria) == (6.5, 4200, "kg", "Secos")
    assert ConteoInventarioArticulo.query.one().inventario_id == azucar.id
    assert float(conteo.valor_final) == 40 * 400 + 9 * 2000 + 6.5 * 4200
    # Auditoría con motivo "Carga inicial" para precios, cantidades y altas.
    motivos = {(a.entidad_id, a.accion) for a in Auditoria.query.filter_by(motivo="Carga inicial")}
    assert {(str(sin_precio.id), "ajustar"), (str(harina.id), "ajustar"),
            (str(azucar.id), "crear")} <= motivos
    ajuste = AjusteInventario.query.filter_by(inventario_id=sin_precio.id).one()
    assert (ajuste.precio_unitario_anterior, ajuste.precio_unitario_nuevo) == (0, 400)

    # Los conteos siguientes no piden precio ni permiten añadir artículos.
    reloj.fijar(datetime(2026, 11, 29, 9, 0))  # ventana de la 2.ª quincena
    siguiente = iniciar_conteo(cliente)
    html = cliente.get(f"/inventario/conteos/{siguiente.id}/contar").get_data(as_text=True)
    assert "Conteo inicial" not in html
    assert "conteo-precio" not in html.split("<script>", 1)[0].replace("conteo-precio-etiqueta", "")
    assert "Añadir artículo existente en bodega" not in html
    assert cliente.post(f"/api/inventario/conteos/{siguiente.id}/articulos", json=nuevo).status_code == 400
    assert guardar(cliente, siguiente, vacio, precio_unitario=300).status_code == 400


# ---------- Anular compra ----------

@pytest.mark.parametrize("rol", ["Administrador", "Cajero", "Consulta"])
def test_solo_el_superadmin_anula(rol):
    superadmin, _ = cliente_con("SuperAdmin")
    dotar_fondo(superadmin)
    harina = articulo("Harina", 10, 2000)
    documento = comprar(superadmin, [linea(harina, 10, 30000)])

    cliente, _ = cliente_con(rol)
    assert anular(cliente, documento).status_code == 403
    db.session.expire_all()
    assert db.session.get(CompraDocumento, documento.id).estado == "vigente"

    if rol == "Administrador":
        html = cliente.get("/inventario/historial?vista=compras").get_data(as_text=True)
        assert "Anular compra" not in html and "data-anular-compra" not in html
    html = superadmin.get("/inventario/historial?vista=compras").get_data(as_text=True)
    assert 'data-anular-compra="' in html


def test_anular_devuelve_el_dinero_baja_el_stock_y_restaura_el_precio():
    cliente, superadmin = cliente_con()
    dotar_fondo(cliente, 500000)
    dotar_fondo(cliente, 300000, destino="Banco")
    harina = articulo("Harina", 10, 2000)
    documento = comprar(cliente, [linea(harina, 10, 30000)], metodo="Banco")
    assert saldos(cliente) == (500000, 270000)
    assert recargar(harina).precio_unitario == 2500

    respuesta = anular(cliente, documento)

    assert respuesta.status_code == 200, respuesta.get_json()
    assert respuesta.get_json()["avisos"] == []
    assert saldos(cliente) == (500000, 300000)
    item = recargar(harina)
    assert (item.stock, item.precio_unitario) == (10, 2000)
    documento = db.session.get(CompraDocumento, documento.id)
    assert documento.estado == "anulada"
    assert documento.anulada_por_id == superadmin.id
    assert documento.motivo_anulacion == "Se digitó mal el total de la factura"
    assert documento.fecha_anulacion is not None
    # No se borra nada: líneas y comprobantes siguen.
    assert Compra.query.filter_by(compra_documento_id=documento.id).count() == 1
    auditoria = Auditoria.query.filter_by(entidad="compra", accion="anular").one()
    assert auditoria.motivo == "Se digitó mal el total de la factura"
    assert auditoria.valores_nuevos["lineas"][0]["precio_unitario_nuevo"] == 2000

    # Fondo: la fila sigue, marcada como anulada y sin contar en saldos.
    movimiento = cliente.get("/api/fondo/movimientos?tipo=Compra+de+inventario").get_json()["movimientos"][0]
    assert movimiento["anulada"] is True
    assert movimiento["motivo_anulacion"] == "Se digitó mal el total de la factura"
    assert "Anulada: Se digitó mal" in movimiento["detalle"]
    # Historiales: tachada con «Anulada» y su motivo.
    html = cliente.get("/inventario/historial?vista=compras").get_data(as_text=True)
    assert "compra-anulada" in html and ">Anulada<" in html
    assert "Se digitó mal el total de la factura" in html
    assert 'data-anular-compra="' not in html
    html = cliente.get("/inventario/historial").get_data(as_text=True)
    assert "Compra anulada" in html and "<del" in html


def test_anular_varias_compras_seguidas_deshace_el_promedio():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 10, 2000)
    a = comprar(cliente, [linea(harina, 10, 30000)])      # 20 a 2.500
    b = comprar(cliente, [linea(harina, 20, 60000)])      # 40 a 2.750
    assert recargar(harina).precio_unitario == pytest.approx(2750)

    assert anular(cliente, a).status_code == 200
    item = recargar(harina)
    assert item.stock == 30
    assert item.precio_unitario == pytest.approx((20000 + 60000) / 30)

    assert anular(cliente, b).status_code == 200
    item = recargar(harina)
    assert (item.stock, item.precio_unitario) == (10, pytest.approx(2000))


def test_anular_con_varias_lineas_y_articulo_nuevo():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 10, 2000)
    antes = saldos(cliente)
    documento = comprar(cliente, [
        linea(harina, 5, 12500),
        {"tipo": "nuevo", "nombre": "Crema", "unidad": "l", "categoria": "Lácteos",
         "cantidad": 3, "precio": 42000},
    ])

    assert anular(cliente, documento).status_code == 200
    assert saldos(cliente) == antes
    assert (recargar(harina).stock, recargar(harina).precio_unitario) == (10, pytest.approx(2000))
    crema = Inventario.query.filter_by(nombre="Crema").one()
    assert crema.stock == 0      # el artículo queda (con su historial), sin stock


def test_si_no_hay_stock_suficiente_queda_en_cero_y_avisa():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 2, 1000)
    documento = comprar(cliente, [linea(harina, 5, 50000)])
    item = recargar(harina)
    item.stock = 3   # se gastó parte antes de anular
    db.session.commit()

    respuesta = anular(cliente, documento)

    assert respuesta.status_code == 200
    assert "solo quedaban 3 kg de los 5 comprados" in respuesta.get_json()["avisos"][0]
    item = recargar(harina)
    assert (item.stock, item.precio_unitario) == (0, 1000)   # precio de antes de la compra


def test_si_el_precio_deshecho_no_es_valido_restaura_el_anterior():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 5, 100)
    documento = comprar(cliente, [linea(harina, 5, 5000)])   # 10 a 550
    item = recargar(harina)
    item.precio_unitario = 100   # el promedio daría negativo
    db.session.commit()

    assert anular(cliente, documento).status_code == 200
    item = recargar(harina)
    assert (item.stock, item.precio_unitario) == (5, 100)
    auditoria = Auditoria.query.filter_by(entidad="compra", accion="anular").one()
    assert auditoria.valores_nuevos["lineas"][0]["precio_restaurado"] == "anterior"


def test_no_se_anula_en_periodo_cerrado_ni_dos_veces_y_exige_motivo():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 10, 2000)
    cerrada = comprar(cliente, [linea(harina, 1, 2000)])
    conteo = iniciar_conteo(cliente)
    guardar(cliente, conteo, harina, cantidad_contada=11)
    assert aplicar(cliente, conteo).status_code == 200

    respuesta = anular(cliente, cerrada)
    assert respuesta.status_code == 400
    assert respuesta.get_json()["mensaje"] == MENSAJE_PERIODO_CERRADO
    html = cliente.get("/inventario/historial?vista=compras").get_data(as_text=True)
    assert "No se puede anular: Ese periodo ya se contó" in html

    abierta = comprar(cliente, [linea(harina, 1, 2000)])
    for motivo in ("", "corto", "x" * 251, None):
        assert anular(cliente, abierta, motivo).status_code == 400
    assert anular(cliente, abierta).status_code == 200
    respuesta = anular(cliente, abierta)
    assert respuesta.status_code == 400
    assert "ya está anulada" in respuesta.get_json()["mensaje"]
    assert cliente.post("/api/compras/9999/anular", json={"motivo": "x" * 20}).status_code == 404


def test_compras_anuladas_no_cuentan_en_el_fondo_ni_en_el_conteo(reloj):
    reloj.fijar(datetime(2026, 11, 3, 9, 0))
    cliente, _ = cliente_con()
    dotar_fondo(cliente, 100000)
    harina = articulo("Harina", 10, 2000)
    conteo = iniciar_conteo(cliente)
    guardar(cliente, conteo, harina, cantidad_contada=10)
    assert aplicar(cliente, conteo).status_code == 200

    vigente = comprar(cliente, [linea(harina, 1, 3000)])
    anulada = comprar(cliente, [linea(harina, 2, 6000)])
    assert anular(cliente, anulada).status_code == 200
    resumen = cliente.get("/api/fondo/resumen").get_json()
    assert resumen["efectivo_actual"] == 97000

    reloj.fijar(datetime(2026, 11, 30, 18, 0))  # corte de la 2.ª quincena
    segundo = iniciar_conteo(cliente)
    guardar(cliente, segundo, harina, cantidad_contada=11)
    assert aplicar(cliente, segundo).status_code == 200
    segundo = db.session.get(ConteoInventario, segundo.id)
    assert float(segundo.compras_periodo) == 3000
    assert vigente.estado == "vigente"

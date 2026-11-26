import io
import json

import pytest

from app import app, db
from hora_negocio import ahora_negocio
from models import (
    AjusteInventario,
    Auditoria,
    ConteoInventario,
    ConteoInventarioLinea,
    Cuenta,
    Inventario,
)

from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


@pytest.fixture(autouse=True)
def almacen_local(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setitem(app.config, "CARPETA_COMPROBANTES_LOCAL", str(tmp_path))


def cliente_con(rol="Administrador"):
    usuario = crear_usuario(rol)
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)
    return cliente, usuario


def articulo(nombre, stock, precio_unitario, unidad="kg", categoria="Insumos", archivado=False):
    item = Inventario(
        nombre=nombre, stock=stock, categoria=categoria, unidad=unidad,
        precio_compra=stock * precio_unitario, precio_unitario=precio_unitario,
        archivado=archivado, activo=not archivado,
    )
    db.session.add(item)
    db.session.commit()
    return item


def ajustar(cliente, item, stock, tipo=None, comentario="", **extra):
    datos = {"stock_nuevo": stock, "categoria": item.categoria, "comentario": comentario}
    if tipo is not None:
        datos["tipo_motivo"] = tipo
    datos.update(extra)
    return cliente.post(f"/api/inventario/{item.id}/ajuste", json=datos)


def iniciar(cliente):
    respuesta = cliente.post("/api/inventario/conteos")
    assert respuesta.status_code == 200, respuesta.get_json()
    return db.session.get(ConteoInventario, respuesta.get_json()["conteo_id"])


def linea_de(conteo, item):
    return ConteoInventarioLinea.query.filter_by(
        conteo_id=conteo.id, inventario_id=item.id
    ).one()


def contar(cliente, conteo, item, cantidad):
    linea = linea_de(conteo, item)
    return cliente.put(
        f"/api/inventario/conteos/{conteo.id}/lineas/{linea.id}",
        json={"cantidad_contada": cantidad},
    )


def aplicar(cliente, conteo, comentario=""):
    respuesta = cliente.post(
        f"/api/inventario/conteos/{conteo.id}/aplicar", json={"comentario": comentario}
    )
    assert respuesta.status_code == 200, respuesta.get_json()
    db.session.expire_all()
    return db.session.get(ConteoInventario, conteo.id)


def stock(item):
    db.session.expire_all()
    return db.session.get(Inventario, item.id).stock


def dotar_fondo(cliente, valor=1_000_000):
    assert cliente.post("/api/fondo/entradas", json={
        "concepto": "Aporte", "categoria": "Aporte de socio",
        "valor": valor, "destino_fondo": "Efectivo",
    }).status_code == 200


def comprar(cliente, item, cantidad, precio):
    respuesta = cliente.post(
        "/api/inventario/compras",
        data={
            "metodo_pago": "Efectivo",
            "lineas": json.dumps([{"tipo": "existente", "inventario_id": item.id,
                                   "cantidad": cantidad, "precio": precio}]),
            "comprobantes": [(io.BytesIO(b"%PDF-1.4\n%%EOF\n"), "f.pdf")],
        },
        content_type="multipart/form-data",
    )
    assert respuesta.status_code == 200, respuesta.get_json()


def venta(usuario, total, estado="confirmada"):
    db.session.add(Cuenta(
        nombre="Mesa", estado=estado, usuario_id=usuario.id,
        fecha_creacion=ahora_negocio(), fecha_cierre=ahora_negocio(),
        metodo_pago="Efectivo", pago_efectivo=total,
        pago_transferencia=0, pago_tarjeta=0,
    ))
    db.session.commit()


# ---------- Ajustes con motivos controlados ----------

@pytest.mark.parametrize("tipo", ["merma_vencimiento", "dano", "consumo_interno"])
def test_subir_stock_con_motivo_no_permitido_da_400(tipo):
    cliente, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)

    respuesta = ajustar(cliente, harina, 12, tipo, "Encontré dos bolsas más")

    assert respuesta.status_code == 400
    assert respuesta.get_json()["mensaje"] == (
        "Para registrar mercancía nueva usa «Nueva compra», con su factura")
    assert stock(harina) == 10
    assert AjusteInventario.query.count() == 0


@pytest.mark.parametrize("tipo", ["correccion_error", "carga_inicial"])
def test_subir_stock_con_correccion_o_carga_exige_comentario(tipo):
    cliente, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)

    for comentario in ("", "corto"):
        respuesta = ajustar(cliente, harina, 12, tipo, comentario)
        assert respuesta.status_code == 400
        assert "mínimo 10" in respuesta.get_json()["mensaje"]
    assert stock(harina) == 10

    respuesta = ajustar(cliente, harina, 12, tipo, "Se registraron 2 kg de menos")
    assert respuesta.status_code == 200, respuesta.get_json()
    assert stock(harina) == 12
    ajuste = AjusteInventario.query.one()
    assert (ajuste.tipo_motivo, ajuste.variacion, ajuste.motivo) == (
        tipo, 2, "Se registraron 2 kg de menos")


@pytest.mark.parametrize(
    "tipo", ["merma_vencimiento", "dano", "consumo_interno", "correccion_error", "carga_inicial"]
)
def test_bajar_stock_con_cualquier_motivo_sin_comentario(tipo):
    cliente, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)

    respuesta = ajustar(cliente, harina, 7.5, tipo)

    assert respuesta.status_code == 200, respuesta.get_json()
    assert stock(harina) == 7.5
    ajuste = AjusteInventario.query.one()
    assert ajuste.tipo_motivo == tipo
    assert ajuste.precio_unitario_anterior == ajuste.precio_unitario_nuevo == 2000


def test_bajar_stock_sin_motivo_da_400():
    cliente, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)
    for tipo in (None, "", "inventado", "anterior"):
        respuesta = ajustar(cliente, harina, 9, tipo)
        assert respuesta.status_code == 400
        assert "motivo" in respuesta.get_json()["mensaje"]


def test_conteo_fisico_no_se_elige_en_el_ajuste_individual():
    cliente, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)

    for nuevo in (8, 12):
        respuesta = ajustar(cliente, harina, nuevo, "conteo_fisico", "Conté la bodega entera")
        assert respuesta.status_code == 400
        assert "Conteo de inventario" in respuesta.get_json()["mensaje"]
    assert stock(harina) == 10

    html = cliente.get("/inventario").get_data(as_text=True)
    modal = html[html.index('id="tipoMotivoAjuste"'):html.index("</select>", html.index('id="tipoMotivoAjuste"'))]
    assert "conteo_fisico" not in modal
    for valor in ("merma_vencimiento", "dano", "consumo_interno", "correccion_error", "carga_inicial"):
        assert f'value="{valor}"' in modal


def test_precio_solo_con_carga_inicial_o_correccion():
    cliente, admin = cliente_con()
    harina = articulo("Harina", 10, 2000)

    respuesta = ajustar(cliente, harina, 10, "merma_vencimiento", "Cambio de proveedor", precio_unitario=2500)
    assert respuesta.status_code == 400
    assert "sale de las compras" in respuesta.get_json()["mensaje"]

    respuesta = ajustar(cliente, harina, 9, "dano", "", precio_unitario=2500)
    assert respuesta.status_code == 400

    respuesta = ajustar(cliente, harina, 10, "correccion_error", "corto", precio_unitario=2500)
    assert respuesta.status_code == 400
    db.session.expire_all()
    assert db.session.get(Inventario, harina.id).precio_unitario == 2000

    respuesta = ajustar(cliente, harina, 10, "correccion_error",
                        "Precio mal digitado en la factura", precio_unitario=2500)
    assert respuesta.status_code == 200, respuesta.get_json()
    db.session.expire_all()
    assert db.session.get(Inventario, harina.id).precio_unitario == 2500
    auditoria = Auditoria.query.filter_by(entidad="inventario", accion="ajustar").one()
    assert auditoria.valores_anteriores["precio_unitario"] == 2000
    assert auditoria.valores_nuevos["precio_unitario"] == 2500
    assert auditoria.motivo == "Corrección de error · Precio mal digitado en la factura"


def test_la_edicion_de_producto_ya_no_cambia_el_precio():
    cliente, _ = cliente_con("SuperAdmin")
    harina = articulo("Harina", 10, 2000)

    respuesta = cliente.patch(f"/api/superadmin/inventario/{harina.id}",
                              json={"nombre": "Harina de trigo", "precio_unitario": 9999})
    assert respuesta.status_code == 400
    assert "sale de las compras" in respuesta.get_json()["mensaje"]
    db.session.expire_all()
    item = db.session.get(Inventario, harina.id)
    assert (item.nombre, item.precio_unitario) == ("Harina", 2000)

    # Sin precio (o con el mismo) la edición sigue funcionando.
    respuesta = cliente.patch(f"/api/superadmin/inventario/{harina.id}",
                              json={"nombre": "Harina de trigo"})
    assert respuesta.status_code == 200
    html = cliente.get("/inventario").get_data(as_text=True)
    assert "editarInventarioPrecio" not in html


def test_compra_registra_el_cambio_de_precio_en_la_auditoria():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 10, 2000)
    comprar(cliente, harina, 10, 30000)

    auditoria = Auditoria.query.filter_by(entidad="compra").one()
    linea = auditoria.valores_nuevos["lineas"][0]
    assert linea["precio_unitario_anterior"] == 2000
    assert linea["precio_unitario_nuevo"] == 2500


def test_ajustes_antiguos_se_muestran_como_otro_anterior():
    cliente, admin = cliente_con()
    harina = articulo("Harina", 10, 2000)
    db.session.add(AjusteInventario(
        inventario_id=harina.id, producto="Harina", variacion=-1, unidad="kg",
        stock_anterior=11, stock_nuevo=10, motivo="Se cayó una bolsa",
        usuario_id=admin.id,
    ))
    db.session.commit()
    assert AjusteInventario.query.one().tipo_motivo == "anterior"
    ajustar(cliente, harina, 9, "merma_vencimiento", "Harina con gorgojo")

    html = cliente.get("/inventario/historial").get_data(as_text=True)
    assert "Otro (anterior)" in html
    assert "Se cayó una bolsa" in html
    assert "Merma o vencimiento" in html
    assert "Comentario" in html and "Harina con gorgojo" in html


# ---------- Conteo ----------

def test_solo_un_borrador_a_la_vez():
    cliente, _ = cliente_con()
    articulo("Harina", 10, 2000)
    articulo("Viejo", 3, 100, archivado=True)

    conteo = iniciar(cliente)
    assert ConteoInventarioLinea.query.filter_by(conteo_id=conteo.id).count() == 1

    respuesta = cliente.post("/api/inventario/conteos")
    assert respuesta.status_code == 409
    assert respuesta.get_json()["conteo_id"] == conteo.id
    assert ConteoInventario.query.count() == 1

    html = cliente.get("/inventario").get_data(as_text=True)
    assert "Continuar conteo (0/1)" in html


def test_guardado_de_lineas_y_progreso():
    cliente, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)
    huevos = articulo("Huevos", 30, 500, unidad="und")
    conteo = iniciar(cliente)

    respuesta = contar(cliente, conteo, harina, 8.25)
    assert respuesta.status_code == 200
    assert respuesta.get_json()["progreso"] == {"contados": 1, "total": 2}
    assert linea_de(conteo, harina).cantidad_contada == 8.25
    assert linea_de(conteo, harina).fecha_conteo is not None

    # Unidades enteras para "und".
    respuesta = contar(cliente, conteo, huevos, 29.5)
    assert respuesta.status_code == 400
    assert contar(cliente, conteo, huevos, 29).status_code == 200
    for valor in (-1, "abc"):
        assert contar(cliente, conteo, harina, valor).status_code == 400

    # Vaciar el campo la deja sin contar.
    respuesta = contar(cliente, conteo, harina, None)
    assert respuesta.get_json()["progreso"] == {"contados": 1, "total": 2}
    db.session.expire_all()
    assert linea_de(conteo, harina).cantidad_contada is None

    # Mientras se cuenta no cambia el stock.
    assert stock(harina) == 10 and stock(huevos) == 30
    estado = cliente.get(f"/api/inventario/conteos/{conteo.id}").get_json()
    assert sorted(l["cantidad_contada"] for l in estado["lineas"] if l["cantidad_contada"]) == [29]

    html = cliente.get(f"/inventario/conteos/{conteo.id}/contar").get_data(as_text=True)
    assert "1 de 2 contados" in html
    assert 'data-stock hidden' in html  # conteo ciego por defecto
    assert "Mostrar stock del sistema" in html
    assert 'step="1"' in html and 'inputmode="numeric"' in html


def test_aplicar_solo_ajusta_lineas_contadas_con_diferencia():
    cliente, admin = cliente_con()
    harina = articulo("Harina", 10, 2000)
    leche = articulo("Leche", 5, 3000, unidad="l")
    azucar = articulo("Azúcar", 4, 1500)
    conteo = iniciar(cliente)
    contar(cliente, conteo, harina, 8)
    contar(cliente, conteo, leche, 5)

    html = cliente.get(f"/inventario/conteos/{conteo.id}/revisar").get_data(as_text=True)
    assert "Sin contar (1)" in html and "Azúcar" in html
    assert "se dejarán igual" in html
    assert "−$4.000" in html

    conteo = aplicar(cliente, conteo, "Contado por Laura")

    assert conteo.estado == "aplicado"
    assert conteo.usuario_aplicacion_id == admin.id
    assert (stock(harina), stock(leche), stock(azucar)) == (8, 5, 4)
    ajuste = AjusteInventario.query.one()
    assert (ajuste.inventario_id, ajuste.tipo_motivo, ajuste.variacion, ajuste.motivo) == (
        harina.id, "conteo_fisico", -2, f"Conteo #{conteo.id}")
    assert linea_de(conteo, harina).diferencia == -2
    assert linea_de(conteo, harina).stock_sistema == 10
    assert linea_de(conteo, leche).diferencia == 0
    assert linea_de(conteo, azucar).stock_sistema is None

    # Ya no se puede volver a aplicar ni editar.
    assert cliente.post(f"/api/inventario/conteos/{conteo.id}/aplicar").status_code == 409
    assert contar(cliente, conteo, harina, 1).status_code == 409


def test_cancelar_no_cambia_nada():
    cliente, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)
    conteo = iniciar(cliente)
    contar(cliente, conteo, harina, 3)

    respuesta = cliente.post(f"/api/inventario/conteos/{conteo.id}/cancelar")

    assert respuesta.status_code == 200
    db.session.expire_all()
    assert db.session.get(ConteoInventario, conteo.id).estado == "cancelado"
    assert stock(harina) == 10
    assert AjusteInventario.query.count() == 0
    # Se puede iniciar otro.
    assert cliente.post("/api/inventario/conteos").status_code == 200


def test_aplicar_sin_contar_nada_da_400():
    cliente, _ = cliente_con()
    articulo("Harina", 10, 2000)
    conteo = iniciar(cliente)
    respuesta = cliente.post(f"/api/inventario/conteos/{conteo.id}/aplicar")
    assert respuesta.status_code == 400
    db.session.expire_all()
    assert db.session.get(ConteoInventario, conteo.id).estado == "borrador"


# ---------- Resumen del periodo ----------

def test_primer_conteo_sin_consumo():
    cliente, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)
    articulo("Leche", 5, 3000, unidad="l")
    conteo = iniciar(cliente)
    contar(cliente, conteo, harina, 8)

    conteo = aplicar(cliente, conteo)

    assert conteo.valor_inicial is None
    assert conteo.consumo is None and conteo.porcentaje_consumo is None
    assert float(conteo.valor_final) == 8 * 2000 + 5 * 3000
    html = cliente.get(f"/inventario/conteos/{conteo.id}").get_data(as_text=True)
    assert "Primer conteo: sirve como punto de partida" in html
    html = cliente.get("/inventario").get_data(as_text=True)
    assert "Último conteo:" in html and "(hoy)" in html


def test_sin_conteos_el_valor_es_estimado():
    cliente, _ = cliente_con()
    articulo("Harina", 10, 2000)
    html = cliente.get("/inventario").get_data(as_text=True)
    assert "Aún no hay conteos: el valor es estimado" in html
    assert "📋 Conteo de inventario" in html


def test_segundo_conteo_con_compras_merma_ventas_y_alza():
    cliente, admin = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 10, 2000)
    leche = articulo("Leche", 5, 3000, unidad="l")

    primero = iniciar(cliente)
    contar(cliente, primero, harina, 8)
    contar(cliente, primero, leche, 5)
    primero = aplicar(cliente, primero)
    assert float(primero.valor_final) == 31000

    # Entre conteos: compra, merma, corrección al alza y ventas.
    comprar(cliente, harina, 10, 25000)            # harina 18 a 41000/18
    assert ajustar(cliente, leche, 4, "merma_vencimiento", "Leche vencida").status_code == 200
    assert ajustar(cliente, leche, 6, "correccion_error",
                   "Faltaba registrar 2 litros").status_code == 200
    venta(admin, 50000)
    venta(admin, 99999, estado="anulada")
    venta(admin, 12345, estado="cancelada")

    segundo = iniciar(cliente)
    contar(cliente, segundo, harina, 12)
    contar(cliente, segundo, leche, 6)
    segundo = aplicar(cliente, segundo)

    assert segundo.periodo_desde == primero.fecha_aplicacion
    assert segundo.periodo_hasta == segundo.fecha_aplicacion
    assert float(segundo.valor_inicial) == 31000
    assert float(segundo.compras_periodo) == 25000
    assert float(segundo.valor_final) == pytest.approx(12 * 41000 / 18 + 6 * 3000, abs=0.01)
    assert float(segundo.consumo) == pytest.approx(31000 + 25000 - (12 * 41000 / 18 + 6 * 3000), abs=0.01)
    assert float(segundo.ventas_periodo) == 50000
    assert float(segundo.porcentaje_consumo) == pytest.approx(21.33, abs=0.01)
    # Ajustes manuales valorados: merma −3.000 y corrección +6.000.
    assert float(segundo.ajustes_periodo) == 3000

    html = cliente.get(f"/inventario/conteos/{segundo.id}").get_data(as_text=True)
    assert "Mermas y vencimientos" in html and "−$3.000" in html
    assert "Correcciones de error" in html and "+$6.000" in html
    assert "Ajustes al alza" in html and "$6.000" in html
    assert "21,3 %" in html

    lista = cliente.get("/inventario/historial?vista=conteos").get_data(as_text=True)
    assert "Punto de partida" in lista
    assert "$10.667" in lista and "$50.000" in lista and "21,3 %" in lista


def test_aviso_de_compra_posterior_a_contar():
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina", 10, 2000)
    leche = articulo("Leche", 5, 3000, unidad="l")
    conteo = iniciar(cliente)
    contar(cliente, conteo, harina, 10)
    comprar(cliente, harina, 5, 10000)
    comprar(cliente, leche, 1, 3000)  # sin contar todavía: no avisa
    contar(cliente, conteo, leche, 6)

    html = cliente.get(f"/inventario/conteos/{conteo.id}/revisar").get_data(as_text=True)

    assert ("Ojo: se registró una compra de Harina después de contarla; "
            "revisa la cantidad") in html
    assert "compra de Leche" not in html
    # No se resuelve solo: la diferencia sigue a la vista.
    assert "−5" in html


@pytest.mark.parametrize("rol", ["Cajero", "Consulta"])
def test_cajero_y_consulta_no_acceden(rol):
    admin, _ = cliente_con()
    harina = articulo("Harina", 10, 2000)
    conteo = iniciar(admin)
    linea = linea_de(conteo, harina)
    cliente, _ = cliente_con(rol)

    peticiones = [
        cliente.post("/api/inventario/conteos"),
        cliente.get(f"/api/inventario/conteos/{conteo.id}"),
        cliente.put(f"/api/inventario/conteos/{conteo.id}/lineas/{linea.id}",
                    json={"cantidad_contada": 1}),
        cliente.post(f"/api/inventario/conteos/{conteo.id}/aplicar"),
        cliente.post(f"/api/inventario/conteos/{conteo.id}/cancelar"),
        cliente.post(f"/api/inventario/{harina.id}/ajuste",
                     json={"stock_nuevo": 1, "tipo_motivo": "dano"}),
    ]
    assert [r.status_code for r in peticiones] == [403] * len(peticiones)
    for ruta in (f"/inventario/conteos/{conteo.id}/contar",
                 f"/inventario/conteos/{conteo.id}/revisar",
                 f"/inventario/conteos/{conteo.id}",
                 "/inventario/historial?vista=conteos",
                 "/inventario/conteo"):
        respuesta = cliente.get(ruta)
        assert respuesta.status_code == 302
        assert respuesta.headers["Location"].endswith("/dashboard")
    db.session.expire_all()
    assert linea_de(conteo, harina).cantidad_contada is None
    assert db.session.get(ConteoInventario, conteo.id).estado == "borrador"

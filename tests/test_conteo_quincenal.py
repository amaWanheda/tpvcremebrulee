"""Calendario quincenal fijo del conteo y orden compras → conteo."""

import io
import json
from datetime import date, datetime

import pytest
from sqlalchemy.exc import IntegrityError

from app import MENSAJE_CASILLA_COMPRAS, app, db
from calendario_conteo import (
    apertura,
    fecha_corte,
    nombre_quincena,
    quincena_de,
    quincena_mas_cercana,
    siguiente_quincena,
    ultimo_dia_del_mes,
)
from models import Auditoria, CompraDocumento, ConteoInventario, ConteoInventarioLinea, Inventario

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


def articulo(nombre, stock=10, precio=2000, unidad="kg"):
    item = Inventario(nombre=nombre, stock=stock, categoria="Insumos", unidad=unidad,
                      precio_compra=stock * precio, precio_unitario=precio)
    db.session.add(item)
    db.session.commit()
    return item


def iniciar(cliente, **datos):
    return cliente.post("/api/inventario/conteos", json=datos)


def conteo_de(respuesta):
    assert respuesta.status_code == 200, respuesta.get_json()
    return db.session.get(ConteoInventario, respuesta.get_json()["conteo_id"])


def contar(cliente, conteo, item, cantidad):
    linea = ConteoInventarioLinea.query.filter_by(conteo_id=conteo.id, inventario_id=item.id).one()
    return cliente.put(f"/api/inventario/conteos/{conteo.id}/lineas/{linea.id}",
                       json={"cantidad_contada": cantidad})


def aplicar(cliente, conteo, **datos):
    datos.setdefault("compras_comprobadas", True)
    return cliente.post(f"/api/inventario/conteos/{conteo.id}/aplicar", json=datos)


def conteo_completo(cliente, item, cantidad=None):
    conteo = conteo_de(iniciar(cliente))
    contar(cliente, conteo, item, item.stock if cantidad is None else cantidad)
    respuesta = aplicar(cliente, conteo)
    assert respuesta.status_code == 200, respuesta.get_json()
    db.session.expire_all()
    return db.session.get(ConteoInventario, conteo.id)


def dotar_fondo(cliente, valor=1_000_000):
    assert cliente.post("/api/fondo/entradas", json={
        "concepto": "Aporte", "categoria": "Aporte de socio",
        "valor": valor, "destino_fondo": "Efectivo",
    }).status_code == 200


def comprar(cliente, item, fecha=None, precio=10000):
    datos = {
        "metodo_pago": "Efectivo",
        "lineas": json.dumps([{"tipo": "existente", "inventario_id": item.id,
                               "cantidad": 1, "precio": precio}]),
        "comprobantes": [(io.BytesIO(b"%PDF-1.4\n%%EOF\n"), "f.pdf")],
    }
    if fecha is not None:
        datos["fecha"] = fecha
    return cliente.post("/api/inventario/compras", data=datos, content_type="multipart/form-data")


def html_inventario(cliente):
    return cliente.get("/inventario").get_data(as_text=True)


# ---------- Calendario ----------

@pytest.mark.parametrize(("anio", "mes", "ultimo"), [
    (2026, 2, 28), (2028, 2, 29), (2100, 2, 28), (2000, 2, 29),
    (2026, 4, 30), (2026, 11, 30), (2026, 1, 31), (2026, 12, 31),
])
def test_ultimo_dia_del_mes(anio, mes, ultimo):
    assert ultimo_dia_del_mes(anio, mes) == ultimo
    assert fecha_corte(anio, mes, 2) == date(anio, mes, ultimo)
    assert fecha_corte(anio, mes, 1) == date(anio, mes, 15)


def test_quincenas_y_aperturas():
    assert quincena_de(date(2026, 11, 15)) == (2026, 11, 1)
    assert quincena_de(date(2026, 11, 16)) == (2026, 11, 2)
    assert siguiente_quincena(2026, 11, 2) == (2026, 12, 1)
    assert siguiente_quincena(2026, 12, 2) == (2027, 1, 1)
    assert apertura(2026, 11, 1) == date(2026, 11, 14)
    assert apertura(2026, 11, 2) == date(2026, 11, 29)
    assert apertura(2028, 2, 2) == date(2028, 2, 28)
    assert apertura(2026, 2, 2) == date(2026, 2, 27)
    assert nombre_quincena(2026, 11, 2) == "2.ª quincena de noviembre 2026"
    assert nombre_quincena(2026, 11, 1, con_anio=False) == "1.ª quincena de noviembre"
    # Conteos anteriores al calendario: el corte más cercano.
    assert quincena_mas_cercana(date(2026, 11, 3)) == (2026, 10, 2)
    assert quincena_mas_cercana(date(2026, 11, 14)) == (2026, 11, 1)
    assert quincena_mas_cercana(date(2026, 11, 26)) == (2026, 11, 2)


# ---------- Iniciar: ventana, conteo inicial y forzado ----------

def test_conteo_inicial_cualquier_dia_para_la_quincena_en_curso(reloj):
    reloj.fijar(datetime(2026, 11, 3, 9, 0))
    cliente, _ = cliente_con()
    harina = articulo("Harina")
    assert 'data-inicial' in html_inventario(cliente)

    inicial = conteo_completo(cliente, harina)

    assert (inicial.anio, inicial.mes, inicial.quincena, inicial.inicial) == (2026, 11, 1, True)


def test_no_se_inicia_antes_de_la_ventana(reloj):
    reloj.fijar(datetime(2026, 10, 20, 9, 0))  # inicial: 2.ª de octubre
    cliente, _ = cliente_con()
    harina = articulo("Harina")
    conteo_completo(cliente, harina)

    reloj.fijar(datetime(2026, 11, 13, 23, 59))
    respuesta = iniciar(cliente)
    assert respuesta.status_code == 400
    assert respuesta.get_json()["mensaje"] == (
        "Aún no toca: el conteo de la 1.ª quincena de noviembre 2026 se puede iniciar desde el 14/11/2026")
    assert ConteoInventario.query.count() == 1
    html = html_inventario(cliente)
    assert "disabled data-conteo-proximo" in html
    assert "📋 Próximo conteo: 15/11/2026 (en 2 días)" in html
    assert "Adelantar conteo" not in html  # el Administrador no puede forzar

    # El Administrador tampoco puede forzarlo por la API.
    respuesta = iniciar(cliente, forzar=True, comentario="Cerramos por vacaciones la semana que viene")
    assert respuesta.status_code == 403
    assert ConteoInventario.query.count() == 1

    # Desde 1 día antes del corte, sí.
    reloj.fijar(datetime(2026, 11, 14, 0, 0))
    conteo = conteo_de(iniciar(cliente))
    assert (conteo.anio, conteo.mes, conteo.quincena) == (2026, 11, 1)


def test_superadmin_puede_adelantarlo_con_comentario(reloj):
    reloj.fijar(datetime(2026, 10, 20, 9, 0))  # inicial: 2.ª de octubre
    cliente, _ = cliente_con("SuperAdmin")
    harina = articulo("Harina")
    conteo_completo(cliente, harina)

    reloj.fijar(datetime(2026, 11, 8, 10, 0))
    html = html_inventario(cliente)
    assert "Adelantar conteo…" in html and 'id="modalConteoForzado"' in html
    assert iniciar(cliente).status_code == 400
    for comentario in (None, "", "corto", "x" * 251):
        assert iniciar(cliente, forzar=True, comentario=comentario).status_code == 400
    assert ConteoInventario.query.count() == 1

    conteo = conteo_de(iniciar(cliente, forzar=True, comentario="Cerramos por vacaciones del 12 al 20"))

    assert (conteo.anio, conteo.mes, conteo.quincena) == (2026, 11, 1)
    auditoria = Auditoria.query.filter_by(entidad="conteo_inventario", accion="iniciar",
                                          entidad_id=str(conteo.id)).one()
    assert auditoria.motivo == "Cerramos por vacaciones del 12 al 20"
    assert auditoria.valores_nuevos["fuera_de_fecha"] is True
    assert auditoria.valores_nuevos["quincena"] == "1.ª quincena de noviembre 2026"


def test_con_retraso_siempre_la_quincena_pendiente_mas_antigua(reloj):
    reloj.fijar(datetime(2026, 10, 5, 9, 0))
    cliente, _ = cliente_con()
    harina = articulo("Harina")
    conteo_completo(cliente, harina)  # 1.ª de octubre

    reloj.fijar(datetime(2026, 11, 26, 9, 0))
    segundo = conteo_completo(cliente, harina)
    tercero = conteo_completo(cliente, harina)

    assert (segundo.anio, segundo.mes, segundo.quincena) == (2026, 10, 2)
    assert (tercero.anio, tercero.mes, tercero.quincena) == (2026, 11, 1)
    # Con la 1.ª de noviembre contada, la siguiente (corte 30/11) aún no toca.
    respuesta = iniciar(cliente)
    assert respuesta.status_code == 400
    assert "2.ª quincena de noviembre 2026 se puede iniciar desde el 29/11/2026" in respuesta.get_json()["mensaje"]


# ---------- Una quincena, un conteo aplicado ----------

def test_el_indice_impide_dos_conteos_aplicados_de_la_misma_quincena():
    usuario = crear_usuario("Administrador")

    def conteo(estado):
        db.session.add(ConteoInventario(estado=estado, usuario_inicio_id=usuario.id,
                                        anio=2026, mes=11, quincena=1))
        db.session.commit()

    conteo("aplicado")
    conteo("cancelado")
    conteo("cancelado")
    conteo("borrador")
    with pytest.raises(IntegrityError):
        conteo("aplicado")
    db.session.rollback()
    assert ConteoInventario.query.filter_by(estado="aplicado").count() == 1


def test_aplicar_en_una_quincena_ya_aplicada_da_409(reloj):
    reloj.fijar(datetime(2026, 10, 20, 9, 0))  # inicial: 2.ª de octubre
    cliente, usuario = cliente_con()
    harina = articulo("Harina")
    conteo_completo(cliente, harina)
    reloj.fijar(datetime(2026, 11, 14, 9, 0))
    borrador = conteo_de(iniciar(cliente))
    contar(cliente, borrador, harina, 9)
    # Queda aplicado (por fuera, con fecha antigua) otro de la 1.ª de noviembre.
    db.session.add(ConteoInventario(estado="aplicado", usuario_inicio_id=usuario.id,
                                    fecha_aplicacion=datetime(2026, 10, 1, 9, 0),
                                    anio=2026, mes=11, quincena=1))
    db.session.commit()

    respuesta = aplicar(cliente, borrador)

    assert respuesta.status_code == 409
    assert "Ya hay un conteo aplicado de la 1.ª quincena de noviembre 2026" in respuesta.get_json()["mensaje"]
    db.session.expire_all()
    assert db.session.get(ConteoInventario, borrador.id).estado == "borrador"
    assert db.session.get(Inventario, harina.id).stock == 10


# ---------- Casilla de las compras ----------

def test_no_se_aplica_sin_marcar_la_casilla(reloj):
    reloj.fijar(datetime(2026, 11, 3, 9, 0))
    cliente, _ = cliente_con()
    harina = articulo("Harina")
    conteo = conteo_de(iniciar(cliente))
    contar(cliente, conteo, harina, 8)

    html = cliente.get(f"/inventario/conteos/{conteo.id}/revisar").get_data(as_text=True)
    assert "He comprobado que todas las compras de esta quincena están registradas" in html
    assert 'id="conteoComprasComprobadas" required' in html
    assert 'id="conteoAplicar" disabled' in html

    for valor in (None, False, "true", 1):
        datos = {} if valor is None else {"compras_comprobadas": valor}
        respuesta = cliente.post(f"/api/inventario/conteos/{conteo.id}/aplicar", json=datos)
        assert respuesta.status_code == 400
        assert respuesta.get_json()["mensaje"] == MENSAJE_CASILLA_COMPRAS
    db.session.expire_all()
    assert db.session.get(ConteoInventario, conteo.id).estado == "borrador"
    assert db.session.get(Inventario, harina.id).stock == 10

    assert aplicar(cliente, conteo).status_code == 200
    auditoria = Auditoria.query.filter_by(entidad="conteo_inventario", accion="aplicar").one()
    assert auditoria.valores_nuevos["compras_comprobadas"] is True


# ---------- Fecha de las compras ----------

def test_compra_con_fecha_futura_o_anterior_al_ultimo_conteo_da_400(reloj):
    reloj.fijar(datetime(2026, 11, 15, 18, 0))
    cliente, _ = cliente_con()
    dotar_fondo(cliente)
    harina = articulo("Harina")
    conteo_completo(cliente, harina)

    reloj.fijar(datetime(2026, 11, 17, 10, 0))
    respuesta = comprar(cliente, harina, "2026-11-18")
    assert respuesta.status_code == 400
    assert "futura" in respuesta.get_json()["mensaje"]
    respuesta = comprar(cliente, harina, "2026-11-14")
    assert respuesta.status_code == 400
    assert respuesta.get_json()["mensaje"] == (
        "Ese periodo ya se contó el 15/11; registra la compra con fecha posterior")
    assert CompraDocumento.query.count() == 0

    # El mismo día del conteo vale, pero entra en el periodo siguiente.
    assert comprar(cliente, harina, "2026-11-15").status_code == 200
    ultimo = ConteoInventario.query.filter_by(estado="aplicado").one()
    assert CompraDocumento.query.one().fecha >= ultimo.fecha_aplicacion

    configuracion = cliente.get("/inventario").get_data(as_text=True)
    assert '"fecha_minima": "2026-11-15"' in configuracion


def test_compra_con_fecha_pasada_valida_descuenta_del_fondo_con_esa_fecha(reloj):
    reloj.fijar(datetime(2026, 11, 3, 9, 0))
    cliente, _ = cliente_con()
    dotar_fondo(cliente, 100000)
    harina = articulo("Harina")
    conteo_completo(cliente, harina)

    reloj.fijar(datetime(2026, 11, 6, 8, 0))
    assert comprar(cliente, harina, "2026-11-05", precio=30000).status_code == 200

    documento = CompraDocumento.query.one()
    assert documento.fecha.date() == date(2026, 11, 5)
    assert cliente.get("/api/fondo/resumen").get_json()["efectivo_actual"] == 70000
    def compras_del_dia(dia):
        return cliente.get(
            f"/api/fondo/movimientos?tipo=Compra+de+inventario&periodo=personalizado&desde={dia}&hasta={dia}"
        ).get_json()["movimientos"]
    assert [m["salida"] for m in compras_del_dia("2026-11-05")] == [30000]
    assert compras_del_dia("2026-11-06") == []


def test_aviso_en_el_formulario_si_el_articulo_ya_se_conto(reloj):
    reloj.fijar(datetime(2026, 11, 3, 9, 0))
    cliente, _ = cliente_con()
    harina = articulo("Harina")
    leche = articulo("Leche", unidad="l")
    conteo = conteo_de(iniciar(cliente))
    contar(cliente, conteo, harina, 8)

    html = html_inventario(cliente)

    configuracion = json.loads(html.split("window.CONFIG_COMPRA = ", 1)[1].split(";</script>", 1)[0])
    assert configuracion["contados_en_conteo"] == [harina.id]
    assert leche.id not in configuracion["contados_en_conteo"]
    assert ("Hay un conteo en curso y este artículo ya se contó; si esta mercancía ya estaba "
            "en la bodega al contarla, revisa su cantidad en el conteo") in html


# ---------- Recordatorio ----------

@pytest.mark.parametrize(("dia", "proximo", "toca", "atrasado", "punto"), [
    (date(2026, 11, 10), "Próximo conteo: 15/11/2026 (en 5 días)", False, None, False),
    (date(2026, 11, 14), "Próximo conteo: 15/11/2026 (mañana)", False, None, True),
    (date(2026, 11, 15), "Próximo conteo: 15/11/2026 (hoy)", True, None, True),
    (date(2026, 11, 18), "Conteo pendiente desde el 15/11/2026", True, None, True),
    (date(2026, 11, 19), "Conteo pendiente desde el 15/11/2026", True, "Conteo atrasado 4 días", True),
])
def test_textos_del_recordatorio_segun_el_dia(reloj, dia, proximo, toca, atrasado, punto):
    reloj.fijar(datetime(2026, 10, 20, 9, 0))  # inicial: 2.ª de octubre
    cliente, _ = cliente_con()
    harina = articulo("Harina")
    conteo_completo(cliente, harina)

    reloj.fijar(datetime.combine(dia, datetime.min.time()).replace(hour=10))
    html = html_inventario(cliente)

    assert proximo in html
    texto_toca = ("Toca el conteo de la 1.ª quincena de noviembre: comprueba que todas las "
                  "compras de la quincena están registradas y después cuenta.")
    assert (texto_toca in html) is toca
    if toca:
        assert ("alert-danger conteo-recordatorio" if atrasado else "alert-warning conteo-recordatorio") in html
    assert ("Conteo atrasado" in html) is bool(atrasado)
    if atrasado:
        assert atrasado in html
    # Punto en «Inventario» (menú lateral) y en el ☰ de la barra superior.
    assert html.count("data-punto-conteo") == (2 if punto else 0)
    assert ("punto-conteo-menu es-atrasado" in html) is bool(atrasado)
    # En otras páginas también.
    otra = cliente.get("/fondo").get_data(as_text=True)
    assert otra.count("data-punto-conteo") == (2 if punto else 0)
    # Y desaparece al aplicar el conteo de esa quincena.
    if punto:
        conteo_completo(cliente, harina)
        assert "data-punto-conteo" not in html_inventario(cliente)


def test_el_cajero_no_ve_el_punto(reloj):
    reloj.fijar(datetime(2026, 10, 20, 9, 0))  # inicial: 2.ª de octubre
    admin, _ = cliente_con()
    conteo_completo(admin, articulo("Harina"))
    reloj.fijar(datetime(2026, 11, 20, 9, 0))
    assert "data-punto-conteo" in html_inventario(admin)
    cajero, _ = cliente_con("Cajero")
    assert "data-punto-conteo" not in cajero.get("/dashboard").get_data(as_text=True)


def test_la_quincena_se_ve_en_resumen_detalle_y_lista(reloj):
    reloj.fijar(datetime(2026, 11, 20, 9, 0))
    cliente, _ = cliente_con()
    harina = articulo("Harina")
    conteo = conteo_de(iniciar(cliente))
    contar(cliente, conteo, harina, 9)
    for ruta in (f"/inventario/conteos/{conteo.id}/contar", f"/inventario/conteos/{conteo.id}/revisar"):
        assert "2.ª quincena de noviembre 2026" in cliente.get(ruta).get_data(as_text=True)
    assert aplicar(cliente, conteo).status_code == 200

    detalle = cliente.get(f"/inventario/conteos/{conteo.id}").get_data(as_text=True)
    assert "<dt>Quincena</dt>" in detalle and "2.ª quincena de noviembre 2026" in detalle
    lista = cliente.get("/inventario/historial?vista=conteos").get_data(as_text=True)
    assert lista.count("2.ª quincena de noviembre 2026") >= 2  # tabla y tarjetas


def test_conteo_aplicado_antes_del_calendario_deduce_su_quincena(reloj):
    reloj.fijar(datetime(2026, 11, 20, 9, 0))
    cliente, usuario = cliente_con()
    articulo("Harina")
    db.session.add(ConteoInventario(estado="aplicado", usuario_inicio_id=usuario.id,
                                    fecha_aplicacion=datetime(2026, 11, 3, 18, 0), inicial=True))
    db.session.commit()
    # 3/11 → 2.ª de octubre; la pendiente es la 1.ª de noviembre (corte 15/11, ya pasado).
    html = html_inventario(cliente)
    assert "Conteo atrasado 5 días" in html
    conteo = conteo_de(iniciar(cliente))
    assert (conteo.anio, conteo.mes, conteo.quincena) == (2026, 11, 1)

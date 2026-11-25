"""Auditoría e Historial de inventario: presentación en tarjetas y tabla."""

import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app import app, db
from hora_negocio import ahora_negocio
from models import AjusteInventario, Compra, Inventario
from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


NODE = shutil.which("node")
RAIZ = Path(__file__).resolve().parent.parent
AUDITORIA = RAIZ / "templates" / "auditoria.html"
requiere_node = pytest.mark.skipif(NODE is None, reason="Node.js no está instalado")

FUNCIONES = (
    "VERBOS_AUDITORIA", "ENTIDADES_AUDITORIA", "ETIQUETAS_CAMPO_AUDITORIA",
    "CAMPOS_DINERO_AUDITORIA", "FECHA_ISO_AUDITORIA",
    "formatoPesosAuditoria", "fechaLocalAuditoria", "fechaCompletaAuditoria",
    "fechaRelativaAuditoria", "etiquetaCampoAuditoria", "esDineroAuditoria",
    "formatearValorAuditoria", "mismoValorAuditoria", "cambiosAuditoria",
    "fraseAuditoria",
)


def fuente(nombre):
    codigo = AUDITORIA.read_text(encoding="utf-8")
    encontrada = re.search(
        rf"^function {nombre}\(.*?^\}}\r?$"
        rf"|^const {nombre} = \{{.*?^\}};\r?$"
        rf"|^const {nombre} =\s*\n\s*/.*?/;\r?$",
        codigo,
        re.S | re.M,
    )
    assert encontrada, nombre
    return encontrada.group(0)


def ejecutar(expresion, datos=None):
    script = "\n".join(
        [fuente(nombre) for nombre in FUNCIONES]
        + ["const datos = " + json.dumps(datos) + ";",
           "process.stdout.write(JSON.stringify(" + expresion + "));"]
    )
    salida = subprocess.run([NODE, "-"], input=script, capture_output=True,
                            text=True, encoding="utf-8", timeout=30, check=True)
    # Intl usa espacios duros ("$ 100", "p. m."): se comparan como espacios.
    return json.loads(salida.stdout.replace(" ", " ").replace(" ", " "))


# ---------- Auditoría (JS) ----------

@requiere_node
@pytest.mark.parametrize(("registro", "frase"), [
    ({"entidad": "producto", "entidad_id": "12", "accion": "editar"}, "Editó producto #12"),
    ({"entidad": "cuenta", "entidad_id": "45", "accion": "anular_cobro"}, "Anuló cuenta #45"),
    ({"entidad": "usuario", "entidad_id": "3", "accion": "crear"}, "Creó usuario #3"),
    ({"entidad": "cuenta", "entidad_id": "8", "accion": "corregir_medios_pago"},
     "Corrigió el pago de cuenta #8"),
    ({"entidad": "inventario", "entidad_id": "5", "accion": "ajustar"},
     "Ajustó artículo de inventario #5"),
    ({"entidad": "usuario", "entidad_id": "2", "accion": "restablecer_password"},
     "Cambió la contraseña de usuario #2"),
    ({"entidad": "caja", "entidad_id": "9", "accion": "reabrir_turno"}, "Reabrir turno caja #9"),
])
def test_frase_en_lenguaje_natural(registro, frase):
    assert ejecutar("fraseAuditoria(datos)", registro) == frase


@requiere_node
def test_solo_campos_que_cambiaron_con_importes_y_fechas():
    anteriores = {"estado": "confirmada", "nombre": "Mesa 4", "total": 25000,
                  "pago_efectivo": 25000, "activo": True}
    nuevos = {"estado": "anulada", "fecha_anulacion": "2026-11-24T13:35:00",
              "pago_efectivo": 25000, "activo": False}
    cambios = ejecutar("cambiosAuditoria(datos.a, datos.n)", {"a": anteriores, "n": nuevos})
    assert [(c["etiqueta"], c["antes"], c["despues"], c["tipo"]) for c in cambios] == [
        ("Estado", "confirmada", "anulada", "cambio"),
        ("Fecha de anulación", None, "24/11/2026, 01:35 p. m.", "nuevo"),
        ("Activo", "Sí", "No", "cambio"),
    ]


@requiere_node
def test_correccion_de_medios_de_pago_en_pesos():
    cambios = ejecutar("cambiosAuditoria(datos.a, datos.n)", {
        "a": {"pago_efectivo": 30000, "pago_tarjeta": 0, "metodo_pago": "Efectivo",
              "efectivo_recibido": 50000, "cambio_devuelto": 20000},
        "n": {"pago_efectivo": 0, "pago_tarjeta": 30000, "metodo_pago": "Tarjeta",
              "efectivo_recibido": 0, "cambio_devuelto": 0},
    })
    assert [(c["etiqueta"], c["antes"], c["despues"]) for c in cambios] == [
        ("Pago en efectivo", "$ 30.000", "$ 0"),
        ("Pago con tarjeta", "$ 0", "$ 30.000"),
        ("Método de pago", "Efectivo", "Tarjeta"),
        ("Efectivo recibido", "$ 50.000", "$ 0"),
        ("Cambio devuelto", "$ 20.000", "$ 0"),
    ]


@requiere_node
def test_desglose_de_efectivo_legible():
    texto = ejecutar("formatearValorAuditoria('desglose_efectivo', datos)",
                     {"50000": 1, "100000": 4, "1000": 0, "500": 3})
    assert texto == "4 × $ 100.000, 1 × $ 50.000, 3 × $ 500 (total $ 451.500)"


@requiere_node
def test_objeto_generico_sin_json_crudo():
    texto = ejecutar("formatearValorAuditoria('pagos', datos)",
                     {"pago_efectivo": 1000, "metodo_pago": "Mixto"})
    assert texto == "Pago en efectivo: $ 1.000 · Método de pago: Mixto"
    assert "{" not in texto


@requiere_node
def test_crear_y_eliminar_muestran_todo_lo_registrado():
    creado = ejecutar("cambiosAuditoria(null, datos)", {"nombre": "Ana", "rol": "Cajero"})
    assert [(c["etiqueta"], c["antes"], c["despues"]) for c in creado] == [
        ("Nombre", None, "Ana"), ("Rol", None, "Cajero")]
    eliminado = ejecutar("cambiosAuditoria(datos, null)", {"nombre": "Ana"})
    assert [(c["etiqueta"], c["antes"], c["despues"]) for c in eliminado] == [("Nombre", "Ana", None)]
    assert ejecutar("cambiosAuditoria(null, null)") == []


@requiere_node
@pytest.mark.parametrize(("fecha", "esperado"), [
    ("2026-11-24T13:34:40", "hace un momento"),
    ("2026-11-24T13:10:00", "hace 25 min"),
    ("2026-11-24T08:00:00", "hace 5 h"),
    ("2026-11-23T23:59:00", "23 nov 2026"),
    ("2025-01-05T10:00:00", "5 ene 2025"),
])
def test_fecha_relativa_hoy_o_corta_en_espanol(fecha, esperado):
    resultado = ejecutar(
        "fechaRelativaAuditoria(datos, new Date(2026, 10, 24, 13, 35, 0))", fecha)
    assert resultado == esperado


@requiere_node
def test_fecha_completa_en_espanol_sin_cambiar_la_hora():
    assert ejecutar("fechaCompletaAuditoria(datos)", "2026-11-24T13:35:00.123456") == \
        "24/11/2026, 01:35 p. m."


def test_no_quedan_fechas_sin_idioma_en_el_proyecto():
    sin_idioma = re.compile(r"\.toLocale(?:Date|Time)?String\(\s*\)")
    archivos = list((RAIZ / "templates").glob("*.html")) + list((RAIZ / "static" / "js").glob("*.js"))
    culpables = [str(a.name) for a in archivos if sin_idioma.search(a.read_text(encoding="utf-8"))]
    assert culpables == []


# ---------- Historial de inventario (servidor) ----------

def sembrar_historial():
    admin = crear_usuario("Administrador")
    harina = Inventario(nombre="Harina", stock=7, categoria="Insumos", unidad="kg",
                        precio_compra=0, precio_unitario=3000)
    db.session.add(harina)
    db.session.flush()
    ahora = ahora_negocio()
    db.session.add_all([
        Compra(producto="Harina", cantidad=5, unidad="kg", precio=15000,
               usuario_id=admin.id, fecha=ahora - timedelta(minutes=3)),
        AjusteInventario(inventario_id=harina.id, producto="Harina", variacion=-2.5,
                         unidad="kg", stock_anterior=9.5, stock_nuevo=7,
                         motivo="Merma por humedad en la bodega", usuario_id=admin.id,
                         fecha=ahora - timedelta(minutes=2)),
        AjusteInventario(inventario_id=harina.id, producto="Harina", variacion=0,
                         unidad="kg", stock_anterior=7, stock_nuevo=7,
                         precio_unitario_anterior=3000, precio_unitario_nuevo=3200,
                         motivo="Nuevo proveedor", usuario_id=admin.id,
                         fecha=ahora - timedelta(minutes=1)),
    ])
    db.session.commit()
    cliente = app.test_client()
    iniciar_sesion(cliente, admin)
    return cliente


def bloque(html, inicio, fin):
    a = html.index(inicio)
    return html[a:html.index(fin, a)]


def test_historial_tarjetas_y_tabla_con_los_mismos_movimientos():
    html = sembrar_historial().get("/inventario/historial").get_data(as_text=True)
    tarjetas = bloque(html, '<ul class="registros-tarjetas', "</ul>")
    tabla = bloque(html, "<table", "</table>")

    assert tarjetas.count('class="registro-tarjeta"') == 3
    assert tabla.count('class="registros-fila-detalle"') == 3
    for vista in (tarjetas, tabla):
        assert re.search(r"registro-variacion-sube\">\+5 kg<", vista)
        assert re.search(r"registro-variacion-baja\">−2,5 kg<", vista)
        assert "registro-variacion-neutra" in vista
        assert "↑ Compra" in vista and "↓ Ajuste" in vista and "↔ Cambio de precio" in vista
        assert "Merma por humedad en la bodega" in vista
        assert re.search(r"<del>9,5 kg</del>\s*→ <strong>7 kg</strong>", vista)
        assert "$3.000 COP" in vista and "$3.200 COP" in vista

    cabeceras = re.findall(r"<th(?:\s[^>]*)?>\s*([^<]*?)\s*<", bloque(tabla, "<thead>", "</thead>"))
    assert cabeceras[:5] == ["Fecha", "Usuario", "Tipo", "Producto", "Variación"]


def test_historial_detalle_solo_con_valores():
    html = sembrar_historial().get("/inventario/historial").get_data(as_text=True)
    tarjetas = bloque(html, '<ul class="registros-tarjetas', "</ul>")
    compra = tarjetas.split('class="registro-tarjeta"')[3]  # la más antigua: la compra
    assert "↑ Compra" in compra
    assert "<dt>Stock</dt>" not in compra
    assert "<dt>Precio unitario</dt>" not in compra
    assert "<dt>Motivo</dt>" in compra  # "Compra registrada"


def test_historial_filtros_activos_y_paginacion_compacta():
    cliente = sembrar_historial()
    db.session.add_all([
        Compra(producto=f"Azúcar {i}", cantidad=1, unidad="kg", precio=100)
        for i in range(25)
    ])
    db.session.commit()

    html = cliente.get("/inventario/historial?pagina=2").get_data(as_text=True)
    compacta = bloque(html, '<nav class="mt-4 paginacion-compacta"', "</nav>")
    assert "2 de 3" in compacta and "‹ Anterior" in compacta and "Siguiente ›" in compacta
    boton = bloque(html, "data-alternar-filtros", "</button>")
    assert "badge" not in boton

    html = cliente.get(
        "/inventario/historial?categoria=Insumos&movimiento=disminucion"
    ).get_data(as_text=True)
    boton = bloque(html, "data-alternar-filtros", "</button>")
    assert re.search(r'badge bg-dark ms-1">2<', boton)

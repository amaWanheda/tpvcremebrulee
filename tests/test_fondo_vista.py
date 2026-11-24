"""Página Fondo del negocio (templates/fondo.html): presentación del historial,
paginación y formularios en modales."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app import app
from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


NODE = shutil.which("node")
PLANTILLA = Path(__file__).resolve().parent.parent / "templates" / "fondo.html"
requiere_node = pytest.mark.skipif(NODE is None, reason="Node.js no está instalado")


def fuente(nombre):
    codigo = PLANTILLA.read_text(encoding="utf-8")
    encontrada = re.search(
        rf"^function {nombre}\(.*?^\}}\r?$|^const {nombre} = (?:\{{.*?^\}}|\[.*?\]);\r?$",
        codigo,
        re.S | re.M,
    )
    assert encontrada, nombre
    return encontrada.group(0)


def ejecutar(expresion, datos=None):
    script = "\n".join([
        fuente("formatoDinero"),
        fuente("ETIQUETAS_TIPO_FONDO"),
        fuente("UBICACIONES_FONDO"),
        fuente("describirMovimientoFondo"),
        fuente("paginasVisiblesFondo"),
        "const datos = " + json.dumps(datos) + ";",
        "process.stdout.write(JSON.stringify(" + expresion + "));",
    ])
    salida = subprocess.run([NODE, "-"], input=script, capture_output=True,
                            text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(salida.stdout)


def movimiento(tipo, origen, destino, entrada=0, salida=0, caja=None):
    return {"tipo": tipo, "origen": origen, "destino": destino,
            "entrada": entrada, "salida": salida, "caja": caja}


def normalizar(texto):
    return texto.replace(" ", " ")


@requiere_node
@pytest.mark.parametrize(("datos", "tipo", "sentido", "importe", "ubicacion"), [
    (movimiento("Venta", "Cliente", "Efectivo", entrada=12000, caja=4),
     "Venta", "entra", "+$ 12.000", "Efectivo"),
    (movimiento("Venta", "Cliente", "Banco", entrada=8000),
     "Venta", "entra", "+$ 8.000", "Banco"),
    (movimiento("Entrada manual", "Aporte externo", "Banco", entrada=500000),
     "Entrada", "entra", "+$ 500.000", "Banco"),
    (movimiento("Salida manual", "Efectivo", "Salida del negocio", salida=90000),
     "Salida", "sale", "−$ 90.000", "Efectivo"),
    (movimiento("Gasto de caja", "Efectivo", "Proveedor", salida=3000),
     "Gasto de caja", "sale", "−$ 3.000", "Efectivo"),
    (movimiento("Compra de inventario", "Banco", "Proveedor", salida=45000),
     "Compra de inventario", "sale", "−$ 45.000", "Banco"),
    (movimiento("Compra de inventario", "Sin clasificar", "Proveedor"),
     "Compra de inventario", "neutro", "—", ""),
    (movimiento("Transferencia interna", "Efectivo", "Banco", entrada=20000, salida=20000),
     "Transferencia", "neutro", "⇄ $ 20.000", "Efectivo → Banco"),
    (movimiento("Conciliación", "—", "—"),
     "Conciliación", "neutro", "—", ""),
])
def test_describir_movimiento(datos, tipo, sentido, importe, ubicacion):
    resultado = ejecutar("describirMovimientoFondo(datos)", datos)
    assert resultado["etiquetaTipo"] == tipo
    assert resultado["sentido"] == sentido
    assert normalizar(resultado["importeTexto"]) == importe
    assert resultado["ubicacion"] == ubicacion


@requiere_node
def test_recorrido_y_caja():
    resultado = ejecutar(
        "[describirMovimientoFondo(datos[0]), describirMovimientoFondo(datos[1])]",
        [movimiento("Venta", "Cliente", "Efectivo", entrada=1, caja=7),
         movimiento("Conciliación", "—", "—")],
    )
    assert resultado[0]["recorrido"] == "Cliente → Efectivo"
    assert resultado[0]["caja"] == "#7"
    assert resultado[1]["recorrido"] == "—"
    assert resultado[1]["caja"] == "—"


@requiere_node
@pytest.mark.parametrize(("actual", "total", "esperado"), [
    (1, 1, [1]),
    (1, 3, [1, 2, 3]),
    (1, 18, [1, 2, 3, "…", 18]),
    (3, 18, [1, 2, 3, 4, 5, "…", 18]),
    (9, 18, [1, "…", 7, 8, 9, 10, 11, "…", 18]),
    (18, 18, [1, "…", 16, 17, 18]),
    (4, 7, [1, 2, 3, 4, 5, 6, 7]),
])
def test_paginas_visibles(actual, total, esperado):
    assert ejecutar(f"paginasVisiblesFondo({actual}, {total})") == esperado


@pytest.mark.parametrize("rol", ["SuperAdmin", "Administrador"])
def test_formularios_en_modales_y_acciones_bajo_los_saldos(rol):
    cliente = app.test_client()
    iniciar_sesion(cliente, crear_usuario(rol))
    respuesta = cliente.get("/fondo")
    assert respuesta.status_code == 200
    html = respuesta.get_data(as_text=True)

    def modal(id_modal):
        # Del id del modal hasta el comentario del bloque siguiente.
        inicio = html.index(f'id="{id_modal}"')
        return html[inicio:html.index("<!-- ", inicio)]

    salida = modal("salidaFondoModal")
    entrada = modal("entradaFondoModal")
    for campo in ("conceptoFondo", "categoriaFondo", "origenSalidaFondo", "valorFondo", "registrarSalidaFondo"):
        assert f'id="{campo}"' in salida
    for campo in ("conceptoEntradaFondo", "categoriaEntradaFondo", "destinoEntradaFondo",
                  "valorEntradaFondo", "registrarEntradaFondo"):
        assert f'id="{campo}"' in entrada
    assert 'id="errorSalidaFondo"' in salida and 'id="errorEntradaFondo"' in entrada
    # Cada campo aparece una sola vez: no queda ningún formulario en la página.
    for campo in ("conceptoFondo", "valorFondo", "conceptoEntradaFondo", "valorEntradaFondo"):
        assert html.count(f'id="{campo}"') == 1
    for campo in ("valorFondo", "valorEntradaFondo", "valorTransferenciaFondo"):
        etiqueta = re.search(rf'<input[^>]*id="{campo}"[^>]*>', html, re.S).group(0)
        assert 'inputmode="numeric"' in etiqueta

    # Orden: saldos → acciones → historial.
    assert (html.index('id="saldoActualFondo"')
            < html.index('id="abrirSalidaFondo"')
            < html.index('id="tablaMovimientos"'))
    for texto in ("− Registrar salida", "+ Registrar entrada", "⇄ Transferir", "✓ Comprobar saldos",
                  "Ver más cifras"):
        assert texto in html

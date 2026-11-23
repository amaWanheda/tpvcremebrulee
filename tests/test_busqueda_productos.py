"""Pruebas de la búsqueda del selector de productos (static/js/app.js) con Node."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest


NODE = shutil.which("node")
APP_JS = Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"

pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js no está instalado")


def fuente(nombre):
    codigo = APP_JS.read_text(encoding="utf-8")
    encontrada = re.search(
        rf"^function {nombre}\(.*?^\}}\r?$",
        codigo,
        re.S | re.M,
    )
    assert encontrada, f"No se encontró {nombre} en app.js"
    return encontrada.group(0)


def ejecutar(expresion, casos):
    script = (
        fuente("normalizarTextoBusqueda")
        + "\n" + fuente("coincideBusquedaProducto")
        + "\nconst casos = " + json.dumps(casos) + ";"
        + "\nprocess.stdout.write(JSON.stringify(casos.map((c) => " + expresion + ")));"
    )
    salida = subprocess.run(
        [NODE, "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    return json.loads(salida.stdout)


@pytest.mark.parametrize(("texto", "esperado"), [
    ("Crème brûlée", "creme brulee"),
    ("CAFÉ CON LECHE", "cafe con leche"),
    ("  Pan   de   bono ", "pan de bono"),
    ("Niño", "nino"),
    ("Pingüino", "pinguino"),
    ("", ""),
    (None, ""),
])
def test_normalizar_texto(texto, esperado):
    assert ejecutar("normalizarTextoBusqueda(c)", [texto]) == [esperado]


@pytest.mark.parametrize(("nombre", "consulta", "esperado"), [
    # Sin mayúsculas ni tildes.
    ("Crème brûlée", "creme", True),
    ("Crème brûlée", "BRULÉE", True),
    ("Crème brûlée", "crème brûlée", True),
    # Coincidencia parcial de palabras, en cualquier orden.
    ("Café con leche", "cafe lech", True),
    ("Café con leche", "lech caf", True),
    ("Café con leche", "  café   leche ", True),
    ("Croissant de almendras", "almend", True),
    ("Pan de yuca", "yu", True),
    ("Niño envuelto", "nino", True),
    ("Torta 3 leches", "3 lech", True),
    ("Torta tres-leches", "leches", True),
    # Todas las palabras deben aparecer.
    ("Café con leche", "cafe chocolate", False),
    ("Café con leche", "te", False),
    # Solo comienzos de palabra: "eche" no está al inicio de ninguna.
    ("Café con leche", "eche", False),
    ("Croissant", "pan", False),
    # Consultas vacías no coinciden.
    ("Croissant", "", False),
    ("Croissant", "   ", False),
    ("Croissant", "!!", False),
])
def test_coincide_busqueda(nombre, consulta, esperado):
    resultado = ejecutar(
        "coincideBusquedaProducto(c[0], c[1])",
        [[nombre, consulta]],
    )
    assert resultado == [esperado]

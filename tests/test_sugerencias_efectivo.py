"""Pruebas de sugerenciasEfectivo() (static/js/app.js) ejecutándola con Node."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest


NODE = shutil.which("node")
APP_JS = Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"

pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js no está instalado")


def fuente_funcion():
    codigo = APP_JS.read_text(encoding="utf-8")
    encontrada = re.search(
        r"^function sugerenciasEfectivo\(total\) \{.*?^\}$",
        codigo,
        re.S | re.M,
    )
    assert encontrada, "No se encontró sugerenciasEfectivo en app.js"
    return encontrada.group(0)


def sugerencias(*importes):
    script = (
        fuente_funcion()
        + "\nconst importes = " + json.dumps(list(importes)) + ";"
        + "\nprocess.stdout.write(JSON.stringify("
        + "importes.map((importe) => sugerenciasEfectivo(importe))));"
    )
    salida = subprocess.run(
        [NODE, "-"],
        input=script,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(salida.stdout)


@pytest.mark.parametrize(("importe", "esperado"), [
    # Ejemplos pedidos.
    (8000, [9000, 10000, 20000, 50000, 100000]),
    (1500, [2000, 5000, 10000, 20000, 50000, 100000]),
    (23500, [24000, 25000, 30000, 50000, 100000]),
    (20000, [21000, 25000, 30000, 50000, 100000]),
    (130000, [131000, 135000, 140000, 150000, 200000]),
    # Importes pequeños, múltiplos exactos y bordes.
    (50, [1000, 2000, 5000, 10000, 20000, 50000, 100000]),
    (2500, [3000, 5000, 10000, 20000, 50000, 100000]),
    (2500.5, [3000, 5000, 10000, 20000, 50000, 100000]),
    (5000, [6000, 10000, 20000, 50000, 100000]),
    (50000, [51000, 55000, 60000, 100000]),
    (49000, [50000, 100000]),
    (99500, [100000]),
    # Desde 100.000: redondeos + dos múltiplos de 50.000.
    (100000, [101000, 105000, 110000, 150000, 200000]),
    (123456, [124000, 125000, 130000, 150000, 200000]),
    (150000, [151000, 155000, 160000, 200000, 250000]),
])
def test_casos_concretos(importe, esperado):
    assert sugerencias(importe) == [esperado]


def test_importes_no_validos_no_sugieren_nada():
    assert sugerencias(0, -500, None, "abc") == [[], [], [], []]


def test_propiedades_en_un_rango_amplio():
    importes = (
        list(range(50, 300001, 50))
        + [1999.99, 4999.5, 99999.99, 250000.01, 1234567]
    )
    resultados = sugerencias(*importes)

    billetes = (2000, 5000, 10000, 20000, 50000, 100000)

    for importe, valores in zip(importes, resultados):
        assert valores, importe
        assert len(set(valores)) == len(valores), (importe, valores)
        assert valores == sorted(valores), (importe, valores)
        assert all(valor > importe for valor in valores), (importe, valores)
        assert all(valor % 1000 == 0 for valor in valores), (importe, valores)
        # Todos los billetes mayores que el importe están presentes.
        assert all(
            billete in valores for billete in billetes if billete > importe
        ), (importe, valores)
        if importe < 100000:
            assert valores[-1] == 100000, (importe, valores)
        else:
            assert valores[-1] % 50000 == 0, (importe, valores)
            assert valores[-1] - 50000 in valores, (importe, valores)

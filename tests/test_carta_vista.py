"""Gestión de carta: rejillas compactas y tarjetas con el texto bajo la imagen."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_barra_superior import bloque_media, html_de


RAIZ = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("rol", ["SuperAdmin", "Administrador"])
def test_carta_usa_las_rejillas_y_tarjetas_de_la_caja(rol):
    html = html_de(rol, "/productos")
    assert re.search(r'id="cartaCategorias"\s+class="cuenta-categorias-rejilla carta-rejilla"', html)
    assert re.search(r'id="cartaProductos"\s+class="cuenta-productos-rejilla carta-rejilla d-none"', html)
    assert '"producto-tarjeta carta-producto-tarjeta"' in html
    assert "producto-tarjeta-nombre" in html and "producto-tarjeta-precio" in html
    # Sin texto sobre la imagen ni "Ver opciones".
    assert "Ver opciones" not in html
    assert "selector-producto-con-imagen" not in html
    assert "--producto-imagen" not in html
    assert "producto(s)" not in html and "desactivado(s)" not in html
    assert "`Opciones de ${producto.nombre}, ${formatoPrecio(producto.precio)}`" in html


def test_cabecera_de_categoria_en_una_linea():
    html = html_de("SuperAdmin", "/productos")
    cabecera = re.search(r'<div class="carta-cabecera">.*?</div>', html, re.S).group(0)
    assert 'id="volverCategoriasCarta"' in cabecera
    assert 'aria-label="Volver a Categorías"' in cabecera
    assert 'class="carta-volver-texto"' in cabecera
    assert 'id="tituloCarta"' in cabecera and 'id="contadorCarta"' in cabecera
    css = (RAIZ / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert ".carta-volver-texto" in bloque_media(css, "(max-width: 767.98px)")


def test_css_sin_tarjetas_con_texto_sobre_la_imagen():
    css = (RAIZ / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    for selector in (".selector-producto-con-imagen", ".selector-productos-grid", ".carta-categorias-grid"):
        assert selector not in css, selector


@pytest.mark.skipif(not shutil.which("node"), reason="requiere Node")
def test_plurales_de_la_carta():
    html = html_de("SuperAdmin", "/productos")
    funciones = re.search(
        r"function plural\(.*?\n}\n.*?function textoCantidadProductos\(.*?\n}\n", html, re.S
    ).group(0)
    casos = [[1, 0], [6, 0], [4, 1], [2, 2], [1, 1], [5, 3]]
    script = funciones + f"console.log(JSON.stringify({json.dumps(casos)}.map(([t, i]) => textoCantidadProductos(t, i))));"
    salida = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    assert json.loads(salida.stdout) == [
        "1 producto", "6 productos", "4 productos · 1 desactivado",
        "2 desactivados", "1 desactivado", "5 productos · 3 desactivados",
    ]


def test_supervision_vendido_no_se_parte():
    html = html_de("Administrador", "/supervision-cajas")
    assert 'ventas.className = "caja-item-ventas";' in html
    css = (RAIZ / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    importes = re.search(r"\.caja-item-importes \{[^}]*\}", css).group(0)
    assert "flex-wrap: wrap" in importes
    assert re.search(r"\.caja-item-ventas \{[^}]*white-space: nowrap", css)

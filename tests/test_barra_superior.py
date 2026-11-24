"""Barra superior (por debajo de 1366 px) en lugar del botón flotante de menú."""

import re
from pathlib import Path

import pytest

from app import app
from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


RAIZ = Path(__file__).resolve().parent.parent

# ruta, título de la barra, texto de la acción (o None), id del botón original
PAGINAS = [
    ("/dashboard", "Caja", "📥", "abrirBandejaTransferencias"),
    ("/productos", "Carta", "+ Producto", None),
    ("/inventario", "Inventario", "+ Producto", "abrirNuevoProductoBtn"),
    ("/inventario/historial", "Historial", None, None),
    ("/supervision-cajas", "Supervisión", "📥", "abrirHistorialTransferencias"),
    ("/fondo", "Fondo", None, None),
    ("/usuarios", "Equipo", "+ Miembro", "abrirNuevoMiembro"),
    ("/superadmin/auditoria", "Auditoría", None, None),
]


def html_de(rol, ruta):
    cliente = app.test_client()
    iniciar_sesion(cliente, crear_usuario(rol))
    respuesta = cliente.get(ruta)
    assert respuesta.status_code == 200, ruta
    return respuesta.get_data(as_text=True)


def barra(html):
    inicio = html.index('<header class="barra-superior"')
    return html[inicio:html.index("</header>", inicio)]


@pytest.mark.parametrize(("ruta", "titulo", "accion", "original"), PAGINAS)
def test_cada_pagina_rellena_la_barra(ruta, titulo, accion, original):
    html = html_de("SuperAdmin", ruta)
    contenido = barra(html)

    assert re.search(rf'barra-superior-titulo">\s*{titulo}\s*<', contenido)
    acciones = contenido[contenido.index("barra-superior-accion"):]
    if accion:
        assert accion in acciones
    else:
        assert "<button" not in acciones
    if original:
        # La acción dispara el botón original, que se oculta mientras se ve la barra.
        assert f'data-barra-dispara="{original}"' in acciones
        posicion = html.index(f'id="{original}"')
        inicio = html.rindex("<", 0, posicion)
        while not html.startswith(("<button", "<div"), inicio):
            inicio = html.rindex("<", 0, inicio)
        etiqueta = html[inicio:html.index(">", posicion)]
        contenedor = html[html.rindex("<div", 0, inicio):inicio]
        assert "oculto-con-barra" in etiqueta or "oculto-con-barra" in contenedor
    # El título grande sigue en la página (oculto visualmente con la barra).
    assert re.search(r'<h1 class="[^"]*titulo-pagina', html)


def test_menu_de_la_barra_conserva_ids_y_aria():
    contenido = barra(html_de("Administrador", "/inventario"))
    menu = re.search(r"<button[^>]*barra-superior-menu.*?</button>", contenido, re.S).group(0)
    for atributo in ('id="mobileNavToggle"', 'aria-controls="sidebar"', 'aria-expanded="false"',
                     'data-bs-toggle="offcanvas"', 'data-bs-target="#sidebar"',
                     'aria-label="Abrir menú de navegación"'):
        assert atributo in menu


def test_admin_ve_la_bandeja_en_la_barra_de_caja():
    contenido = barra(html_de("Administrador", "/dashboard"))
    assert 'data-barra-dispara="abrirBandejaTransferencias"' in contenido
    assert 'data-barra-contador="contadorTransferencias"' in contenido


def test_cajero_sin_barra_ni_cambios_en_su_cabecera():
    html = html_de("Cajero", "/dashboard")
    assert "barra-superior" not in html
    assert 'class="con-barra"' not in html
    assert 'id="abrirBandejaTransferencias"' in html
    assert re.search(r'href="/logout"\s+data-confirm-navigation', html)


def test_no_queda_el_boton_flotante():
    for archivo in [*RAIZ.glob("templates/*.html"), *RAIZ.glob("static/css/*.css"), *RAIZ.glob("static/js/*.js")]:
        assert "mobile-nav-toggle" not in archivo.read_text(encoding="utf-8"), archivo.name
    css = (RAIZ / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert "76px 24px 24px" not in css and "72px 12px 16px" not in css

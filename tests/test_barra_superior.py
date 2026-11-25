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
    ("/disponibilidad", "Disponibilidad", None, None),
]


def html_de(rol, ruta):
    cliente = app.test_client()
    iniciar_sesion(cliente, crear_usuario(rol))
    respuesta = cliente.get(ruta)
    assert respuesta.status_code == 200, ruta
    return respuesta.get_data(as_text=True)


def barra(html):
    inicio = html.index('<header class="barra-superior')
    return html[inicio:html.index("</header>", inicio)]


@pytest.mark.parametrize(("ruta", "titulo", "accion", "original"), PAGINAS)
def test_cada_pagina_rellena_la_barra(ruta, titulo, accion, original):
    html = html_de("SuperAdmin", ruta)
    contenido = barra(html)

    assert re.search(rf'barra-superior-titulo">\s*{titulo}\s*<', contenido)
    acciones = contenido[contenido.index("barra-superior-accion"):]
    # La campana de avisos (admins) va siempre primera, a la izquierda.
    campana = re.match(r'barra-superior-accion">\s*(<button[^>]*data-avisos-campana.*?</button>)', acciones, re.S)
    assert campana, ruta
    acciones = acciones.replace(campana.group(1), "")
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


def test_cajero_tiene_barra_sin_menu_con_bandeja_y_salir():
    html = html_de("Cajero", "/dashboard")
    assert '<html lang="es" class="con-barra-cajero">' in html
    contenido = barra(html)

    assert "barra-superior-sin-menu" in contenido
    assert 'id="mobileNavToggle"' not in html
    assert 'id="sidebar"' not in html
    assert re.search(r'barra-superior-titulo">\s*Caja\s*<', contenido)
    assert 'data-barra-dispara="abrirBandejaTransferencias"' in contenido
    assert 'data-barra-contador="contadorTransferencias"' in contenido
    salir = re.search(r"<a[^>]*barra-superior-boton[^>]*>Salir</a>", contenido, re.S)
    assert salir
    assert 'href="/logout"' in salir.group(0)
    assert 'data-confirm-navigation="¿Quieres cerrar la sesión?"' in salir.group(0)
    assert contenido.index("abrirBandejaTransferencias") < contenido.index(">Salir<")

    # La cabecera antigua sigue en la página (oculta con la barra).
    assert re.search(r'<h1 class="[^"]*titulo-pagina[^"]*">\s*<img[^>]*titulo-caja-logo[^>]*>\s*Caja\s*</h1>', html)
    assert re.search(r'dashboard-header-actions[^"]*oculto-con-barra', html)
    # Los scripts de la barra se cargan; los del menú, no.
    assert "data-barra-dispara" in html.split("</header>", 1)[1]
    assert "setMobileNavOpen" not in html


@pytest.mark.parametrize("rol", ["Administrador", "SuperAdmin"])
def test_roles_con_menu_sin_cambios(rol):
    html = html_de(rol, "/dashboard")
    assert '<html lang="es" class="con-barra">' in html
    contenido = barra(html)
    assert 'id="mobileNavToggle"' in contenido
    assert "barra-superior-sin-menu" not in contenido
    assert ">Salir</a>" not in contenido
    assert "setMobileNavOpen" in html


def bloque_media(css, consulta):
    """Texto de todos los bloques @media con esa consulta."""
    bloques = []
    for coincidencia in re.finditer(re.escape(f"@media {consulta} {{"), css):
        nivel, i = 1, coincidencia.end()
        while nivel:
            nivel += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        bloques.append(css[coincidencia.end():i])
    return "\n".join(bloques)


def test_barra_del_cajero_solo_en_movil():
    css = (RAIZ / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    movil = bloque_media(css, "(max-width: 767.98px)")
    # Todo lo que oculta la cabecera del cajero vive solo en el bloque móvil.
    for regla in ("html.con-barra-cajero .titulo-pagina", "html.con-barra-cajero .oculto-con-barra",
                  "html.con-barra-cajero .dashboard-header", "html.con-barra-cajero .contenido"):
        assert css.count(regla) == 1, regla
        assert regla in movil, regla
    # A partir de 768 px la barra del cajero se oculta.
    assert "html.con-barra-cajero .barra-superior" in bloque_media(css, "(min-width: 768px)")


@pytest.mark.parametrize("rol", ["Cajero", "Administrador", "SuperAdmin"])
def test_cabecera_de_caja_con_logo(rol):
    html = html_de(rol, "/dashboard")
    titulo = re.search(r'<h1 class="[^"]*titulo-caja[^"]*">.*?</h1>', html, re.S).group(0)
    assert 'src="/static/img/logo.png"' in titulo
    assert 'alt=""' in titulo
    assert "💵" not in titulo


def test_no_queda_el_boton_flotante():
    for archivo in [*RAIZ.glob("templates/*.html"), *RAIZ.glob("static/css/*.css"), *RAIZ.glob("static/js/*.js")]:
        assert "mobile-nav-toggle" not in archivo.read_text(encoding="utf-8"), archivo.name
    css = (RAIZ / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert "76px 24px 24px" not in css and "72px 12px 16px" not in css

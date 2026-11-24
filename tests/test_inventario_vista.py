"""Stock actual del inventario: tabla (tablet/PC) y tarjetas (móvil)."""
import re

from app import app, db
from models import Inventario
from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


def articulo(nombre, categoria, stock, precio, unidad="kg", activo=True):
    return Inventario(
        nombre=nombre,
        stock=stock,
        categoria=categoria,
        unidad=unidad,
        precio_compra=stock * precio,
        precio_unitario=precio,
        activo=activo,
    )


def html_inventario(consulta=""):
    superadmin = crear_usuario("SuperAdmin")
    cliente = app.test_client()
    iniciar_sesion(cliente, superadmin)
    respuesta = cliente.get("/inventario" + consulta)
    assert respuesta.status_code == 200
    return respuesta.get_data(as_text=True)


def bloque(html, inicio, fin):
    a = html.index(inicio)
    return html[a:html.index(fin, a)]


def tabla(html):
    return bloque(html, '<table class="table table-hover align-middle tabla-inventario">', "</table>")


def tarjetas(html):
    return bloque(html, '<div class="inventario-tarjetas d-md-none">', 'id="modalNuevoProducto"')


def sembrar_basico():
    db.session.add_all([
        articulo("Leche entera", "Lácteos", 12, 4300, unidad="l"),
        articulo("Queso crema", "Lácteos", 2.5, 18000, activo=False),
        articulo("Harina", "Insumos", 3, 1000),
    ])
    db.session.commit()


def test_tabla_sin_columna_categoria_y_con_subtotal_por_grupo():
    sembrar_basico()
    html = tabla(html_inventario())

    cabeceras = re.findall(r"<th[^>]*>\s*([^<]+?)\s*</th>", bloque(html, "<thead>", "</thead>"))
    assert cabeceras == [
        "Producto", "Stock actual", "Unidad", "Valor unitario",
        "Valor total", "Estado", "Acción",
    ]
    # Lácteos: 12 × 4.300 + 2,5 × 18.000 = 96.600
    assert "96.600 COP" in html
    assert "3.000 COP" in html
    # Activo e Inactivo siguen en la tabla.
    assert "Activo</span>" in html
    assert "Inactivo</span>" in html


def test_tarjetas_muestran_valor_stock_precio_y_solo_estado_inactivo():
    sembrar_basico()
    html = tarjetas(html_inventario())

    assert html.count('class="inventario-tarjeta"') == 3
    assert html.count('class="inventario-grupo"') == 2
    assert "96.600 COP" in html          # subtotal de Lácteos
    assert "51.600 COP" in html          # valor de la leche
    assert "12 l" in html and "4.300 COP / l" in html
    assert "2.5 kg" in html              # stock con decimales, igual que la tabla
    assert "Inactivo" in html
    assert "Activo</span>" not in html   # los activos no llevan etiqueta
    assert "Lácteos" in html and "Insumos" in html


def test_tabla_y_tarjetas_tienen_los_mismos_productos_y_acciones():
    sembrar_basico()
    html = html_inventario()

    for vista in (tabla(html), tarjetas(html)):
        assert vista.count("data-ajuste") == 3
        assert vista.count("data-editar-inventario") == 3
        assert vista.count("data-archivar-inventario") == 3
        for nombre in ("Leche entera", "Queso crema", "Harina"):
            assert nombre in vista


def test_subtotal_es_de_toda_la_categoria_aunque_este_repartida_en_paginas():
    # 12 artículos de Bebidas y 1 de Café: la página 1 tiene 10 de Bebidas.
    db.session.add_all(
        [articulo(f"Bebida {i:02d}", "Bebidas", 1, 1000) for i in range(12)]
        + [articulo("Grano", "Café", 2, 30000)]
    )
    db.session.commit()

    html = html_inventario("?pagina=1")
    assert "12.000 COP" in tarjetas(html)
    assert "12.000 COP" in tabla(html)
    assert "10 de 12 productos en esta página" in tarjetas(html)
    assert "10 de 12 productos en esta página" in tabla(html)

    html = html_inventario("?pagina=2")
    assert "2 de 12 productos en esta página" in tarjetas(html)
    # Café está completa en la página: sin nota.
    assert "1 de 1" not in html
    assert "60.000 COP" in tarjetas(html)


def test_valor_filtrado_indica_lo_filtrado_sobre_el_total():
    sembrar_basico()
    html = html_inventario("?categoria=Lácteos")

    assert "Valor total de todo el inventario" in html
    assert "Valor filtrado" in html
    assert re.search(r"96\.600 COP</strong>\s*de 99\.600 COP", html)

    producto = Inventario.query.filter_by(nombre="Harina").one()
    html = html_inventario(f"?producto={producto.id}")
    assert re.search(r"Valor filtrado ·\s*Harina", html)
    assert re.search(r"3\.000 COP</strong>\s*de 99\.600 COP", html)


def test_sin_filtro_no_muestra_valor_filtrado():
    sembrar_basico()
    assert "Valor filtrado" not in html_inventario()


def test_paginacion_compacta_en_movil():
    db.session.add_all([articulo(f"Art {i:02d}", "Insumos", 1, 100) for i in range(15)])
    db.session.commit()

    html = html_inventario("?pagina=1")
    compacta = bloque(html, '<nav class="mt-4 paginacion-compacta"', "</nav>")
    assert "1 de 2" in compacta
    assert "‹ Anterior" in compacta and "Siguiente ›" in compacta
    anterior, siguiente = compacta.split("‹ Anterior")
    assert 'aria-disabled="true"' in anterior
    assert 'aria-disabled="true"' not in siguiente
    assert "pagina=2" in siguiente

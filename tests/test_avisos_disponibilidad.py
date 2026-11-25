"""Disponibilidad (parte 2): avisos, reposición, panel e historial."""

import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import update

from app import UMBRAL_POCAS_UNIDADES, app, db, registrar_aviso
from hora_negocio import ahora_negocio, hoy_negocio
from models import (
    Auditoria,
    AvisoDisponibilidad,
    Cuenta,
    DetalleCuenta,
    MovimientoDisponibilidad,
    Producto,
)

from tests.test_anulacion_cobros import anular, cliente_de, cobrar
from tests.test_disponibilidad_productos import (
    abrir_cuenta,
    anadir,
    cantidad_de,
    con_cantidad,
    nuevo_cajero,
    nuevo_producto,
)
from tests.test_superadmin_crud import crear_usuario


def avisos(producto=None):
    db.session.expire_all()
    consulta = AvisoDisponibilidad.query
    if producto is not None:
        consulta = consulta.filter_by(producto_id=producto.id)
    return consulta.order_by(AvisoDisponibilidad.id).all()


def admin_cliente(rol="Administrador"):
    usuario = crear_usuario(rol, nombre="Laura")
    return usuario, cliente_de(usuario)


def reponer(cliente, producto, cantidad, **extra):
    return cliente.post(f"/api/productos/{producto.id}/disponibilidad/reponer",
                        json={"cantidad": cantidad, **extra})


# ---------- Creación y actualización de avisos ----------

def test_agotar_al_anadir_crea_un_aviso_automatico():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(2)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    assert avisos() == []  # queda 1: sin aviso automático

    anadir(cliente, cuenta_id, producto)
    [aviso] = avisos()
    assert (aviso.producto_id, aviso.motivo, aviso.origen, aviso.cantidad_al_avisar) == (
        producto.id, "agotado", "automatico", 0)
    assert aviso.creado_por_id is None and aviso.ultimo_aviso_por_id is None
    assert aviso.veces_avisado == 1 and aviso.resuelto is False


def test_aumentar_la_cantidad_hasta_cero_tambien_avisa():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(3)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    detalle = DetalleCuenta.query.filter_by(cuenta_id=cuenta_id).one()
    assert cliente.patch(f"/api/cuentas/{cuenta_id}/productos/{detalle.id}", json={"cantidad": 3}).status_code == 200
    assert [a.motivo for a in avisos()] == ["agotado"]


def test_segundo_agotamiento_y_aviso_manual_actualizan_el_abierto():
    cajero, cliente = nuevo_cajero()
    usuario_admin, admin = admin_cliente()
    producto = con_cantidad(1)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)  # aviso automático
    assert len(avisos()) == 1

    # Un admin repone 1 (sigue quedando poco: el aviso sigue abierto) y se vuelve a agotar.
    assert reponer(admin, producto, 1).status_code == 200
    anadir(cliente, cuenta_id, producto)
    # El cajero avisa a mano del mismo producto.
    respuesta = cliente.post(f"/api/productos/{producto.id}/avisos")
    assert respuesta.status_code == 200, respuesta.get_json()
    assert respuesta.get_json()["mensaje"] == "Aviso enviado a administración"

    [aviso] = avisos()
    assert aviso.veces_avisado == 3
    assert aviso.ultimo_aviso_por_id == cajero.id
    assert aviso.creado_por_id is None and aviso.origen == "automatico"
    assert aviso.motivo == "agotado"


def test_aviso_manual_de_pocas_unidades_y_luego_agotado():
    cajero, cliente = nuevo_cajero()
    producto = con_cantidad(UMBRAL_POCAS_UNIDADES)
    assert cliente.post(f"/api/productos/{producto.id}/avisos").status_code == 200
    [aviso] = avisos()
    assert (aviso.motivo, aviso.origen, aviso.cantidad_al_avisar, aviso.creado_por_id) == (
        "pocas_unidades", "cajero", UMBRAL_POCAS_UNIDADES, cajero.id)

    # Se agota vendiendo: el mismo aviso pasa a "agotado".
    cuenta_id = abrir_cuenta(cliente)
    for _ in range(UMBRAL_POCAS_UNIDADES):
        anadir(cliente, cuenta_id, producto)
    [aviso] = avisos()
    assert (aviso.motivo, aviso.veces_avisado) == ("agotado", 2)


def test_registrar_aviso_dos_veces_no_duplica_ni_rompe_la_transaccion():
    producto = con_cantidad(0)
    with app.test_request_context():
        assert registrar_aviso(producto.id, 0, "automatico") is True
        assert registrar_aviso(producto.id, 0, "automatico") is False
        db.session.commit()
    [aviso] = avisos()
    assert aviso.veces_avisado == 2


def test_un_aviso_resuelto_no_impide_uno_nuevo():
    _, cliente = nuevo_cajero()
    _, admin = admin_cliente()
    producto = con_cantidad(1)
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    assert reponer(admin, producto, 10).status_code == 200
    db.session.execute(update(Producto).where(Producto.id == producto.id).values(cantidad_disponible=1))
    db.session.commit()
    anadir(cliente, cuenta_id, producto)
    assert [(a.resuelto, a.resolucion) for a in avisos()] == [(True, "repuesto"), (False, None)]


@pytest.mark.parametrize("producto_kwargs", [
    {},  # ilimitado
    {"ilimitado": False, "cantidad_disponible": UMBRAL_POCAS_UNIDADES + 1},
])
def test_el_cajero_no_puede_avisar_de_ilimitados_ni_con_stock(producto_kwargs):
    _, cliente = nuevo_cajero()
    producto = nuevo_producto(**producto_kwargs)
    respuesta = cliente.post(f"/api/productos/{producto.id}/avisos")
    assert respuesta.status_code == 400
    assert avisos() == []


def test_consulta_no_puede_avisar():
    cliente = cliente_de(crear_usuario("Consulta"))
    producto = con_cantidad(0)
    assert cliente.post(f"/api/productos/{producto.id}/avisos").status_code == 403


def test_el_reinicio_diario_no_crea_avisos():
    _, cliente = nuevo_cajero()
    nuevo_producto(ilimitado=False, cantidad_disponible=5, reinicio_diario=True,
                   fecha_disponibilidad=hoy_negocio() - timedelta(days=1))
    datos = cliente.get("/api/productos").get_json()
    assert datos[0]["cantidad_disponible"] == 0
    assert datos[0]["aviso_abierto"] is False
    assert avisos() == []


def test_api_productos_indica_aviso_abierto():
    _, cliente = nuevo_cajero()
    producto = con_cantidad(1)
    otro = con_cantidad(1, nombre="Pan")
    cliente.post(f"/api/productos/{producto.id}/avisos")
    marcas = {p["nombre"]: p["aviso_abierto"] for p in cliente.get("/api/productos").get_json()}
    assert marcas == {"Croissant": True, "Pan": False}
    assert otro


# ---------- Reponer ----------

def test_reponer_suma_registra_y_resuelve_si_supera_el_umbral():
    usuario_admin, admin = admin_cliente()
    _, cliente = nuevo_cajero()
    producto = con_cantidad(0)
    cliente.post(f"/api/productos/{producto.id}/avisos")

    respuesta = reponer(admin, producto, 2, motivo="Primera hornada")
    assert respuesta.status_code == 200, respuesta.get_json()
    datos = respuesta.get_json()
    assert datos["producto"]["cantidad_disponible"] == 2
    assert datos["aviso_abierto"] is True  # sigue quedando poco
    [aviso] = avisos()
    assert aviso.resuelto is False

    respuesta = reponer(admin, producto, 5)
    assert respuesta.get_json()["producto"]["cantidad_disponible"] == 7
    assert respuesta.get_json()["aviso_abierto"] is False
    [aviso] = avisos()
    assert (aviso.resuelto, aviso.resolucion, aviso.resuelto_por_id) == (True, "repuesto", usuario_admin.id)
    assert aviso.fecha_resolucion is not None

    movimientos = MovimientoDisponibilidad.query.order_by(MovimientoDisponibilidad.id).all()
    assert [(m.tipo, m.cantidad_anterior, m.cantidad_nueva, m.usuario_id, m.motivo) for m in movimientos] == [
        ("reponer", 0, 2, usuario_admin.id, "Primera hornada"),
        ("reponer", 2, 7, usuario_admin.id, None),
    ]
    auditorias = Auditoria.query.order_by(Auditoria.id).all()
    assert [(a.entidad, a.accion) for a in auditorias] == [
        ("producto", "reponer"), ("producto", "reponer"), ("aviso_disponibilidad", "resolver")]
    assert auditorias[0].valores_anteriores["cantidad_disponible"] == 0
    assert auditorias[0].valores_nuevos["cantidad_disponible"] == 2
    assert auditorias[2].valores_nuevos["resolucion"] == "repuesto"


def test_reponer_suma_sobre_lo_que_haya_en_ese_momento():
    """No pisa una venta que ocurre entre que el admin mira y repone."""
    _, admin = admin_cliente()
    _, cliente = nuevo_cajero()
    producto = con_cantidad(5)
    visto_por_el_admin = db.session.get(Producto, producto.id).cantidad_disponible
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)  # venta simultánea
    assert visto_por_el_admin == 5

    assert reponer(admin, producto, 10).get_json()["producto"]["cantidad_disponible"] == 14
    assert cantidad_de(producto) == 14


def test_reponer_aplica_antes_el_reinicio_diario():
    _, admin = admin_cliente()
    producto = nuevo_producto(ilimitado=False, cantidad_disponible=8, reinicio_diario=True,
                              fecha_disponibilidad=hoy_negocio() - timedelta(days=1))
    assert reponer(admin, producto, 3).get_json()["producto"]["cantidad_disponible"] == 3
    assert [m.tipo for m in MovimientoDisponibilidad.query.order_by(MovimientoDisponibilidad.id)] == [
        "reinicio_diario", "reponer"]


@pytest.mark.parametrize("cantidad", [0, -1, 1000, 2.5, "abc", True, None])
def test_reponer_valida_la_cantidad(cantidad):
    _, admin = admin_cliente()
    producto = con_cantidad(1)
    respuesta = reponer(admin, producto, cantidad)
    assert respuesta.status_code == 400
    assert cantidad_de(producto) == 1


def test_no_se_repone_un_producto_ilimitado():
    _, admin = admin_cliente()
    producto = nuevo_producto()
    respuesta = reponer(admin, producto, 5)
    assert respuesta.status_code == 400
    assert "ilimitado" in respuesta.get_json()["mensaje"]


# ---------- Resolución por otros cambios ----------

def test_fijar_por_encima_del_umbral_resuelve_como_repuesto_y_por_debajo_no():
    _, admin = admin_cliente()
    producto = con_cantidad(0)
    with app.test_request_context():
        registrar_aviso(producto.id, 0, "automatico")
        db.session.commit()

    admin.patch(f"/api/productos/{producto.id}/disponibilidad", json={"cantidad_disponible": 2})
    assert avisos()[0].resuelto is False
    respuesta = admin.patch(f"/api/productos/{producto.id}/disponibilidad", json={"cantidad_disponible": 9})
    assert respuesta.get_json()["aviso_abierto"] is False
    assert (avisos()[0].resuelto, avisos()[0].resolucion) == (True, "repuesto")


@pytest.mark.parametrize("accion", ["ilimitado", "desactivar", "desactivar_editando"])
def test_pasar_a_ilimitado_o_desactivar_resuelve_automaticamente(accion):
    _, superadmin = admin_cliente("SuperAdmin")
    producto = con_cantidad(0)
    with app.test_request_context():
        registrar_aviso(producto.id, 0, "automatico")
        db.session.commit()

    if accion == "ilimitado":
        respuesta = superadmin.patch(f"/api/productos/{producto.id}/disponibilidad", json={"ilimitado": True})
    elif accion == "desactivar":
        respuesta = superadmin.post(f"/api/productos/{producto.id}/desactivar")
    else:
        respuesta = superadmin.patch(f"/api/superadmin/productos/{producto.id}", json={"activo": False})
    assert respuesta.status_code == 200, respuesta.get_json()
    [aviso] = avisos()
    assert (aviso.resuelto, aviso.resolucion) == (True, "automatico")
    assert Auditoria.query.filter_by(entidad="aviso_disponibilidad", accion="resolver").count() == 1


def test_descartar_resuelve_como_descartado_con_motivo():
    usuario_admin, admin = admin_cliente()
    producto = con_cantidad(0)
    with app.test_request_context():
        registrar_aviso(producto.id, 0, "automatico")
        db.session.commit()
    aviso_id = avisos()[0].id

    respuesta = admin.post(f"/api/disponibilidad/avisos/{aviso_id}/descartar",
                           json={"motivo": "Hoy no se hornea más"})
    assert respuesta.status_code == 200, respuesta.get_json()
    [aviso] = avisos()
    assert (aviso.resuelto, aviso.resolucion, aviso.resuelto_por_id) == (True, "descartado", usuario_admin.id)
    registro = Auditoria.query.filter_by(entidad="aviso_disponibilidad").one()
    assert (registro.accion, registro.motivo) == ("descartar", "Hoy no se hornea más")
    assert registro.valores_anteriores["resuelto"] is False
    assert registro.valores_nuevos["resolucion"] == "descartado"

    # Otra vez: ya resuelto.
    assert admin.post(f"/api/disponibilidad/avisos/{aviso_id}/descartar", json={}).status_code == 409


# ---------- Permisos ----------

@pytest.mark.parametrize("rol", ["Cajero", "Consulta"])
def test_cajero_y_consulta_reciben_403(rol):
    cliente = cliente_de(crear_usuario(rol))
    producto = con_cantidad(0)
    with app.test_request_context():
        registrar_aviso(producto.id, 0, "automatico")
        db.session.commit()
    aviso_id = avisos()[0].id

    respuestas = [
        reponer(cliente, producto, 5),
        cliente.post(f"/api/disponibilidad/avisos/{aviso_id}/descartar", json={}),
        cliente.get("/api/disponibilidad/avisos/resumen"),
        cliente.get("/api/disponibilidad/avisos"),
        cliente.get("/api/disponibilidad"),
        cliente.get("/api/disponibilidad/movimientos"),
        cliente.get("/disponibilidad"),
    ]
    assert [r.status_code for r in respuestas] == [403] * len(respuestas)
    assert cantidad_de(producto) == 0
    assert avisos()[0].resuelto is False


@pytest.mark.parametrize("rol", ["Administrador", "SuperAdmin"])
def test_admins_ven_la_pestana_y_la_campana(rol):
    _, cliente = admin_cliente(rol)
    html = cliente.get("/productos?vista=disponibilidad").get_data(as_text=True)
    assert "Disponibilidad de hoy" in html
    for ruta in ("/productos", "/fondo", "/dashboard", "/usuarios"):
        html = cliente.get(ruta).get_data(as_text=True)
        assert 'id="panelAvisosDisponibilidad"' in html, ruta
        assert "data-avisos-contador" in html, ruta
        # El enlace del panel de avisos lleva a la pestaña de la Carta.
        assert 'href="/productos?vista=disponibilidad"' in html, ruta


# ---------- Disponibilidad como pestaña de la Carta ----------

def pestana(html, vista):
    nombre = vista.capitalize()
    boton = re.search(rf'<button[^>]*id="pestanaVista{nombre}".*?</button>', html, re.S).group(0)
    seccion = re.search(rf'<section\s+id="vista{nombre}"[^>]*>', html).group(0)
    return boton, seccion


@pytest.mark.parametrize(("url", "activa"), [
    ("/productos", "productos"),
    ("/productos?vista=otra", "productos"),
    ("/productos?vista=disponibilidad", "disponibilidad"),
])
def test_carta_con_dos_pestanas_y_la_activa_desde_la_url(url, activa):
    _, cliente = admin_cliente()
    html = cliente.get(url).get_data(as_text=True)
    for vista in ("productos", "disponibilidad"):
        boton, seccion = pestana(html, vista)
        es_activa = vista == activa
        assert f'aria-selected="{str(es_activa).lower()}"' in boton
        assert ("hidden" in seccion) is not es_activa
    # El contenido de la pestaña es el de disponibilidad.html (incluido).
    assert 'id="seccionesDisponibilidad"' in html and 'id="pestanaHistorial"' in html
    assert "window.VistaDisponibilidad" in html
    # La pestaña lleva el contador de avisos, como la campana.
    boton, _ = pestana(html, "disponibilidad")
    assert "data-avisos-contador" in boton
    # En la barra: "+ Producto" solo en la pestaña Productos.
    barra = html[html.index('<header class="barra-superior'):html.index("</header>")]
    mas_producto = re.search(r"<button[^>]*>\+ Producto</button>", barra, re.S).group(0)
    assert 'data-solo-vista="productos"' in mas_producto
    assert ("hidden" in mas_producto) is (activa != "productos")
    assert re.search(r'barra-superior-titulo">\s*Carta\s*<', barra)


def test_el_boton_de_avisos_de_la_cabecera_solo_en_la_pestana_de_disponibilidad():
    _, cliente = admin_cliente()
    for url, oculto in (("/productos", True), ("/productos?vista=disponibilidad", False)):
        html = cliente.get(url).get_data(as_text=True)
        boton = re.search(r'<button[^>]*data-solo-vista="disponibilidad"[^>]*>\s*🔔 Avisos', html, re.S).group(0)
        assert "oculto-con-barra" in boton
        assert ("hidden" in boton) is oculto


@pytest.mark.parametrize(("url", "destino"), [
    ("/disponibilidad", "/productos?vista=disponibilidad"),
    ("/disponibilidad?buscar=pan&categoria=Panes",
     "/productos?vista=disponibilidad&buscar=pan&categoria=Panes"),
    ("/disponibilidad?vista=x&categoria=Postres", "/productos?vista=disponibilidad&categoria=Postres"),
])
def test_disponibilidad_redirige_a_la_pestana_conservando_filtros(url, destino):
    _, cliente = admin_cliente()
    respuesta = cliente.get(url)
    assert respuesta.status_code == 302
    assert respuesta.headers["Location"] == destino


def test_disponibilidad_sin_sesion_va_al_login():
    respuesta = app.test_client().get("/disponibilidad")
    assert respuesta.status_code == 302
    assert respuesta.headers["Location"].endswith("/login")


@pytest.mark.parametrize("rol", ["Cajero", "Consulta"])
def test_cajero_y_consulta_no_ven_la_pestana(rol):
    cliente = cliente_de(crear_usuario(rol))
    respuesta = cliente.get("/productos?vista=disponibilidad")
    assert respuesta.status_code == 302 and respuesta.headers["Location"].endswith("/dashboard")
    html = cliente.get("/dashboard").get_data(as_text=True)
    assert "Disponibilidad de hoy" not in html
    assert "/productos?vista=disponibilidad" not in html


def test_menu_lateral_sin_entrada_de_disponibilidad_y_carta_con_contador():
    _, cliente = admin_cliente()
    html = cliente.get("/fondo").get_data(as_text=True)
    menu = html[html.index('<nav class="sidebar-nav"'):html.index("</nav>")]
    assert 'href="/disponibilidad"' not in menu
    assert "🔔 Disponibilidad" not in menu
    carta = re.search(r'<a href="/productos"[^>]*>.*?</a>', menu, re.S).group(0)
    assert "🍽️ Carta" in carta
    assert "data-avisos-contador" in carta and "d-none" in carta


def test_el_cajero_no_tiene_campana():
    _, cliente = nuevo_cajero()
    html = cliente.get("/dashboard").get_data(as_text=True)
    assert "panelAvisosDisponibilidad" not in html
    assert "data-avisos-contador" not in html


# ---------- Resumen y listado de avisos ----------

def test_resumen_y_listado_de_avisos():
    _, admin = admin_cliente()
    cajero, cliente = nuevo_cajero()
    agotado = con_cantidad(0, nombre="Almojábana")
    pocos = con_cantidad(2, nombre="Pandebono")
    otro_agotado = con_cantidad(0, nombre="Torta")
    assert admin.get("/api/disponibilidad/avisos/resumen").get_json() == {"ok": True, "abiertos": 0}

    with app.test_request_context():
        registrar_aviso(agotado.id, 0, "automatico")
        db.session.commit()
    cliente.post(f"/api/productos/{pocos.id}/avisos")
    cliente.post(f"/api/productos/{otro_agotado.id}/avisos")
    cliente.post(f"/api/productos/{otro_agotado.id}/avisos")

    assert admin.get("/api/disponibilidad/avisos/resumen").get_json()["abiertos"] == 3
    lista = admin.get("/api/disponibilidad/avisos").get_json()["avisos"]
    # Agotados primero (el más reciente antes) y luego el resto.
    assert [a["producto"]["nombre"] for a in lista] == ["Torta", "Almojábana", "Pandebono"]
    assert lista[0]["avisado_por"] == "Cajera" and lista[0]["veces_avisado"] == 2
    assert lista[1]["avisado_por"] is None  # automático
    assert lista[2]["producto"]["cantidad_disponible"] == 2

    reponer(admin, pocos, 10)
    assert admin.get("/api/disponibilidad/avisos/resumen").get_json()["abiertos"] == 2


# ---------- Panel "Disponibilidad de hoy" ----------

def preparar_ventas(producto):
    """Cuentas de varios estados y días con el producto."""
    cajero, cliente = nuevo_cajero("Vendedora")

    def cuenta(estado, cantidad, fecha_cierre=None):
        nueva = Cuenta(nombre=estado, usuario_id=cajero.id, estado=estado, fecha_cierre=fecha_cierre)
        db.session.add(nueva)
        db.session.flush()
        db.session.add(DetalleCuenta(cuenta_id=nueva.id, producto_id=producto.id,
                                     producto_nombre=producto.nombre, precio_unitario=producto.precio,
                                     cantidad=cantidad))
        db.session.commit()
        return nueva

    ahora = ahora_negocio()
    cuenta("confirmada", 3, ahora)                       # cuenta
    cuenta("confirmada", 4, ahora - timedelta(days=1))   # ayer: no
    cuenta("anulada", 5, ahora)                          # anulada: no
    cuenta("cancelada", 6, ahora)                        # cancelada: no
    cuenta("abierta", 2)                                 # en cuentas abiertas
    cuenta("abierta", 1)
    return cajero, cliente


def test_panel_vendidas_hoy_y_en_cuentas_abiertas():
    _, admin = admin_cliente()
    producto = con_cantidad(10)
    preparar_ventas(producto)

    # Una cuenta cobrada hoy y anulada después tampoco cuenta.
    cajero, cliente = nuevo_cajero("Otra")
    cuenta_id = abrir_cuenta(cliente)
    anadir(cliente, cuenta_id, producto)
    cobrar(cliente, db.session.get(Cuenta, cuenta_id), efectivo=4000)
    assert anular(admin, cuenta_id).status_code == 200

    datos = admin.get("/api/disponibilidad").get_json()
    [fila] = datos["productos"]
    assert (fila["vendidas_hoy"], fila["en_cuentas_abiertas"]) == (3, 3)
    assert fila["cantidad_disponible"] == 9


def test_panel_secciones():
    _, admin = admin_cliente()
    hoy = hoy_negocio()
    ayer = hoy - timedelta(days=1)
    por_cargar = nuevo_producto("Pan del día", ilimitado=False, cantidad_disponible=6,
                                reinicio_diario=True, fecha_disponibilidad=ayer)
    recargado = nuevo_producto("Pan cargado", ilimitado=False, cantidad_disponible=0,
                               reinicio_diario=True, fecha_disponibilidad=hoy)
    agotado = con_cantidad(0, nombre="Almojábana")
    pocos = con_cantidad(UMBRAL_POCAS_UNIDADES, nombre="Pandebono")
    disponibles = con_cantidad(UMBRAL_POCAS_UNIDADES + 1, nombre="Croissant")
    nuevo_producto("Café")  # ilimitado: no aparece
    con_cantidad(5, nombre="Inactivo", activo=False)  # desactivado: no aparece
    # "Pan cargado" se fijó hoy en 2 y se vendió: en 0 pero ya cargado hoy.
    db.session.add(MovimientoDisponibilidad(producto_id=recargado.id, tipo="fijar",
                                            cantidad_anterior=0, cantidad_nueva=2))
    # Movimiento de ayer de "Pan del día": no cuenta como cargado hoy.
    db.session.add(MovimientoDisponibilidad(producto_id=por_cargar.id, tipo="reponer",
                                            cantidad_anterior=0, cantidad_nueva=6,
                                            fecha=datetime.combine(ayer, datetime.min.time())))
    db.session.commit()

    secciones = {p["nombre"]: p["seccion"] for p in admin.get("/api/disponibilidad").get_json()["productos"]}
    assert secciones == {
        "Pan del día": "por_cargar",
        "Pan cargado": "agotados",
        "Almojábana": "agotados",
        "Pandebono": "pocos",
        "Croissant": "disponibles",
    }
    # Al reponer hoy deja de estar "por cargar".
    reponer(admin, por_cargar, 1)
    secciones = {p["nombre"]: p["seccion"] for p in admin.get("/api/disponibilidad").get_json()["productos"]}
    assert secciones["Pan del día"] == "pocos"
    assert agotado and pocos and disponibles


def test_panel_sin_n_mas_1():
    _, admin = admin_cliente()
    for i in range(12):
        producto = con_cantidad(i, nombre=f"P{i:02d}")
    preparar_ventas(producto)
    from sqlalchemy import event

    sentencias = []

    def contar(_conn, _cursor, sentencia, *_):
        sentencias.append(sentencia)

    event.listen(db.engine, "before_cursor_execute", contar)
    try:
        assert admin.get("/api/disponibilidad").status_code == 200
    finally:
        event.remove(db.engine, "before_cursor_execute", contar)
    # Sesión/permisos + asegurar + productos + 2 agregados + cargados + avisos: constante.
    assert len(sentencias) <= 12, len(sentencias)


# ---------- Historial ----------

def test_historial_paginado_y_filtros():
    usuario_admin, admin = admin_cliente()
    producto = con_cantidad(0)
    otro = con_cantidad(0, nombre="Pan")
    for _ in range(23):
        reponer(admin, producto, 1)
    reponer(admin, otro, 2)
    admin.patch(f"/api/productos/{otro.id}/disponibilidad", json={"cantidad_disponible": 1})
    ayer = datetime.combine(hoy_negocio() - timedelta(days=1), datetime.min.time())
    db.session.add(MovimientoDisponibilidad(producto_id=otro.id, tipo="reinicio_diario",
                                            cantidad_anterior=4, cantidad_nueva=0, fecha=ayer))
    db.session.commit()

    pagina1 = admin.get("/api/disponibilidad/movimientos").get_json()
    assert pagina1["paginacion"] == {"pagina": 1, "paginas": 2, "total": 26}
    primero = pagina1["movimientos"][0]
    assert (primero["producto"], primero["tipo"], primero["cantidad_anterior"], primero["cantidad_nueva"],
            primero["diferencia"], primero["usuario"]) == ("Pan", "fijar", 2, 1, -1, "Laura")
    assert len(pagina1["movimientos"]) == 20
    assert {p["nombre"] for p in pagina1["productos"]} == {"Croissant", "Pan"}

    hoy = hoy_negocio().isoformat()
    de_hoy = admin.get(f"/api/disponibilidad/movimientos?fecha={hoy}").get_json()
    assert de_hoy["paginacion"]["total"] == 25
    filtrado = admin.get(f"/api/disponibilidad/movimientos?producto_id={otro.id}&tipo=reinicio_diario").get_json()
    assert [(m["tipo"], m["usuario"]) for m in filtrado["movimientos"]] == [("reinicio_diario", None)]
    assert admin.get("/api/disponibilidad/movimientos?tipo=otro").status_code == 400
    assert admin.get("/api/disponibilidad/movimientos?fecha=ayer").status_code == 400
    # Página fuera de rango: la última.
    assert admin.get("/api/disponibilidad/movimientos?pagina=99").get_json()["paginacion"]["pagina"] == 2
    assert usuario_admin

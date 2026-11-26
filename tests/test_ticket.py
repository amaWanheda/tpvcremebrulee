"""Ticket (comprobante) de una cuenta cobrada para impresora térmica."""

import os
import re

import pytest
from sqlalchemy import event

import app as modulo_app
from app import app, db
from models import Caja, Cuenta, Producto

from tests.test_anulacion_cobros import anular, cliente_de, cobrar
from tests.test_superadmin_crud import crear_usuario


# ---------- Utilidades ----------

def nuevo_cajero(nombre="Carla"):
    cajero = crear_usuario("Cajero", nombre=nombre)
    caja = Caja(apertura=10000, usuario_id=cajero.id)
    db.session.add(caja)
    db.session.commit()
    return cajero, cliente_de(cajero), caja


def producto(nombre="Croissant", precio=4000):
    nuevo = Producto(nombre=nombre, precio=precio, categoria="Panes")
    db.session.add(nuevo)
    db.session.commit()
    return nuevo


def cuenta_con(cliente, lineas, nombre="Mesa 4"):
    """lineas: [(producto, cantidad)] añadidas por la API."""
    cuenta_id = cliente.post("/api/cuentas", json={"nombre": nombre}).get_json()["cuenta"]["id"]
    for prod, cantidad in lineas:
        for _ in range(cantidad):
            assert cliente.post(f"/api/cuentas/{cuenta_id}/productos",
                                json={"producto_id": prod.id}).status_code == 200
    return db.session.get(Cuenta, cuenta_id)


def pagar(cliente, cuenta, efectivo=0, transferencia=0, tarjeta=0, recibido=None):
    respuesta = cliente.post(f"/api/cuentas/{cuenta.id}/confirmar", json={
        "pagos": {"Efectivo": efectivo, "Transferencia": transferencia, "Tarjeta": tarjeta},
        "efectivo_recibido": efectivo if recibido is None else recibido,
    })
    assert respuesta.status_code == 200, respuesta.get_json()


def ticket(cliente, cuenta_id, consulta=""):
    return cliente.get(f"/cuentas/{cuenta_id}/ticket{consulta}")


def texto(html):
    """Texto visible del ticket (sin etiquetas ni espacios repetidos)."""
    cuerpo = html[html.index("<main"):html.index("</main>")]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", cuerpo)).strip()


@pytest.fixture
def cobrada():
    cajero, cliente, caja = nuevo_cajero()
    croissant = producto()
    cafe = producto("Café americano", 3500)
    cuenta = cuenta_con(cliente, [(croissant, 2), (cafe, 1)])
    pagar(cliente, cuenta, efectivo=11500, recibido=20000)
    return {"cajero": cajero, "cliente": cliente, "caja": caja, "cuenta": db.session.get(Cuenta, cuenta.id)}


# ---------- Acceso ----------

def test_el_cajero_duenio_de_la_caja_ve_su_ticket(cobrada):
    respuesta = ticket(cobrada["cliente"], cobrada["cuenta"].id)
    assert respuesta.status_code == 200
    assert "data-ticket" in respuesta.get_data(as_text=True)


@pytest.mark.parametrize("rol", ["Administrador", "SuperAdmin"])
def test_admin_y_superadmin_ven_cualquier_ticket(cobrada, rol):
    assert ticket(cliente_de(crear_usuario(rol)), cobrada["cuenta"].id).status_code == 200


def test_otro_cajero_y_consulta_reciben_403(cobrada):
    _, otro, _ = nuevo_cajero("Otro")
    assert ticket(otro, cobrada["cuenta"].id).status_code == 403
    assert ticket(cliente_de(crear_usuario("Consulta")), cobrada["cuenta"].id).status_code == 403


def test_sin_sesion_va_al_login(cobrada):
    respuesta = app.test_client().get(f"/cuentas/{cobrada['cuenta'].id}/ticket")
    assert respuesta.status_code == 302
    assert respuesta.headers["Location"].endswith("/login")


def test_solo_cuentas_confirmadas_o_anuladas(cobrada):
    cliente = cobrada["cliente"]
    abierta = cuenta_con(cliente, [(producto("Pan", 800), 1)], "Abierta")
    cancelada = cuenta_con(cliente, [], "Cancelada")
    cliente.post(f"/api/cuentas/{cancelada.id}/cancelar")
    assert ticket(cliente, abierta.id).status_code == 404
    assert ticket(cliente, cancelada.id).status_code == 404
    assert ticket(cliente, 99999).status_code == 404


# ---------- Contenido ----------

def test_contenido_del_ticket(cobrada):
    cuenta = cobrada["cuenta"]
    html = ticket(cobrada["cliente"], cuenta.id).get_data(as_text=True)
    visible = texto(html)

    assert f"Comprobante N.º {cuenta.id}" in visible
    assert "Cajero Carla" in visible and "Cuenta Mesa 4" in visible
    assert re.search(r"\d{2}/\d{2}/\d{4} \d{1,2}:\d{2} [ap]\. m\.", visible)
    # Líneas: cantidad × nombre e importe; el unitario solo si cantidad > 1.
    assert "2 × Croissant $8.000 $4.000 c/u" in visible
    assert "1 × Café americano $3.500" in visible
    assert "$3.500 c/u" not in visible
    assert "TOTAL $11.500" in visible
    # Forma de pago: solo métodos con importe; efectivo con recibido y cambio.
    assert "Efectivo $11.500" in visible
    assert "Transferencia" not in visible and "Tarjeta" not in visible
    assert "Recibido $20.000" in visible and "Cambio $8.500" in visible
    assert "Gracias por tu visita" in visible
    assert "Este comprobante no es una factura ni un documento equivalente electrónico" in visible
    assert "ANULADO" not in visible and "TICKET DE PRUEBA" not in visible
    # Logo propio del ticket (negro sobre blanco), sin inversión.
    assert '<img class="logo" src="/static/img/logo-ticket.png"' in html
    assert "logo-invertido" not in html.split("</style>")[-1]


def test_logo_del_ticket_optimizado_para_termica():
    from PIL import Image

    with Image.open(os.path.join(app.static_folder, "img", "logo-ticket.png")) as logo:
        assert logo.width <= 800
        assert logo.mode in ("L", "RGB")  # sin transparencia
        assert "transparency" not in logo.info
    assert os.path.getsize(os.path.join(app.static_folder, "img", "logo-ticket.png")) <= 150 * 1024


def test_sin_logo_del_ticket_usa_el_de_la_app_invertido(monkeypatch):
    monkeypatch.setattr(modulo_app, "LOGO_TICKET", "img/no-existe.png")
    _, cliente, _ = nuevo_cajero()
    html = cliente.get("/ticket/prueba").get_data(as_text=True)
    assert '<img class="logo logo-invertido" src="/static/img/logo.png"' in html
    assert ".logo-invertido {" in html


@pytest.mark.parametrize("ancho, logo", [("58", "29mm"), ("80", "40mm")])
def test_ancho_del_logo_segun_papel(ancho, logo):
    _, cliente, _ = nuevo_cajero()
    html = cliente.get(f"/ticket/prueba?ancho={ancho}").get_data(as_text=True)
    assert f"--logo: {logo};" in html


def test_pago_mixto_y_sin_efectivo():
    _, cliente, _ = nuevo_cajero()
    croissant = producto()
    mixta = cuenta_con(cliente, [(croissant, 1)], "Mixta")
    pagar(cliente, mixta, efectivo=1000, tarjeta=3000)
    visible = texto(ticket(cliente, mixta.id).get_data(as_text=True))
    assert "Efectivo $1.000" in visible and "Tarjeta $3.000" in visible
    assert "Transferencia" not in visible
    assert "Recibido $1.000" in visible and "Cambio $0" in visible

    transferida = cuenta_con(cliente, [(croissant, 1)], "Transferencia")
    pagar(cliente, transferida, transferencia=4000)
    visible = texto(ticket(cliente, transferida.id).get_data(as_text=True))
    assert "Transferencia $4.000" in visible
    assert "Recibido" not in visible and "Cambio" not in visible


def test_cuenta_anulada_marcada_arriba_y_abajo_con_el_motivo(cobrada):
    admin = cliente_de(crear_usuario("Administrador"))
    assert anular(admin, cobrada["cuenta"].id, "Cliente devolvió el pedido").status_code == 200
    respuesta = ticket(cobrada["cliente"], cobrada["cuenta"].id)
    assert respuesta.status_code == 200
    visible = texto(respuesta.get_data(as_text=True))
    assert visible.count("ANULADO") == 2
    assert visible.startswith("ANULADO Motivo: Cliente devolvió el pedido")
    assert visible.count("Motivo: Cliente devolvió el pedido") == 2


def test_nombres_largos_se_escapan(cobrada):
    cliente = cobrada["cliente"]
    raro = producto('Torta <b>"especial"</b> de chocolate con arequipe y fresas', 9000)
    cuenta = cuenta_con(cliente, [(raro, 1)], "Mesa <script>")
    pagar(cliente, cuenta, tarjeta=9000)
    html = ticket(cliente, cuenta.id).get_data(as_text=True)
    assert "<b>" not in html[html.index("<main"):]
    assert "&lt;b&gt;" in html and "Mesa &lt;script&gt;" in html


def test_datos_del_negocio_vacios_no_se_imprimen(cobrada, monkeypatch):
    monkeypatch.setitem(modulo_app.DATOS_NEGOCIO_TICKET, "nit", "")
    monkeypatch.setitem(modulo_app.DATOS_NEGOCIO_TICKET, "telefono", "")
    visible = texto(ticket(cobrada["cliente"], cobrada["cuenta"].id).get_data(as_text=True))
    assert "NIT" not in visible and "Tel." not in visible

    monkeypatch.setitem(modulo_app.DATOS_NEGOCIO_TICKET, "nit", "900.123.456-7")
    monkeypatch.setitem(modulo_app.DATOS_NEGOCIO_TICKET, "telefono", "300 123 4567")
    visible = texto(ticket(cobrada["cliente"], cobrada["cuenta"].id).get_data(as_text=True))
    assert "NIT 900.123.456-7" in visible and "Tel. 300 123 4567" in visible


@pytest.mark.parametrize(("consulta", "ancho"), [
    ("", "80"), ("?ancho=80", "80"), ("?ancho=58", "58"), ("?ancho=100", "80"), ("?ancho=abc", "80"),
])
def test_ancho_del_papel(cobrada, consulta, ancho):
    html = ticket(cobrada["cliente"], cobrada["cuenta"].id, consulta).get_data(as_text=True)
    assert f'data-ancho="{ancho}"' in html
    assert f"--papel: {ancho}mm;" in html
    assert f"--letra: {'12px' if ancho == '58' else '13px'};" in html
    assert "@page" in html and "margin: 0" in html
    # Selector en pantalla (no sale en el papel).
    assert ".controles {\n            display: none !important;" in html or "display: none !important" in html
    assert 'aria-current="true">' + ancho + " mm" in html


# ---------- Tickets del turno ----------

def test_tickets_del_turno_solo_de_la_caja_abierta_propia(cobrada):
    cliente = cobrada["cliente"]
    croissant = producto("Pan", 800)
    anulada = cuenta_con(cliente, [(croissant, 1)], "Para anular")
    pagar(cliente, anulada, efectivo=800)
    anular(cliente_de(crear_usuario("Administrador")), anulada.id)
    abierta = cuenta_con(cliente, [(croissant, 1)], "Abierta")

    # Otro cajero, con su propia cuenta cobrada.
    _, otro, _ = nuevo_cajero("Otro")
    ajena = cuenta_con(otro, [(croissant, 1)], "Ajena")
    pagar(otro, ajena, tarjeta=800)

    # Una caja anterior ya cerrada del mismo cajero.
    vieja = Caja(apertura=0, usuario_id=cobrada["cajero"].id, abierta=False)
    db.session.add(vieja)
    db.session.flush()
    db.session.add(Cuenta(nombre="Turno anterior", usuario_id=cobrada["cajero"].id,
                          estado="confirmada", caja_id=vieja.id))
    db.session.commit()

    datos = cliente.get("/api/caja/tickets").get_json()
    assert datos["caja_abierta"] is True
    nombres = [c["nombre"] for c in datos["cuentas"]]
    assert nombres == ["Para anular", "Mesa 4"]  # la más reciente primero
    assert datos["cuentas"][0]["anulada"] is True and datos["cuentas"][1]["anulada"] is False
    assert datos["cuentas"][1]["total"] == 11500
    assert datos["cuentas"][1]["metodo_pago"] == "Efectivo"
    assert re.match(r"\d{1,2}:\d{2} [ap]\. m\.", datos["cuentas"][1]["hora"])
    assert abierta and ajena


def test_tickets_del_turno_sin_caja_abierta():
    cliente = cliente_de(crear_usuario("Cajero"))
    assert cliente.get("/api/caja/tickets").get_json() == {"ok": True, "caja_abierta": False, "cuentas": []}
    assert app.test_client().get("/api/caja/tickets").status_code == 401


# ---------- Ticket de prueba ----------

def test_ticket_de_prueba_sin_datos_reales():
    cajero, cliente, _ = nuevo_cajero()
    sentencias = []

    def registrar(_conn, _cursor, sentencia, *_):
        sentencias.append(sentencia.lower())

    event.listen(db.engine, "before_cursor_execute", registrar)
    try:
        respuesta = cliente.get("/ticket/prueba?ancho=58")
    finally:
        event.remove(db.engine, "before_cursor_execute", registrar)

    assert respuesta.status_code == 200
    visible = texto(respuesta.get_data(as_text=True))
    assert visible.count("TICKET DE PRUEBA") == 2
    assert "Este comprobante no es una factura" in visible
    assert 'data-ancho="58"' in respuesta.get_data(as_text=True)
    # Solo la comprobación de la sesión: ni cuentas, ni productos, ni cajas.
    for tabla in ("cuenta", "detalle_cuenta", "producto", "caja", "venta"):
        assert not any(re.search(rf"\b(from|join)\s+{tabla}\b", s) for s in sentencias), tabla
    assert cajero


def test_ticket_de_prueba_sin_sesion_va_al_login():
    respuesta = app.test_client().get("/ticket/prueba")
    assert respuesta.status_code == 302 and respuesta.headers["Location"].endswith("/login")


# ---------- Dónde se puede imprimir ----------

def test_caja_tiene_tickets_del_turno_y_confirmacion_de_cobro():
    _, cliente, _ = nuevo_cajero()
    html = cliente.get("/dashboard").get_data(as_text=True)
    assert 'id="abrirTicketsTurno"' in html and 'id="panelTicketsTurno"' in html
    assert 'data-barra-dispara="abrirTicketsTurno"' in html
    assert 'id="avisoCobro"' in html and "🖨️ Imprimir ticket" in html and ">Listo<" in html
    assert 'id="imprimirTicketPrueba"' in html and 'name="anchoTicket"' in html
    assert "js/ticket.js" in html


def test_supervision_puede_imprimir_desde_el_menu():
    cliente = cliente_de(crear_usuario("Administrador"))
    html = cliente.get("/supervision-cajas").get_data(as_text=True)
    assert 'data-accion="ticket"' in html
    assert "imprimirTicket(cuenta.id)" in html
    assert "js/ticket.js" in html

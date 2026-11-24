"""Acciones de la pantalla de Caja según su estado (abierta / cerrada)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app import app, db
from models import Caja, Cuenta, Gasto
from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


NODE = shutil.which("node")
APP_JS = Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"
ROLES_CAJA = ("Cajero", "Administrador", "SuperAdmin")
BOTONES = {
    "botonAbrirCaja": "cerrada",
    "botonCerrarCaja": "abierta",
    "botonGastoCaja": "abierta",
    "botonNuevaCuenta": "abierta",
}


# ---------- Backend: sigue rechazando sin caja abierta ----------

def cliente_con_rol(rol):
    usuario = crear_usuario(rol)
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)
    return usuario, cliente


def intentar_crear(cliente):
    cuenta = cliente.post("/api/cuentas", json={"nombre": "Mesa 1"})
    gasto = cliente.post("/api/gasto", json={
        "concepto": "Hielo", "categoria": "Otros", "valor": 1000,
    })
    return cuenta, gasto


@pytest.mark.parametrize("rol", ROLES_CAJA)
def test_sin_caja_no_se_crean_cuentas_ni_gastos(rol):
    _, cliente = cliente_con_rol(rol)

    cuenta, gasto = intentar_crear(cliente)

    assert cuenta.status_code == 400
    assert cuenta.get_json()["mensaje"] == "Debes abrir tu caja antes de crear una cuenta"
    assert gasto.status_code == 400
    assert gasto.get_json()["mensaje"] == "Debes abrir tu caja antes de registrar gastos"
    assert Cuenta.query.count() == 0
    assert Gasto.query.count() == 0


@pytest.mark.parametrize("rol", ROLES_CAJA)
def test_con_la_caja_cerrada_tampoco(rol):
    usuario, cliente = cliente_con_rol(rol)
    db.session.add(Caja(apertura=10000, usuario_id=usuario.id, abierta=False))
    db.session.commit()

    cuenta, gasto = intentar_crear(cliente)

    assert cuenta.status_code == 400
    assert gasto.status_code == 400
    assert Cuenta.query.count() == 0
    assert Gasto.query.count() == 0


@pytest.mark.parametrize("rol", ROLES_CAJA)
def test_con_la_caja_abierta_si(rol):
    usuario, cliente = cliente_con_rol(rol)
    db.session.add(Caja(apertura=10000, usuario_id=usuario.id))
    db.session.commit()

    cuenta, gasto = intentar_crear(cliente)

    assert cuenta.status_code == 200
    assert gasto.status_code == 200


# ---------- Plantilla: botones ocultos hasta conocer el estado ----------

@pytest.mark.parametrize("rol", ROLES_CAJA)
def test_dashboard_arranca_con_las_acciones_ocultas(rol):
    _, cliente = cliente_con_rol(rol)
    html = cliente.get("/dashboard").get_data(as_text=True)

    for boton_id, estado in BOTONES.items():
        etiqueta = re.search(rf'<button[^>]*id="{boton_id}"[^>]*>', html, re.S)
        assert etiqueta, boton_id
        etiqueta = etiqueta.group(0)
        assert f'data-acciones-caja="{estado}"' in etiqueta
        assert re.search(r"\shidden\s*>?", etiqueta), boton_id
    assert "Abre la caja para empezar a registrar cuentas." in html
    assert "botonAccionCaja" not in html


# ---------- JS: una sola función decide qué se ve ----------

def fuente(patron):
    codigo = APP_JS.read_text(encoding="utf-8")
    encontrada = re.search(patron, codigo, re.S | re.M)
    assert encontrada, patron
    return encontrada.group(0)


DOM_FALSO = """
const botones = %s.map(([id, estado]) => ({id, dataset: {accionesCaja: estado}, hidden: true}));
const panel = {dataset: {}};
const texto = {textContent: ""};
let cajaAbierta = null;
const document = {
    getElementById: (id) => id === "estadoCajaPanel" ? panel : id === "textoSinCuenta" ? texto : null,
    querySelectorAll: () => botones,
};
"""


def aplicar(estado):
    script = "\n".join([
        DOM_FALSO % json.dumps(list(BOTONES.items())),
        fuente(r"^const TEXTO_SIN_CUENTA_POR_ESTADO = \{.*?^\};"),
        fuente(r"^function aplicarEstadoCaja\(.*?^\}\r?$"),
        f"aplicarEstadoCaja({json.dumps(estado)});",
        "process.stdout.write(JSON.stringify({"
        "visibles: botones.filter(b => !b.hidden).map(b => b.id),"
        "estado: panel.dataset.estadoCaja, texto: texto.textContent, cajaAbierta}));",
    ])
    salida = subprocess.run([NODE, "-"], input=script, capture_output=True,
                            text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(salida.stdout)


@pytest.mark.skipif(NODE is None, reason="Node.js no está instalado")
@pytest.mark.parametrize(("estado", "visibles", "texto", "abierta"), [
    ("cerrada", ["botonAbrirCaja"],
     "Abre la caja para empezar a registrar cuentas.", False),
    ("abierta", ["botonCerrarCaja", "botonGastoCaja", "botonNuevaCuenta"],
     "Pulsa «Nueva cuenta» para empezar un pedido.", True),
    ("desconocida", [], "Abre la caja para empezar a registrar cuentas.", False),
    ("otra-cosa", [], "Abre la caja para empezar a registrar cuentas.", False),
])
def test_aplicar_estado_caja(estado, visibles, texto, abierta):
    resultado = aplicar(estado)
    assert resultado["visibles"] == visibles
    assert resultado["texto"] == texto
    assert resultado["cajaAbierta"] is abierta
    assert resultado["estado"] == (estado if estado in ("cerrada", "abierta") else "desconocida")

"""Lista de miembros del equipo (templates/usuarios.html): orden y buscador, con Node."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app import app
from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


NODE = shutil.which("node")
PLANTILLA = Path(__file__).resolve().parent.parent / "templates" / "usuarios.html"

requiere_node = pytest.mark.skipif(NODE is None, reason="Node.js no está instalado")


def fuente(nombre):
    codigo = PLANTILLA.read_text(encoding="utf-8")
    encontrada = re.search(
        rf"^(?:function {nombre}\(|const {nombre} =).*?^\}};?\r?$|^const {nombre} = \[.*?^\];\r?$",
        codigo,
        re.S | re.M,
    )
    assert encontrada, f"No se encontró {nombre} en usuarios.html"
    return encontrada.group(0)


def ejecutar(expresion, datos):
    script = "\n".join([
        fuente("ORDEN_ROLES"),
        fuente("ordenarMiembros"),
        fuente("normalizarBusquedaMiembro"),
        fuente("coincideMiembro"),
        "const datos = " + json.dumps(datos) + ";",
        "process.stdout.write(JSON.stringify(" + expresion + "));",
    ])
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


def miembro(nombre, rol, activo=True, archivado=False, usuario=None):
    return {
        "nombre": nombre,
        "usuario": usuario or nombre.lower().replace(" ", ""),
        "rol": rol,
        "activo": activo,
        "archivado": archivado,
    }


@requiere_node
def test_activos_primero_por_rol_y_nombre_e_inactivos_al_final():
    miembros = [
        miembro("Zoe", "Cajero"),
        miembro("Ana", "Consulta"),
        miembro("Beto", "Administrador", activo=False),
        miembro("Ángela", "Cajero"),
        miembro("Jefe", "SuperAdmin"),
        miembro("Carla", "Administrador"),
        miembro("Abel", "Cajero", activo=False, archivado=True),
        miembro("Diana", "Administrador"),
    ]
    orden = ejecutar("ordenarMiembros(datos).map(m => m.nombre)", miembros)
    assert orden == [
        "Jefe",
        "Carla", "Diana",
        "Ángela", "Zoe",
        "Ana",
        # Inactivos al final, también por rol y nombre.
        "Beto", "Abel",
    ]


@requiere_node
def test_ordenar_no_modifica_la_lista_original():
    miembros = [miembro("Zoe", "Cajero"), miembro("Ana", "SuperAdmin")]
    assert ejecutar(
        "(ordenarMiembros(datos), datos.map(m => m.nombre))", miembros
    ) == ["Zoe", "Ana"]


@requiere_node
@pytest.mark.parametrize(("consulta", "esperados"), [
    ("", ["José Pérez", "María Núñez", "Carlos"]),
    ("jose", ["José Pérez"]),
    ("PÉREZ", ["José Pérez"]),
    ("nunez", ["María Núñez"]),
    ("caja", ["Carlos"]),            # por @usuario
    ("  maria  ", ["María Núñez"]),
    ("xyz", []),
])
def test_buscador_por_nombre_o_usuario_sin_tildes_ni_mayusculas(consulta, esperados):
    miembros = [
        miembro("José Pérez", "Cajero", usuario="jperez"),
        miembro("María Núñez", "Consulta", usuario="mnunez"),
        miembro("Carlos", "Cajero", usuario="caja2"),
    ]
    resultado = ejecutar(
        "datos.miembros.filter(m => coincideMiembro(m, datos.consulta)).map(m => m.nombre)",
        {"miembros": miembros, "consulta": consulta},
    )
    assert resultado == esperados


@pytest.mark.parametrize("rol", ["SuperAdmin", "Administrador"])
def test_pagina_tiene_boton_y_modal_de_alta_y_lista_principal(rol):
    usuario = crear_usuario(rol)
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)
    html = cliente.get("/usuarios").get_data(as_text=True)

    assert "+ Nuevo miembro" in html
    assert 'id="modalNuevoMiembro"' in html
    # El formulario vive dentro del modal, no en la página.
    modal = html[html.index('id="modalNuevoMiembro"'):]
    assert 'id="formularioUsuario"' in modal
    # La lista va antes del modal de alta.
    assert html.index('id="tablaUsuarios"') < html.index('id="modalNuevoMiembro"')
    assert html.index('id="tarjetasUsuarios"') < html.index('id="modalNuevoMiembro"')
    # Solo el SuperAdmin puede crear administradores (regla existente).
    selector_rol = modal[modal.index('id="rolNuevo"'):modal.index("</select>")]
    tiene_admin = 'value="Administrador"' in selector_rol
    assert tiene_admin is (rol == "SuperAdmin")

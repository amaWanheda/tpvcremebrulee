from datetime import datetime, timedelta

import pytest

from app import app, db
from hora_negocio import ahora_negocio
from models import Cuenta, DetalleCuenta, Producto

from tests.test_superadmin_crud import crear_usuario, iniciar_sesion


URL = "/api/productos/mas-vendidos"


def cliente_de(usuario):
    cliente = app.test_client()
    iniciar_sesion(cliente, usuario)
    return cliente


def crear_producto(nombre, activo=True, precio=1000):
    producto = Producto(
        nombre=nombre,
        precio=precio,
        categoria="Panes",
        activo=activo,
    )
    db.session.add(producto)
    db.session.commit()
    return producto


def registrar_cuenta(usuario, lineas, estado="confirmada", hace_dias=1):
    """Cuenta con sus detalles; lineas = [(producto, cantidad), ...]."""
    cuenta = Cuenta(
        nombre="Mesa",
        usuario_id=usuario.id,
        estado=estado,
        fecha_cierre=(
            ahora_negocio() - timedelta(days=hace_dias)
            if estado != "abierta"
            else None
        ),
    )
    db.session.add(cuenta)
    db.session.flush()
    for producto, cantidad in lineas:
        db.session.add(DetalleCuenta(
            cuenta_id=cuenta.id,
            producto_id=producto.id,
            producto_nombre=producto.nombre,
            precio_unitario=producto.precio,
            cantidad=cantidad,
        ))
    db.session.commit()
    return cuenta


def nombres(respuesta):
    assert respuesta.status_code == 200, respuesta.get_json()
    return [producto["nombre"] for producto in respuesta.get_json()]


def test_sin_sesion_da_401():
    assert app.test_client().get(URL).status_code == 401


@pytest.mark.parametrize("rol", ["Cajero", "Administrador", "SuperAdmin", "Consulta"])
def test_responde_a_cualquier_usuario_con_sesion(rol):
    respuesta = cliente_de(crear_usuario(rol)).get(URL)
    assert respuesta.status_code == 200
    assert respuesta.get_json() == []


def test_ordena_por_unidades_y_suma_varias_cuentas():
    cajero = crear_usuario("Cajero")
    croissant = crear_producto("Croissant", precio=4000)
    cafe = crear_producto("Café con leche", precio=3500)
    pan = crear_producto("Pan")

    registrar_cuenta(cajero, [(croissant, 2), (cafe, 3)])
    registrar_cuenta(cajero, [(croissant, 4), (pan, 1)])
    # Dos líneas del mismo producto en una cuenta se suman.
    registrar_cuenta(cajero, [(cafe, 1), (cafe, 1)])

    respuesta = cliente_de(cajero).get(URL)

    assert nombres(respuesta) == ["Croissant", "Café con leche", "Pan"]
    datos = respuesta.get_json()
    assert [producto["unidades"] for producto in datos] == [6, 5, 1]
    assert datos[0] == {
        "id": croissant.id,
        "nombre": "Croissant",
        "precio": 4000,
        "categoria": "Panes",
        "imagen_url": datos[0]["imagen_url"],
        "unidades": 6,
        "ilimitado": True,
        "cantidad_disponible": 0,
        "reinicio_diario": False,
        "agotado": False,
        "aviso_abierto": False,
    }
    assert datos[0]["imagen_url"]


def test_limita_a_ocho_productos():
    cajero = crear_usuario("Cajero")
    productos = [crear_producto(f"Producto {indice:02d}") for indice in range(10)]
    registrar_cuenta(cajero, [
        (producto, indice + 1)
        for indice, producto in enumerate(productos)
    ])

    resultado = nombres(cliente_de(cajero).get(URL))

    assert len(resultado) == 8
    # Los de más unidades primero; los dos que menos venden quedan fuera.
    assert resultado == [f"Producto {indice:02d}" for indice in range(9, 1, -1)]


@pytest.mark.parametrize("estado", ["anulada", "cancelada", "abierta", "transferida"])
def test_solo_cuentan_cuentas_confirmadas(estado):
    cajero = crear_usuario("Cajero")
    croissant = crear_producto("Croissant")
    pan = crear_producto("Pan")

    registrar_cuenta(cajero, [(pan, 1)])
    registrar_cuenta(cajero, [(croissant, 50)], estado=estado)

    assert nombres(cliente_de(cajero).get(URL)) == ["Pan"]


def test_excluye_productos_inactivos():
    cajero = crear_usuario("Cajero")
    activo = crear_producto("Pan")
    inactivo = crear_producto("Rosca de temporada", activo=False)

    registrar_cuenta(cajero, [(activo, 1), (inactivo, 20)])

    assert nombres(cliente_de(cajero).get(URL)) == ["Pan"]


def test_excluye_ventas_de_hace_mas_de_30_dias():
    cajero = crear_usuario("Cajero")
    reciente = crear_producto("Pan")
    antiguo = crear_producto("Croissant")

    registrar_cuenta(cajero, [(reciente, 1)], hace_dias=29)
    registrar_cuenta(cajero, [(antiguo, 40)], hace_dias=31)

    assert nombres(cliente_de(cajero).get(URL)) == ["Pan"]


def test_hace_una_sola_consulta():
    from sqlalchemy import event

    cajero = crear_usuario("Cajero")
    productos = [crear_producto(f"Producto {indice}") for indice in range(5)]
    registrar_cuenta(cajero, [(producto, 1) for producto in productos])
    cliente = cliente_de(cajero)

    consultas = []

    def contar(conn, cursor, sentencia, *args):
        if "detalle_cuenta" in sentencia:
            consultas.append(sentencia)

    event.listen(db.engine, "before_cursor_execute", contar)
    try:
        assert len(nombres(cliente.get(URL))) == 5
    finally:
        event.remove(db.engine, "before_cursor_execute", contar)

    assert len(consultas) == 1

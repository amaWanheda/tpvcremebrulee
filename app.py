import hmac
import json
import os
import secrets
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import wraps
from math import isfinite
from urllib.parse import urlencode

from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, session, url_for
from sqlalchemy import and_, case, func, inspect, literal, or_, text, union_all, update
from sqlalchemy.dialects.postgresql import insert as insertar_postgresql
from sqlalchemy.dialects.sqlite import insert as insertar_sqlite
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import aliased
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

from hora_negocio import ZONA_HORARIA_NEGOCIO, ahora_negocio, hoy_negocio
from configuracion_bd import normalizar_url_base_datos
from calendario_conteo import (
    DIAS_DE_GRACIA,
    apertura as apertura_quincena,
    fecha_corte,
    nombre_quincena,
    quincena_de,
    quincena_mas_cercana,
    siguiente_quincena,
    texto_dias,
)
from almacenamiento_imagenes import (
    ErrorAlmacenamiento,
    ImagenNoValida,
    eliminar_imagen_producto,
    procesar_imagen_producto,
    subir_imagen_producto,
)
from almacenamiento_comprobantes import (
    MAXIMO_COMPROBANTES,
    PREFIJO_URL_LOCAL,
    RUTA_VALIDA as RUTA_COMPROBANTE_VALIDA,
    TAMANO_MAXIMO_PDF,
    TAMANO_MAXIMO_PETICION,
    TAMANO_MAXIMO_TOTAL,
    ComprobanteNoValido,
    eliminar_comprobantes,
    subir_comprobante,
    validar_comprobantes,
)
from models import (
    AjusteInventario,
    Auditoria,
    AvisoDisponibilidad,
    Caja,
    Compra,
    CompraComprobante,
    CompraDocumento,
    ConciliacionFondo,
    ConteoInventario,
    ConteoInventarioArticulo,
    ConteoInventarioLinea,
    Consumo,
    Cuenta,
    DetalleCuenta,
    EntradaFondo,
    Gasto,
    Inventario,
    MovimientoDisponibilidad,
    MovimientoFondo,
    Producto,
    TransferenciaCuenta,
    TransferenciaFondo,
    Usuario,
    Venta,
    VersionSesionUsuario,
    db,
)

app = Flask(__name__)

secret_key = os.environ.get("SECRET_KEY", "").strip()
if (
    len(secret_key) < 32
    or secret_key == "clave-local-solo-desarrollo"
):
    raise RuntimeError(
        "Configura SECRET_KEY con al menos 32 caracteres aleatorios."
    )

app.config.update(
    SECRET_KEY=secret_key,
    # Imagen de 2 MB + campos del formulario; el límite real de la imagen
    # se valida aparte en almacenamiento_imagenes.
    MAX_CONTENT_LENGTH=3 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get(
        "SESSION_COOKIE_SECURE",
        "true"
    ).lower() in {
        "1",
        "true",
        "yes"
    }
)

CATEGORIAS_FONDO = (
    "Nomina",
    "Alquiler",
    "Servicios",
    "Proveedores",
    "Equipos",
    "Retiro de ganancias",
    "Impuestos",
    "Otros"
)

CATEGORIAS_GASTO_CAJA = (
    "Alimentación",
    "Insumos",
    "Transporte",
    "Mantenimiento",
    "Servicios",
    "Otros"
)

CATEGORIAS_ENTRADA_FONDO = (
    "Inversión de capital",
    "Aporte de socio",
    "Préstamo",
    "Otros ingresos"
)

UBICACIONES_FONDO = ("Efectivo", "Banco")
# Compras de inventario: desde este total la foto o el PDF de la factura es
# obligatorio. Único sitio; el frontend lo recibe de la plantilla.
COMPROBANTE_OBLIGATORIO_DESDE = 50000
MAXIMO_LINEAS_COMPRA = 50

# Etiquetas de los motivos de AjusteInventario (historial). Hoy solo el
# conteo crea ajustes ("conteo_fisico"); el resto son de ajustes manuales
# anteriores, que se siguen mostrando.
MOTIVOS_AJUSTE = {
    "conteo_fisico": "Conteo físico",
    "merma_vencimiento": "Merma o vencimiento",
    "dano": "Daño",
    "consumo_interno": "Consumo interno",
    "correccion_error": "Corrección de error",
    "carga_inicial": "Carga inicial",
    "anterior": "Otro (anterior)",
}
MENSAJE_AJUSTE_DESHABILITADO = (
    "El stock se corrige con el conteo quincenal; las compras se registran "
    "en «Nueva compra»"
)
MENSAJE_CREAR_ARTICULO_DESHABILITADO = (
    "Los artículos nuevos se crean registrando su compra en «Nueva compra»"
)
MENSAJE_PERIODO_CERRADO = (
    "Ese periodo ya se contó; la diferencia se corregirá en el próximo conteo"
)
MOTIVO_ANULACION_MINIMO = 10
MOTIVO_ANULACION_MAXIMO = 250
# Conteo adelantado por el SuperAdmin: comentario obligatorio.
COMENTARIO_CONTEO_FORZADO_MINIMO = 10
COMENTARIO_CONTEO_FORZADO_MAXIMO = 250
MENSAJE_CASILLA_COMPRAS = (
    "Marca «He comprobado que todas las compras de esta quincena están "
    "registradas» antes de aplicar el conteo"
)
# Aviso (no bloquea) si el precio unitario de una línea se aleja más de esto
# del precio actual del artículo.
VARIACION_PRECIO_AVISO = 50
# Unidades que se cuentan en enteros.
UNIDADES_ENTERAS = ("und", "unidad", "unidades", "u")
MENSAJE_UNICO_SUPERADMIN = "Solo puede existir un SuperAdmin"
MAXIMO_UNIDADES_LINEA_CUENTA = 999
# Denominaciones de pesos colombianos aceptadas en el conteo del cierre.
DENOMINACIONES_EFECTIVO = (
    100000, 50000, 20000, 10000, 5000, 2000,  # billetes
    1000, 500, 200, 100, 50,                  # monedas
)
MAXIMO_UNIDADES_DENOMINACION = 10000
METODOS_VENTA_FONDO = ("Efectivo", "Transferencia", "Tarjeta")
CENTAVOS = Decimal("0.01")

# Disponibilidad de productos de la carta. El umbral se expone a las
# plantillas (umbral_pocas_unidades) para que el frontend no lo repita.
UMBRAL_POCAS_UNIDADES = 3
MAXIMO_CANTIDAD_DISPONIBLE = 100000
CAMPOS_DISPONIBILIDAD = ("ilimitado", "cantidad_disponible", "reinicio_diario")
MAXIMO_REPOSICION = 999
# Movimientos que "cargan" el producto hoy (para "Por cargar hoy").
TIPOS_CARGA_DISPONIBILIDAD = ("reponer", "fijar", "cambio_modo")
TIPOS_MOVIMIENTO_DISPONIBILIDAD = (
    "reponer", "fijar", "cambio_modo", "reinicio_diario"
)
MOVIMIENTOS_DISPONIBILIDAD_POR_PAGINA = 20

# "Ahora" y "hoy" vienen siempre de hora_negocio (America/Bogota), nunca de
# la hora del servidor: ZONA_HORARIA_NEGOCIO, ahora_negocio y hoy_negocio.


def obtener_json_dict():

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return None

    return data


def roles_required(*roles):

    def decorar(funcion):

        @wraps(funcion)
        def protegida(*args, **kwargs):
            usuario_id = session.get("usuario_id")
            if usuario_id is None:
                return jsonify({
                    "ok": False,
                    "mensaje": "Sesión no iniciada"
                }), 401

            usuario = db.session.get(Usuario, usuario_id)
            if not usuario or not usuario.activo:
                session.clear()
                return jsonify({
                    "ok": False,
                    "mensaje": "La sesión ya no es válida"
                }), 401

            version = db.session.get(
                VersionSesionUsuario,
                usuario.id
            )
            token_sesion = session.get("auth_token", "")
            if (
                not version
                or not isinstance(token_sesion, str)
                or not secrets.compare_digest(
                    token_sesion,
                    version.token
                )
            ):
                session.clear()
                return jsonify({
                    "ok": False,
                    "mensaje": "La sesión ya no es válida"
                }), 401

            if usuario.rol not in roles:
                return jsonify({
                    "ok": False,
                    "mensaje": "No autorizado"
                }), 403

            session["usuario"] = usuario.usuario
            session["nombre"] = usuario.nombre or usuario.usuario
            session["rol"] = usuario.rol
            return funcion(*args, **kwargs)

        return protegida

    return decorar


def snapshot_modelo(modelo, campos):

    valores = {}
    for campo in campos:
        valor = getattr(modelo, campo)
        if isinstance(valor, (datetime, date)):
            valor = valor.isoformat()
        valores[campo] = valor
    return valores


def registrar_auditoria(
    entidad,
    entidad_id,
    accion,
    anteriores=None,
    nuevos=None,
    motivo=None
):
    db.session.add(Auditoria(
        usuario_id=session["usuario_id"],
        entidad=entidad,
        entidad_id=str(entidad_id),
        accion=accion,
        valores_anteriores=anteriores,
        valores_nuevos=nuevos,
        motivo=motivo
    ))


def nombre_usuario(usuario_id):

    if usuario_id is None:
        return "-"
    usuario = db.session.get(Usuario, usuario_id)
    return usuario.usuario if usuario else "Usuario no disponible"


def ultimas_correcciones_pago(cuenta_ids):
    """Última corrección de medios de pago de cada cuenta (de Auditoria)."""

    if not cuenta_ids:
        return {}
    registros = Auditoria.query.filter(
        Auditoria.entidad == "cuenta",
        Auditoria.accion == ACCION_CORREGIR_MEDIOS_PAGO,
        Auditoria.entidad_id.in_([str(cuenta_id) for cuenta_id in cuenta_ids])
    ).order_by(
        Auditoria.fecha,
        Auditoria.id
    ).all()
    correcciones = {}
    for registro in registros:
        # Orden ascendente: la última sobrescribe a las anteriores.
        correcciones[int(registro.entidad_id)] = {
            "fecha": registro.fecha.strftime("%d/%m/%Y %H:%M"),
            "usuario": nombre_usuario(registro.usuario_id),
            "motivo": registro.motivo or ""
        }
    return correcciones


def rotar_version_sesion(usuario_id):

    version = db.session.get(
        VersionSesionUsuario,
        usuario_id
    )
    if version is None:
        version = VersionSesionUsuario(
            usuario_id=usuario_id,
            token=secrets.token_urlsafe(32)
        )
        db.session.add(version)
    else:
        version.token = secrets.token_urlsafe(32)
    return version


def puede_administrar_usuario(usuario):

    actor = db.session.get(
        Usuario,
        session.get("usuario_id")
    )

    if not actor or not actor.activo:
        return False

    if actor.rol == "SuperAdmin":
        return True

    return (
        actor.rol == "Administrador"
        and (
            usuario.id == actor.id
            or usuario.rol in ["Cajero", "Consulta"]
        )
    )


def parsear_desglose_efectivo(desglose):
    """Valida el conteo por denominaciones y devuelve (desglose, total).

    El desglose devuelto solo contiene las denominaciones con cantidad > 0,
    con claves de texto ordenadas de mayor a menor. El total lo calcula
    siempre el servidor.
    """

    if not isinstance(desglose, dict):
        raise ValueError("El desglose del efectivo no es válido")

    permitidas = {str(valor): valor for valor in DENOMINACIONES_EFECTIVO}
    cantidades = {}

    for clave, cantidad in desglose.items():
        clave_texto = str(clave).strip()
        if clave_texto not in permitidas:
            raise ValueError(f"La denominación {clave_texto} no es válida")
        if clave_texto in cantidades:
            raise ValueError(f"La denominación {clave_texto} está repetida")
        if isinstance(cantidad, bool) or not isinstance(cantidad, int):
            raise ValueError(
                f"La cantidad de ${permitidas[clave_texto]:,} debe ser un número entero"
                .replace(",", ".")
            )
        if cantidad < 0 or cantidad > MAXIMO_UNIDADES_DENOMINACION:
            raise ValueError(
                f"La cantidad de ${permitidas[clave_texto]:,} debe estar entre 0 y "
                f"{MAXIMO_UNIDADES_DENOMINACION:,}".replace(",", ".")
            )
        cantidades[clave_texto] = cantidad

    normalizado = {
        str(valor): cantidades[str(valor)]
        for valor in DENOMINACIONES_EFECTIVO
        if cantidades.get(str(valor), 0) > 0
    }
    total = sum(int(clave) * cantidad for clave, cantidad in normalizado.items())

    return normalizado, total


# Ventana alrededor de Cuenta.fecha_cierre en la que confirmar_cuenta() crea
# sus filas Venta (mismo request: se insertan milisegundos después).
VENTANA_VENTAS_CUENTA_ANTES = timedelta(seconds=2)
VENTANA_VENTAS_CUENTA_DESPUES = timedelta(seconds=10)


def rellenar_cuenta_id_ventas():
    """Asocia ventas antiguas (metodo_pago "Cuenta") con su cuenta.

    Best-effort y solo cuando la coincidencia es inequívoca:
    - misma caja y fecha de la venta dentro de la ventana de fecha_cierre;
    - ninguna de esas ventas es candidata también de otra cuenta;
    - los productos y precios de las ventas coinciden exactamente
      (mismas unidades) con los detalles de la cuenta.
    Las demás ventas se quedan con cuenta_id NULL. Devuelve cuántas se
    asociaron. Equivale a migrations/2026_11_23_anulacion_cobros.sql.
    """

    cuentas = Cuenta.query.filter(
        Cuenta.estado.in_(("confirmada", "anulada")),
        Cuenta.fecha_cierre.isnot(None),
        Cuenta.caja_id.isnot(None)
    ).all()
    if not cuentas:
        return 0

    ventas_por_caja = defaultdict(list)
    for venta in Venta.query.filter(
        Venta.metodo_pago == "Cuenta",
        Venta.cuenta_id.is_(None),
        Venta.fecha.isnot(None)
    ):
        ventas_por_caja[venta.caja_id].append(venta)

    candidatas = {}
    cuentas_por_venta = Counter()
    for cuenta in cuentas:
        desde = cuenta.fecha_cierre - VENTANA_VENTAS_CUENTA_ANTES
        hasta = cuenta.fecha_cierre + VENTANA_VENTAS_CUENTA_DESPUES
        candidatas[cuenta.id] = [
            venta
            for venta in ventas_por_caja.get(cuenta.caja_id, ())
            if desde <= venta.fecha <= hasta
        ]
        cuentas_por_venta.update(venta.id for venta in candidatas[cuenta.id])

    esperado = defaultdict(Counter)
    for cuenta_id, nombre, precio, cantidad in db.session.query(
        DetalleCuenta.cuenta_id,
        DetalleCuenta.producto_nombre,
        DetalleCuenta.precio_unitario,
        DetalleCuenta.cantidad
    ).filter(
        DetalleCuenta.cuenta_id.in_(list(candidatas))
    ):
        esperado[cuenta_id][(nombre, precio)] += cantidad

    asociadas = 0
    for cuenta_id, ventas in candidatas.items():
        if not ventas or any(cuentas_por_venta[v.id] > 1 for v in ventas):
            continue
        encontrado = Counter((venta.producto, venta.precio) for venta in ventas)
        if encontrado != esperado.get(cuenta_id):
            continue
        for venta in ventas:
            venta.cuenta_id = cuenta_id
        asociadas += len(ventas)

    db.session.commit()
    return asociadas


def parsear_float(valor, nombre_campo, *, minimo=None):

    try:
        numero = float(valor)
    except (TypeError, ValueError):
        raise ValueError(f"{nombre_campo} no es válido")

    if not isfinite(numero):
        raise ValueError(f"{nombre_campo} no es válido")

    if minimo is not None and numero < minimo:
        raise ValueError(f"{nombre_campo} debe ser mayor o igual a {minimo}")

    return numero


def decimal_fondo(valor):

    if valor is None:
        return Decimal("0.00")

    try:
        numero = Decimal(str(valor))
        if not numero.is_finite():
            raise ValueError("Hay un importe histórico no finito en el Fondo")
        return numero.quantize(
            CENTAVOS,
            rounding=ROUND_HALF_UP
        )
    except InvalidOperation as exc:
        raise ValueError("Hay un importe histórico no válido en el Fondo") from exc


def parsear_decimal_fondo(valor, nombre_campo, *, minimo=None):

    if isinstance(valor, bool):
        raise ValueError(f"{nombre_campo} no es válido")  # noqa: TRY004

    try:
        numero = Decimal(str(valor)).quantize(
            CENTAVOS,
            rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{nombre_campo} no es válido")

    if not numero.is_finite():
        raise ValueError(f"{nombre_campo} no es válido")

    if minimo is not None and numero < minimo:
        raise ValueError(f"{nombre_campo} debe ser mayor o igual a {minimo}")

    return numero


def valor_json_fondo(valor):
    return float(decimal_fondo(valor))


def en_rango_fondo(fecha_movimiento, desde=None, hasta_exclusivo=None):

    if fecha_movimiento is None:
        return False

    return (
        (desde is None or fecha_movimiento >= desde)
        and (
            hasta_exclusivo is None
            or fecha_movimiento < hasta_exclusivo
        )
    )


def obtener_cuentas_confirmadas_fondo(desde=None, hasta_exclusivo=None):

    cuentas = Cuenta.query.filter_by(
        estado="confirmada"
    ).all()

    ids_sin_desglose = [
        cuenta.id
        for cuenta in cuentas
        if (
            cuenta.pago_efectivo is None
            and cuenta.pago_transferencia is None
            and cuenta.pago_tarjeta is None
        )
    ]

    totales_detalle = {}
    if ids_sin_desglose:
        detalles = db.session.query(
            DetalleCuenta.cuenta_id,
            DetalleCuenta.precio_unitario,
            DetalleCuenta.cantidad
        ).filter(
            DetalleCuenta.cuenta_id.in_(ids_sin_desglose)
        ).all()

        for cuenta_id, precio_unitario, cantidad in detalles:
            importe = decimal_fondo(
                Decimal(str(precio_unitario)) *
                Decimal(str(cantidad))
            )
            totales_detalle[cuenta_id] = (
                totales_detalle.get(cuenta_id, Decimal("0.00")) +
                importe
            )

    resultado = []
    for cuenta in cuentas:
        fecha_movimiento = cuenta.fecha_cierre or cuenta.fecha_creacion
        if not en_rango_fondo(fecha_movimiento, desde, hasta_exclusivo):
            continue

        pagos = (
            cuenta.pago_efectivo,
            cuenta.pago_transferencia,
            cuenta.pago_tarjeta
        )
        if any(valor is not None for valor in pagos):
            efectivo = decimal_fondo(cuenta.pago_efectivo)
            banco = (
                decimal_fondo(cuenta.pago_transferencia) +
                decimal_fondo(cuenta.pago_tarjeta)
            )
            sin_clasificar = Decimal("0.00")
        else:
            total_legacy = totales_detalle.get(
                cuenta.id,
                Decimal("0.00")
            )
            efectivo = (
                total_legacy
                if cuenta.metodo_pago == "Efectivo"
                else Decimal("0.00")
            )
            banco = (
                total_legacy
                if cuenta.metodo_pago in ("Transferencia", "Tarjeta")
                else Decimal("0.00")
            )
            sin_clasificar = (
                total_legacy
                if cuenta.metodo_pago not in (
                    "Efectivo",
                    "Transferencia",
                    "Tarjeta"
                )
                else Decimal("0.00")
            )

        resultado.append({
            "id": cuenta.id,
            "nombre": cuenta.nombre,
            "fecha": fecha_movimiento,
            "caja_id": cuenta.caja_id,
            "usuario_id": cuenta.usuario_id,
            "efectivo": efectivo,
            "banco": banco,
            "sin_clasificar": sin_clasificar
        })

    return resultado


def compra_vigente():
    """Condición: la línea Compra no pertenece a una compra anulada."""

    return or_(
        Compra.compra_documento_id.is_(None),
        Compra.compra_documento_id.in_(
            db.session.query(CompraDocumento.id).filter(
                CompraDocumento.estado != "anulada"
            )
        )
    )


def componentes_fondo(desde=None, hasta_exclusivo=None):

    ventas_directas = db.session.query(
        Venta.metodo_pago,
        Venta.precio
    ).filter(
        Venta.metodo_pago.in_(METODOS_VENTA_FONDO)
    )
    if desde is not None:
        ventas_directas = ventas_directas.filter(Venta.fecha >= desde)
    if hasta_exclusivo is not None:
        ventas_directas = ventas_directas.filter(
            Venta.fecha < hasta_exclusivo
        )

    ventas_efectivo = Decimal("0.00")
    ventas_banco = Decimal("0.00")
    for metodo, importe in ventas_directas.all():
        if metodo == "Efectivo":
            ventas_efectivo += decimal_fondo(importe)
        else:
            ventas_banco += decimal_fondo(importe)

    cuentas = obtener_cuentas_confirmadas_fondo(
        desde,
        hasta_exclusivo
    )
    ventas_efectivo += sum(
        (cuenta["efectivo"] for cuenta in cuentas),
        Decimal("0.00")
    )
    ventas_banco += sum(
        (cuenta["banco"] for cuenta in cuentas),
        Decimal("0.00")
    )
    ventas_sin_clasificar = sum(
        (cuenta["sin_clasificar"] for cuenta in cuentas),
        Decimal("0.00")
    )

    gastos_query = db.session.query(Gasto.valor)
    if desde is not None:
        gastos_query = gastos_query.filter(Gasto.fecha >= desde)
    if hasta_exclusivo is not None:
        gastos_query = gastos_query.filter(Gasto.fecha < hasta_exclusivo)
    gastos_caja = sum(
        (decimal_fondo(row[0]) for row in gastos_query.all()),
        Decimal("0.00")
    )

    movimientos_query = db.session.query(
        MovimientoFondo.origen_fondo,
        MovimientoFondo.valor
    )
    if desde is not None:
        movimientos_query = movimientos_query.filter(
            MovimientoFondo.fecha >= desde
        )
    if hasta_exclusivo is not None:
        movimientos_query = movimientos_query.filter(
            MovimientoFondo.fecha < hasta_exclusivo
        )
    salidas_manuales = {
        "Efectivo": Decimal("0.00"),
        "Banco": Decimal("0.00")
    }
    for origen, importe in movimientos_query.all():
        if origen in salidas_manuales:
            salidas_manuales[origen] += decimal_fondo(importe)

    entradas_query = db.session.query(
        EntradaFondo.destino_fondo,
        EntradaFondo.valor
    )
    if desde is not None:
        entradas_query = entradas_query.filter(
            EntradaFondo.fecha >= desde
        )
    if hasta_exclusivo is not None:
        entradas_query = entradas_query.filter(
            EntradaFondo.fecha < hasta_exclusivo
        )
    entradas_manuales = {
        "Efectivo": Decimal("0.00"),
        "Banco": Decimal("0.00")
    }
    for destino, importe in entradas_query.all():
        if destino in entradas_manuales:
            entradas_manuales[destino] += decimal_fondo(importe)

    compras_query = db.session.query(
        Compra.metodo_pago,
        Compra.precio
    ).filter(compra_vigente())
    if desde is not None:
        compras_query = compras_query.filter(Compra.fecha >= desde)
    if hasta_exclusivo is not None:
        compras_query = compras_query.filter(
            Compra.fecha < hasta_exclusivo
        )
    compras = {
        "Efectivo": Decimal("0.00"),
        "Banco": Decimal("0.00")
    }
    for metodo, importe in compras_query.all():
        if metodo in compras:
            compras[metodo] += decimal_fondo(importe)

    transferencias_query = db.session.query(
        TransferenciaFondo.origen,
        TransferenciaFondo.destino,
        TransferenciaFondo.valor
    )
    if desde is not None:
        transferencias_query = transferencias_query.filter(
            TransferenciaFondo.fecha >= desde
        )
    if hasta_exclusivo is not None:
        transferencias_query = transferencias_query.filter(
            TransferenciaFondo.fecha < hasta_exclusivo
        )
    transferencias = {
        "Efectivo": {"entrada": Decimal("0.00"), "salida": Decimal("0.00")},
        "Banco": {"entrada": Decimal("0.00"), "salida": Decimal("0.00")}
    }
    for origen, destino, importe in transferencias_query.all():
        importe = decimal_fondo(importe)
        transferencias[origen]["salida"] += importe
        transferencias[destino]["entrada"] += importe

    salidas_efectivo = (
        gastos_caja +
        salidas_manuales["Efectivo"] +
        compras["Efectivo"]
    )
    salidas_banco = (
        salidas_manuales["Banco"] +
        compras["Banco"]
    )
    efectivo = (
        ventas_efectivo +
        entradas_manuales["Efectivo"] -
        salidas_efectivo -
        transferencias["Efectivo"]["salida"] +
        transferencias["Efectivo"]["entrada"]
    )
    banco = (
        ventas_banco +
        entradas_manuales["Banco"] -
        salidas_banco -
        transferencias["Banco"]["salida"] +
        transferencias["Banco"]["entrada"]
    )

    return {
        "ventas_efectivo": ventas_efectivo,
        "ventas_banco": ventas_banco,
        "ventas_sin_clasificar": ventas_sin_clasificar,
        "gastos_caja": gastos_caja,
        "salidas_manuales": salidas_manuales,
        "entradas_manuales": entradas_manuales,
        "entradas": (
            entradas_manuales["Efectivo"] +
            entradas_manuales["Banco"]
        ),
        "compras": compras,
        "transferencias": transferencias,
        "salidas_efectivo": salidas_efectivo,
        "salidas_banco": salidas_banco,
        "ventas": ventas_efectivo + ventas_banco,
        "salidas": salidas_efectivo + salidas_banco,
        "efectivo": efectivo,
        "banco": banco,
        "total": efectivo + banco
    }


def bloquear_operacion_fondo():

    dialecto = db.engine.dialect.name
    if dialecto == "postgresql":
        db.session.execute(
            text("SELECT pg_advisory_xact_lock(670819)")
        )
    elif dialecto == "sqlite":
        db.session.execute(text("BEGIN IMMEDIATE"))


def saldo_insuficiente_fondo(ubicacion, valor):
    """Devuelve un mensaje si `ubicacion` no cubre `valor`; None si alcanza.

    Debe llamarse después de bloquear_operacion_fondo().
    """

    saldo = componentes_fondo()[ubicacion.lower()]
    if decimal_fondo(valor) <= saldo:
        return None

    disponible = formato_dinero(saldo)
    if ubicacion == "Efectivo":
        return (
            "No hay suficiente efectivo en el Fondo para esta operación "
            f"(disponible: {disponible})."
        )
    return (
        "No hay suficiente saldo en banco para esta operación "
        f"(disponible: {disponible})."
    )


def obtener_rango_fondo(parametros):

    periodo = parametros.get(
        "periodo",
        "historico",
        type=str
    )

    if periodo == "historico":
        fecha_inicio = None
        fecha_fin = None
    elif periodo == "ultimos_30_dias":
        fecha_fin = hoy_negocio()
        fecha_inicio = fecha_fin - timedelta(days=29)
    elif periodo == "personalizado":
        valor_inicio = parametros.get("desde", type=str)
        valor_fin = parametros.get("hasta", type=str)

        try:
            fecha_inicio = datetime.strptime(
                valor_inicio,
                "%Y-%m-%d"
            ).date()
            fecha_fin = datetime.strptime(
                valor_fin,
                "%Y-%m-%d"
            ).date()
        except (TypeError, ValueError):
            raise ValueError(
                "Selecciona una fecha inicial y una fecha final válidas"
            )

        if fecha_inicio > fecha_fin:
            raise ValueError(
                "La fecha inicial no puede ser posterior a la fecha final"
            )

        if fecha_fin > hoy_negocio():
            raise ValueError(
                "La fecha final no puede ser futura"
            )
    else:
        raise ValueError("Selecciona un período válido")

    desde = (
        datetime.combine(fecha_inicio, datetime.min.time())
        if fecha_inicio
        else None
    )
    hasta_exclusivo = (
        datetime.combine(
            fecha_fin + timedelta(days=1),
            datetime.min.time()
        )
        if fecha_fin
        else None
    )

    return periodo, fecha_inicio, fecha_fin, desde, hasta_exclusivo


def resumen_ventas_caja(caja_id):

    totales = {
        "Efectivo": 0,
        "Transferencia": 0,
        "Tarjeta": 0
    }

    resultados = db.session.query(
        Venta.metodo_pago,
        func.sum(Venta.precio)
    ).filter_by(
        caja_id=caja_id
    ).group_by(
        Venta.metodo_pago
    ).all()

    for metodo_pago, total in resultados:
        if metodo_pago in totales:
            totales[metodo_pago] = total or 0

    pagos_cuentas = db.session.query(
        func.coalesce(func.sum(Cuenta.pago_efectivo), 0),
        func.coalesce(func.sum(Cuenta.pago_transferencia), 0),
        func.coalesce(func.sum(Cuenta.pago_tarjeta), 0)
    ).filter_by(
        caja_id=caja_id,
        estado="confirmada"
    ).one()

    totales["Efectivo"] += pagos_cuentas[0]
    totales["Transferencia"] += pagos_cuentas[1]
    totales["Tarjeta"] += pagos_cuentas[2]
    totales["total"] = sum(totales.values())
    return totales


def obtener_categorias_inventario():

    return [
        categoria[0]
        for categoria in db.session.query(
            Inventario.categoria
        ).filter(
            Inventario.categoria.isnot(None),
            func.trim(Inventario.categoria) != ""
        ).distinct().order_by(
            Inventario.categoria
        ).all()
    ]


def normalizar_categoria_inventario(categoria):

    if not isinstance(categoria, str):
        return None

    categoria = categoria.strip()

    if not categoria or len(categoria) > 50:
        return None

    return next(
        (
            existente
            for existente in obtener_categorias_inventario()
            if existente.casefold() == categoria.casefold()
        ),
        categoria
    )


def obtener_categorias_productos():

    return [
        categoria[0]
        for categoria in db.session.query(
            Producto.categoria
        ).filter(
            Producto.categoria.isnot(None),
            func.trim(Producto.categoria) != ""
        ).distinct().order_by(
            Producto.categoria
        ).all()
    ]


def normalizar_categoria_producto(categoria):

    if not isinstance(categoria, str):
        return None

    categoria = categoria.strip()

    if not categoria or len(categoria) > 50:
        return None

    return next(
        (
            existente
            for existente in obtener_categorias_productos()
            if existente.casefold() == categoria.casefold()
        ),
        categoria
    )


@app.route("/setup")
def setup():

    usuario = Usuario.query.first()

    if usuario:

        return redirect("/login")

    return render_template(
        "setup.html"
    )

def conteo_pendiente_menu():
    """Calendario del conteo si hay uno pendiente en fecha (desde 1 día
    antes del corte hasta aplicarlo); None si no o si el rol no cuenta."""

    if session.get("rol") not in ROLES_INVENTARIO:
        return None
    try:
        calendario = calendario_conteo()
    except SQLAlchemyError:
        db.session.rollback()
        return None
    return calendario if calendario["pendiente"] else None


@app.context_processor
def datos_usuario():

    return {

        "nombre":
            session.get(
                "nombre",
                session.get("usuario", "-")
            ),

        "usuario":
            session.get(
                "usuario",
                "-"
            ),

        "rol":
            session.get(
                "rol",
                "-"
            ),

        "is_superadmin":
            session.get("rol") == "SuperAdmin",

        "is_admin":
            session.get("rol") == "Administrador",

        "umbral_pocas_unidades": UMBRAL_POCAS_UNIDADES,
        "comentario_conteo_minimo": COMENTARIO_CONTEO_FORZADO_MINIMO,
        "comentario_conteo_maximo": COMENTARIO_CONTEO_FORZADO_MAXIMO,

        # Punto en "Inventario" (menú lateral y ☰) mientras toca contar.
        "conteo_pendiente": conteo_pendiente_menu(),

        # El navegador decide "hoy" con la hora del negocio (no con la suya).
        "ahora_negocio_iso": ahora_negocio().isoformat(timespec="seconds")
    }


@app.route("/login")
def login():

    return render_template(
        "login.html"
    )

database_url = normalizar_url_base_datos(os.environ.get(
    "DATABASE_URL",
    "sqlite:///tpv.db"
))

app.config[
    "SQLALCHEMY_DATABASE_URI"
] = database_url

app.config[
    "SQLALCHEMY_TRACK_MODIFICATIONS"
] = False

app.config[
    "SQLALCHEMY_ENGINE_OPTIONS"
] = {
    "pool_pre_ping": True
}

db.init_app(app)

def preparar_base_de_datos():
    """Crea las tablas y añade las columnas/índices que falten (y los datos
    de ejemplo en una base nueva). Idempotente: se puede ejecutar sobre una
    base vacía o sobre una que ya tenga el esquema."""

    db.create_all()

    columnas_ajuste_inventario = {
        columna["name"]
        for columna in inspect(db.engine).get_columns(
            AjusteInventario.__tablename__
        )
    }
    for columna in (
        "precio_unitario_anterior",
        "precio_unitario_nuevo"
    ):
        if columna not in columnas_ajuste_inventario:
            db.session.execute(text(
                "ALTER TABLE ajuste_inventario ADD COLUMN "
                f"{columna} FLOAT"
            ))
            db.session.commit()
    if "tipo_motivo" not in columnas_ajuste_inventario:
        db.session.execute(text(
            "ALTER TABLE ajuste_inventario ADD COLUMN "
            "tipo_motivo VARCHAR(30) NOT NULL DEFAULT 'anterior'"
        ))
        db.session.commit()

    columnas_usuario = [
        columna["name"]
        for columna in inspect(db.engine).get_columns("usuario")
    ]

    if "nombre" not in columnas_usuario:
        db.session.execute(
            text(
                """
                ALTER TABLE usuario
                ADD COLUMN nombre VARCHAR(100)
                NOT NULL DEFAULT ''
                """
            )
        )
        db.session.commit()

    db.session.execute(
        text(
            """
            UPDATE usuario
            SET nombre = usuario
            WHERE nombre IS NULL OR nombre = ''
            """
        )
    )
    db.session.commit()

    columnas_inventario = {
        columna["name"]
        for columna in inspect(db.engine).get_columns("inventario")
    }
    for columna, definicion in (
        ("activo", "BOOLEAN NOT NULL DEFAULT TRUE"),
        ("archivado", "BOOLEAN NOT NULL DEFAULT FALSE")
    ):
        if columna not in columnas_inventario:
            db.session.execute(text(
                f"ALTER TABLE inventario ADD COLUMN {columna} {definicion}"
            ))
            db.session.commit()

    columnas_usuario = {
        columna["name"]
        for columna in inspect(db.engine).get_columns("usuario")
    }
    if "archivado" not in columnas_usuario:
        db.session.execute(text(
            "ALTER TABLE usuario ADD COLUMN archivado BOOLEAN NOT NULL DEFAULT FALSE"
        ))
        db.session.commit()

    columnas_venta = [
        columna["name"]
        for columna in inspect(db.engine).get_columns("venta")
    ]

    if "metodo_pago" not in columnas_venta:
        db.session.execute(
            text(
                """
                ALTER TABLE venta
                ADD COLUMN metodo_pago VARCHAR(20)
                NOT NULL DEFAULT 'Efectivo'
                """
            )
        )
        db.session.commit()

    columnas_caja = [
        columna["name"]
        for columna in inspect(db.engine).get_columns("caja")
    ]

    for columna in ("cierre_efectivo", "cierre_transferencia", "cierre_tarjeta"):
        if columna not in columnas_caja:
            db.session.execute(
                text(
                    f"ALTER TABLE caja ADD COLUMN {columna} FLOAT"
                )
            )
            db.session.commit()

    for columna in ("apertura_desglose_efectivo", "cierre_desglose_efectivo"):
        if columna not in columnas_caja:
            db.session.execute(text(
                f"ALTER TABLE caja ADD COLUMN {columna} JSON"
            ))
            db.session.commit()

    columnas_gasto = [
        columna["name"]
        for columna in inspect(db.engine).get_columns("gasto")
    ]

    if "categoria" not in columnas_gasto:
        db.session.execute(
            text(
                """
                ALTER TABLE gasto
                ADD COLUMN categoria VARCHAR(50)
                NOT NULL DEFAULT 'Otros'
                """
            )
        )
        db.session.commit()

    columnas_cuenta = [
        columna["name"]
        for columna in inspect(db.engine).get_columns("cuenta")
    ]

    if "metodo_pago" not in columnas_cuenta:
        db.session.execute(
            text(
                "ALTER TABLE cuenta ADD COLUMN metodo_pago VARCHAR(20)"
            )
        )
        db.session.commit()

    for columna in (
        "pago_efectivo",
        "pago_transferencia",
        "pago_tarjeta"
    ):
        if columna not in columnas_cuenta:
            db.session.execute(
                text(
                    f"ALTER TABLE cuenta ADD COLUMN {columna} FLOAT"
                )
            )
            db.session.commit()

    for columna in ("efectivo_recibido", "cambio_devuelto"):
        if columna not in columnas_cuenta:
            db.session.execute(
                text(
                    f"ALTER TABLE cuenta ADD COLUMN {columna} FLOAT"
                )
            )
            db.session.commit()

    columnas_compra = [
        columna["name"]
        for columna in inspect(
            db.engine
        ).get_columns(
            "compra"
        )
    ]

    if "usuario_id" not in columnas_compra:

        db.session.execute(
            text(
                """
                ALTER TABLE compra
                ADD COLUMN usuario_id INTEGER
                REFERENCES usuario(id)
                """
            )
        )

        db.session.commit()

    if "metodo_pago" not in columnas_compra:
        db.session.execute(
            text(
                """
                ALTER TABLE compra
                ADD COLUMN metodo_pago VARCHAR(20)
                NOT NULL DEFAULT 'Sin clasificar'
                """
            )
        )
        db.session.commit()

    # Compras con documento (db.create_all ya creó compra_documento).
    if "compra_documento_id" not in columnas_compra:
        db.session.execute(
            text(
                """
                ALTER TABLE compra
                ADD COLUMN compra_documento_id INTEGER
                REFERENCES compra_documento(id)
                """
            )
        )
        db.session.commit()

    # Inventario simplificado (anulación de compras y conteo inicial).
    for tabla, columna, definicion in (
        ("compra_documento", "estado",
         "VARCHAR(20) NOT NULL DEFAULT 'vigente'"),
        ("compra_documento", "fecha_anulacion", "TIMESTAMP"),
        ("compra_documento", "anulada_por_id",
         "INTEGER REFERENCES usuario(id)"),
        ("compra_documento", "motivo_anulacion", "VARCHAR(250)"),
        ("compra", "inventario_id", "INTEGER REFERENCES inventario(id)"),
        ("compra", "precio_unitario_anterior", "FLOAT"),
        ("conteo_inventario", "inicial", "BOOLEAN NOT NULL DEFAULT FALSE"),
        ("conteo_inventario_linea", "precio_unitario_contado", "FLOAT"),
        # Calendario quincenal del conteo.
        ("conteo_inventario", "anio", "INTEGER"),
        ("conteo_inventario", "mes", "INTEGER"),
        ("conteo_inventario", "quincena", "INTEGER"),
    ):
        columnas_tabla = {
            columna_existente["name"]
            for columna_existente in inspect(db.engine).get_columns(tabla)
        }
        if columna not in columnas_tabla:
            db.session.execute(text(
                f"ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}"
            ))
            db.session.commit()
    # Índice parcial (SQLite y PostgreSQL): una quincena, un conteo aplicado.
    db.session.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_conteo_inventario_quincena_aplicada "
        "ON conteo_inventario (anio, mes, quincena) WHERE estado = 'aplicado'"
    ))
    db.session.commit()

    columnas_movimiento_fondo = [
        columna["name"]
        for columna in inspect(db.engine).get_columns(
            MovimientoFondo.__tablename__
        )
    ]

    if "origen_fondo" not in columnas_movimiento_fondo:
        db.session.execute(
            text(
                f"""
                ALTER TABLE {MovimientoFondo.__tablename__}
                ADD COLUMN origen_fondo VARCHAR(20)
                NOT NULL DEFAULT 'Efectivo'
                """
            )
        )
        db.session.commit()

    columnas_cuenta = [
        columna["name"]
        for columna in inspect(
            db.engine
        ).get_columns(
            "cuenta"
        )
    ]

    if "caja_id" not in columnas_cuenta:

        db.session.execute(
            text(
                """
                ALTER TABLE cuenta
                ADD COLUMN caja_id INTEGER
                REFERENCES caja(id)
                """
            )
        )

        db.session.commit()

    # Anulación de cobros (ver migrations/2026_11_23_anulacion_cobros.sql).
    for columna, definicion in (
        ("fecha_anulacion", "TIMESTAMP"),
        ("anulada_por_id", "INTEGER REFERENCES usuario(id)"),
        ("motivo_anulacion", "VARCHAR(250)")
    ):
        if columna not in columnas_cuenta:
            db.session.execute(text(
                f"ALTER TABLE cuenta ADD COLUMN {columna} {definicion}"
            ))
            db.session.commit()

    columnas_venta_cuenta = {
        columna["name"]
        for columna in inspect(db.engine).get_columns("venta")
    }
    if "cuenta_id" not in columnas_venta_cuenta:
        db.session.execute(text(
            "ALTER TABLE venta ADD COLUMN cuenta_id INTEGER REFERENCES cuenta(id)"
        ))
        db.session.commit()
        rellenar_cuenta_id_ventas()
    db.session.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_venta_cuenta_id ON venta (cuenta_id)"
    ))
    # db.create_all() no añade índices a tablas que ya existían.
    db.session.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_auditoria_fecha_id "
        "ON auditoria (fecha DESC, id DESC)"
    ))
    db.session.commit()

    columnas_producto_imagen = {
        columna["name"]
        for columna in inspect(db.engine).get_columns("producto")
    }
    if "imagen_url" not in columnas_producto_imagen:
        db.session.execute(text(
            "ALTER TABLE producto ADD COLUMN imagen_url VARCHAR(500)"
        ))
        db.session.commit()

    # Disponibilidad (ver migrations/2026_11_25_disponibilidad_productos.sql).
    # La tabla movimiento_disponibilidad la crea db.create_all().
    for columna, definicion in (
        ("ilimitado", "BOOLEAN NOT NULL DEFAULT TRUE"),
        (
            "cantidad_disponible",
            "INTEGER NOT NULL DEFAULT 0 "
            "CONSTRAINT ck_producto_cantidad_disponible_no_negativa "
            "CHECK (cantidad_disponible >= 0)"
        ),
        ("reinicio_diario", "BOOLEAN NOT NULL DEFAULT FALSE"),
        ("fecha_disponibilidad", "DATE")
    ):
        if columna not in columnas_producto_imagen:
            db.session.execute(text(
                f"ALTER TABLE producto ADD COLUMN {columna} {definicion}"
            ))
            db.session.commit()

    if "fecha_reserva" not in {
        columna["name"]
        for columna in inspect(db.engine).get_columns("detalle_cuenta")
    }:
        db.session.execute(text(
            "ALTER TABLE detalle_cuenta ADD COLUMN fecha_reserva DATE"
        ))
        db.session.commit()

    columnas_producto = [
        columna["name"]
        for columna in inspect(
            db.engine
        ).get_columns(
            "producto"
        )
    ]

    if "categoria" not in columnas_producto:

        db.session.execute(
            text(
                """
                ALTER TABLE producto
                ADD COLUMN categoria
                VARCHAR(50)
                NOT NULL
                DEFAULT 'Otros'
                """
            )
        )

        db.session.commit()

        db.session.execute(
            text(
                """
                UPDATE producto
                SET categoria = 'Panes'
                WHERE nombre IN (
                    'Pan',
                    'Empanada',
                    'Croissant'
                )
                """
            )
        )

        db.session.execute(
            text(
                """
                UPDATE producto
                SET categoria = 'Bebidas'
                WHERE nombre IN (
                    'Cafe',
                    'Café'
                )
                """
            )
        )

        db.session.commit()

    columnas_inventario = [
        columna["name"]
        for columna in inspect(
            db.engine
        ).get_columns(
            "inventario"
        )
    ]

    if "categoria" not in columnas_inventario:

        db.session.execute(
            text(
                """
                ALTER TABLE inventario
                ADD COLUMN categoria
                VARCHAR(50)
                NOT NULL
                DEFAULT 'Otros'
                """
            )
        )

        db.session.commit()

    if "precio_unitario" not in columnas_inventario:
        db.session.execute(
            text(
                """
                ALTER TABLE inventario
                ADD COLUMN precio_unitario FLOAT
                NOT NULL DEFAULT 0
                """
            )
        )
        db.session.execute(
            text(
                """
                UPDATE inventario
                SET precio_unitario = COALESCE(
                    (
                        SELECT compra.precio / NULLIF(compra.cantidad, 0)
                        FROM compra
                        WHERE lower(compra.producto) = lower(inventario.nombre)
                        ORDER BY compra.fecha DESC, compra.id DESC
                        LIMIT 1
                    ),
                    CASE
                        WHEN inventario.stock > 0
                        THEN inventario.precio_compra / inventario.stock
                        ELSE 0
                    END
                )
                """
            )
        )
        db.session.commit()

    if Producto.query.count() == 0:

        productos = [

    Producto(
        nombre="Pan",
        precio=2000,
        categoria="Panes"
    ),

    Producto(
        nombre="Empanada",
        precio=3000,
        categoria="Panes"
    ),

    Producto(
        nombre="Croissant",
        precio=3500,
        categoria="Panes"
    ),

    Producto(
        nombre="Cafe",
        precio=2500,
        categoria="Bebidas"
    )

]

        db.session.add_all(productos)

        db.session.commit()

    if Inventario.query.count() == 0:

        materias = [

            Inventario(
                nombre="Harina",
                stock=25,
                unidad="kg",
                precio_compra=90000,
                precio_unitario=3600
            ),

            Inventario(
                nombre="Azucar",
                stock=15,
                unidad="kg",
                precio_compra=35000,
                precio_unitario=35000 / 15
            ),

            Inventario(
                nombre="Huevos",
                stock=120,
                unidad="und",
                precio_compra=50000,
                precio_unitario=50000 / 120
            )

        ]

        db.session.add_all(materias)

        db.session.commit()

with app.app_context():
    preparar_base_de_datos()


@app.route("/")
def inicio():

    if Usuario.query.count() == 0:

        return redirect(
            "/setup"
        )

    if "usuario" not in session:

        return redirect(
            "/login"
        )

    return redirect(
        "/dashboard"
    )


@app.route("/dashboard")
def dashboard():

    if "usuario" not in session:

        return redirect(
            "/login"
        )

    return render_template(
        "dashboard.html"
    )

@app.route("/usuarios")
def usuarios():

    if "usuario" not in session:

        return redirect(
            "/login"
        )

    if session["rol"] not in ["SuperAdmin", "Administrador"]:
        return "No autorizado", 403

    return render_template(
        "usuarios.html"
    )

@app.route("/api/gasto", methods=["POST"])
def crear_gasto():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    caja = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()

    if not caja:

        return jsonify({
            "ok": False,
            "mensaje": "Debes abrir tu caja antes de registrar gastos"
        }), 400

    data = obtener_json_dict()

    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos del gasto no son válidos"
        }), 400

    concepto = str(data.get("concepto", "")).strip()
    categoria = str(data.get("categoria", "")).strip()

    if not concepto:
        return jsonify({
            "ok": False,
            "mensaje": "El concepto es obligatorio"
        }), 400

    if categoria not in CATEGORIAS_GASTO_CAJA:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona una categoría válida para el gasto"
        }), 400

    try:
        valor_decimal = parsear_decimal_fondo(
            data.get("valor"),
            "El valor",
            minimo=CENTAVOS
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    valor = float(valor_decimal)
    bloquear_operacion_fondo()

    ventas_directas = db.session.query(
        Venta.precio
    ).filter_by(
        caja_id=caja.id
    ).filter(
        Venta.metodo_pago == "Efectivo"
    ).all()
    pagos_cuentas = db.session.query(
        Cuenta.pago_efectivo
    ).filter_by(
        caja_id=caja.id,
        estado="confirmada"
    ).all()
    gastos_caja = db.session.query(
        Gasto.valor
    ).filter_by(caja_id=caja.id).all()
    ventas_efectivo = sum(
        (decimal_fondo(row[0]) for row in ventas_directas),
        Decimal("0.00")
    )
    efectivo_cuentas = sum(
        (decimal_fondo(row[0]) for row in pagos_cuentas),
        Decimal("0.00")
    )
    total_gastos_caja = sum(
        (decimal_fondo(row[0]) for row in gastos_caja),
        Decimal("0.00")
    )
    efectivo_disponible = (
        decimal_fondo(caja.apertura) +
        ventas_efectivo +
        efectivo_cuentas -
        total_gastos_caja
    )

    if valor_decimal > efectivo_disponible:
        return jsonify({
            "ok": False,
            "mensaje": "El gasto supera el efectivo disponible en la caja"
        }), 400

    nuevo_gasto = Gasto(
        concepto=concepto,
        categoria=categoria,
        valor=valor,
        usuario_id=session["usuario_id"],
        caja_id=caja.id
    )

    db.session.add(nuevo_gasto)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo registrar el gasto de caja")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo registrar el gasto. Inténtalo nuevamente."
        }), 500

    return jsonify({
        "ok": True
    })

@app.route("/api/productos")
def listar_productos():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    asegurar_disponibilidad_del_dia()
    db.session.commit()

    avisos = ids_con_aviso_abierto()

    # Los agotados siguen apareciendo, al final de su categoría.
    lista = Producto.query.filter_by(
        activo=True
    ).order_by(
        Producto.categoria,
        case((condicion_agotado(), 1), else_=0),
        Producto.nombre
    ).all()

    return jsonify([
        {
            "id": producto.id,
            "nombre": producto.nombre,
            "precio": producto.precio,
            "categoria": producto.categoria,
            "imagen_url": url_imagen_producto(producto),
            **datos_disponibilidad(producto),
            "aviso_abierto": producto.id in avisos
        }

        for producto in lista
    ])

@app.route("/api/categorias-productos")
def listar_categorias_productos():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    categorias = db.session.query(
        Producto.categoria
    ).filter(
        Producto.activo.is_(True)
    ).distinct().order_by(
        Producto.categoria
    ).all()

    return jsonify([
        categoria[0]
        for categoria in categorias
        if categoria[0]
    ])

MAS_VENDIDOS_LIMITE = 8
MAS_VENDIDOS_DIAS = 30


@app.route("/api/productos/mas-vendidos")
def productos_mas_vendidos():
    """Productos activos con más unidades cobradas en los últimos 30 días.

    Solo cuentan cuentas "confirmada" (no anuladas, canceladas ni
    abiertas). Una sola consulta agregada por producto_id.
    """

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    asegurar_disponibilidad_del_dia()
    db.session.commit()

    desde = ahora_negocio() - timedelta(days=MAS_VENDIDOS_DIAS)
    unidades = func.sum(DetalleCuenta.cantidad).label("unidades")

    filas = db.session.query(
        Producto,
        unidades
    ).join(
        DetalleCuenta,
        DetalleCuenta.producto_id == Producto.id
    ).join(
        Cuenta,
        Cuenta.id == DetalleCuenta.cuenta_id
    ).filter(
        Cuenta.estado == "confirmada",
        Cuenta.fecha_cierre >= desde,
        Producto.activo.is_(True)
    ).group_by(
        Producto.id
    ).order_by(
        unidades.desc(),
        Producto.nombre
    ).limit(
        MAS_VENDIDOS_LIMITE
    ).all()
    avisos = ids_con_aviso_abierto()

    return jsonify([
        {
            "id": producto.id,
            "nombre": producto.nombre,
            "precio": producto.precio,
            "categoria": producto.categoria,
            "imagen_url": url_imagen_producto(producto),
            "unidades": int(total or 0),
            **datos_disponibilidad(producto),
            "aviso_abierto": producto.id in avisos
        }

        for producto, total in filas
    ])

IMAGEN_PRODUCTO_POR_DEFECTO = "img/productos/default.webp"
CAMPOS_AUDITORIA_PRODUCTO = (
    "nombre",
    "categoria",
    "precio",
    "activo",
    "imagen_url"
)


def url_imagen_producto(producto):

    return producto.imagen_url or url_for(
        "static",
        filename=IMAGEN_PRODUCTO_POR_DEFECTO
    )


# ---------- Disponibilidad de productos ----------

def condicion_agotado():

    return and_(
        Producto.ilimitado.is_(False),
        Producto.cantidad_disponible <= 0
    )


def producto_agotado(producto):

    return not producto.ilimitado and (producto.cantidad_disponible or 0) <= 0


def datos_disponibilidad(producto):
    """Campos de disponibilidad para el frontend (cajero y carta)."""

    return {
        "ilimitado": bool(producto.ilimitado),
        "cantidad_disponible": int(producto.cantidad_disponible or 0),
        "reinicio_diario": bool(producto.reinicio_diario),
        "agotado": producto_agotado(producto)
    }


def asegurar_disponibilidad_del_dia(producto=None):
    """Reinicio diario sin tareas programadas (en Vercel no hay cron).

    Con reinicio_diario, si la cantidad es de un día anterior a hoy (hora
    local del negocio), pasa a 0 con fecha de hoy y se registra un
    movimiento "reinicio_diario" sin usuario. Las unidades ya puestas en
    cuentas abiertas no se tocan. Sin reinicio_diario no hace nada.

    Con un producto, solo ese (sin consulta si no le toca reiniciarse).
    Sin producto, todos en bloque: una consulta si no hay nada pendiente y,
    si lo hay, una única actualización. No hace commit: va en la
    transacción de quien la llama.
    """

    hoy = hoy_negocio()
    condicion = and_(
        Producto.reinicio_diario.is_(True),
        Producto.ilimitado.is_(False),
        Producto.fecha_disponibilidad < hoy
    )
    consulta = db.session.query(
        Producto.id,
        Producto.cantidad_disponible
    ).filter(condicion)

    if producto is not None:
        if not (
            producto.reinicio_diario
            and not producto.ilimitado
            and producto.fecha_disponibilidad is not None
            and producto.fecha_disponibilidad < hoy
        ):
            return
        consulta = consulta.filter(Producto.id == producto.id)

    pendientes = dict(consulta.all())
    if not pendientes:
        return

    # La condición se repite en el UPDATE: si otra petición ya lo reinició,
    # no se reinicia ni se registra dos veces.
    reiniciados = db.session.execute(
        update(Producto)
        .where(condicion, Producto.id.in_(list(pendientes)))
        .values(cantidad_disponible=0, fecha_disponibilidad=hoy)
        .returning(Producto.id)
        .execution_options(synchronize_session=False)
    ).scalars().all()

    for producto_id in reiniciados:
        db.session.add(MovimientoDisponibilidad(
            producto_id=producto_id,
            usuario_id=None,
            tipo="reinicio_diario",
            cantidad_anterior=pendientes[producto_id],
            cantidad_nueva=0
        ))
    expirar_disponibilidad(reiniciados)


def expirar_disponibilidad(producto_ids):
    """Los productos ya cargados vuelven a leer su disponibilidad."""

    ids = set(producto_ids)
    for objeto in list(db.session.identity_map.values()):
        if isinstance(objeto, Producto) and objeto.id in ids:
            db.session.expire(
                objeto,
                ["ilimitado", "cantidad_disponible", "fecha_disponibilidad"]
            )


def reservar_unidades(producto, unidades):
    """Descuenta unidades de un producto con cantidad, de forma atómica.

    Un único UPDATE condicional: entre dos cajas que piden la última unidad
    solo una afecta a la fila (igual en SQLite y PostgreSQL). Devuelve None
    si se reservó (o el producto es ilimitado) y, si no alcanza, las
    unidades que quedan. No hace commit.
    """

    if unidades <= 0 or producto.ilimitado:
        return None

    asegurar_disponibilidad_del_dia(producto)
    resultado = db.session.execute(
        update(Producto)
        .where(
            Producto.id == producto.id,
            Producto.ilimitado.is_(False),
            Producto.cantidad_disponible >= unidades
        )
        .values(cantidad_disponible=Producto.cantidad_disponible - unidades)
        .execution_options(synchronize_session=False)
    )
    expirar_disponibilidad([producto.id])
    if resultado.rowcount == 1 or producto.ilimitado:
        return None
    return max(int(producto.cantidad_disponible or 0), 0)


def devolver_unidades(producto_id, unidades, fecha_reserva=None):
    """Devuelve unidades al quitarlas de una cuenta (si no es ilimitado).

    Con reinicio diario, lo reservado antes de hoy no se devuelve: lo de ese
    día ya no existe. fecha_reserva es la de la última reserva de la línea;
    NULL (líneas antiguas) cuenta como de hoy.
    """

    if unidades <= 0 or producto_id is None:
        return
    producto = db.session.get(Producto, producto_id)
    if not producto or producto.ilimitado:
        return
    if (
        producto.reinicio_diario
        and fecha_reserva is not None
        and fecha_reserva < hoy_negocio()
    ):
        return
    asegurar_disponibilidad_del_dia(producto)
    db.session.execute(
        update(Producto)
        .where(Producto.id == producto.id, Producto.ilimitado.is_(False))
        .values(cantidad_disponible=Producto.cantidad_disponible + unidades)
        .execution_options(synchronize_session=False)
    )
    expirar_disponibilidad([producto.id])


def respuesta_sin_unidades(producto, quedan):
    """409 sin tocar la cuenta: "Solo quedan X de ..." o "... está agotado"."""

    nombre, producto_id = producto.nombre, producto.id
    db.session.rollback()
    return jsonify({
        "ok": False,
        "mensaje": (
            f"{nombre} está agotado"
            if quedan <= 0
            else f"Solo quedan {quedan} de {nombre}"
        ),
        "producto_id": producto_id,
        "cantidad_disponible": quedan,
        "agotado": quedan <= 0
    }), 409


# ---------- Avisos de disponibilidad ----------

def ids_con_aviso_abierto():

    return {
        fila[0]
        for fila in db.session.query(AvisoDisponibilidad.producto_id).filter(
            AvisoDisponibilidad.resuelto.is_(False)
        )
    }


def registrar_aviso(producto_id, cantidad, origen, usuario_id=None):
    """Crea el aviso abierto del producto o, si ya hay uno, lo actualiza.

    INSERT ... ON CONFLICT DO NOTHING contra el índice único parcial (un
    aviso sin resolver por producto): dos avisos a la vez no se duplican ni
    rompen la transacción de quien avisa (p. ej. la de la venta). Si ya
    había uno: veces_avisado + 1, último usuario y fecha, y pasa a
    "agotado" si ahora lo está. No hace commit. Devuelve True si lo creó.
    """

    cantidad = max(int(cantidad or 0), 0)
    motivo = "agotado" if cantidad == 0 else "pocas_unidades"
    ahora = ahora_negocio()
    valores = {
        "producto_id": producto_id,
        "motivo": motivo,
        "origen": origen,
        "cantidad_al_avisar": cantidad,
        "creado_por_id": usuario_id,
        "fecha_creacion": ahora,
        "veces_avisado": 1,
        "ultimo_aviso_por_id": usuario_id,
        "fecha_ultimo_aviso": ahora,
        "resuelto": False
    }
    tabla = AvisoDisponibilidad.__table__
    dialecto = db.session.get_bind().dialect.name
    insertar = {
        "postgresql": insertar_postgresql,
        "sqlite": insertar_sqlite
    }.get(dialecto)

    if insertar is not None:
        # RETURNING explícito: en PostgreSQL SQLAlchemy añade por su cuenta
        # "RETURNING id" a los INSERT de una fila y entonces rowcount vale
        # -1. Se creó si devuelve una fila; si chocó con el aviso abierto
        # (ON CONFLICT DO NOTHING), no devuelve ninguna.
        sentencia = insertar(tabla).values(**valores).on_conflict_do_nothing(
        ).returning(tabla.c.id)
        if db.session.execute(sentencia).first() is not None:
            return True
    elif not AvisoDisponibilidad.query.filter_by(
        producto_id=producto_id,
        resuelto=False
    ).first():
        db.session.add(AvisoDisponibilidad(**valores))
        return True

    cambios = {
        "veces_avisado": AvisoDisponibilidad.veces_avisado + 1,
        "ultimo_aviso_por_id": usuario_id,
        "fecha_ultimo_aviso": ahora
    }
    if motivo == "agotado":
        cambios["motivo"] = "agotado"
    db.session.execute(
        update(AvisoDisponibilidad)
        .where(
            AvisoDisponibilidad.producto_id == producto_id,
            AvisoDisponibilidad.resuelto.is_(False)
        )
        .values(**cambios)
        .execution_options(synchronize_session=False)
    )
    return False


def avisar_si_se_agoto(producto):
    """Tras una reserva: si dejó el producto en 0, aviso automático."""

    if not producto.ilimitado and (producto.cantidad_disponible or 0) <= 0:
        registrar_aviso(producto.id, 0, "automatico")


def resolver_aviso(producto, resolucion, motivo=None):
    """Resuelve el aviso abierto del producto (si lo hay) y lo audita."""

    aviso = AvisoDisponibilidad.query.filter_by(
        producto_id=producto.id,
        resuelto=False
    ).first()
    if not aviso:
        return None

    anteriores = {
        "producto": producto.nombre,
        "motivo": aviso.motivo,
        "veces_avisado": aviso.veces_avisado,
        "resuelto": False
    }
    aviso.resuelto = True
    aviso.resolucion = resolucion
    aviso.resuelto_por_id = session.get("usuario_id")
    aviso.fecha_resolucion = ahora_negocio()
    registrar_auditoria(
        "aviso_disponibilidad",
        aviso.id,
        "descartar" if resolucion == "descartado" else "resolver",
        anteriores=anteriores,
        nuevos={
            "producto": producto.nombre,
            "resuelto": True,
            "resolucion": resolucion
        },
        motivo=motivo
    )
    return aviso


def resolver_aviso_si_corresponde(producto):
    """Tras un cambio de un admin sobre el producto.

    Ilimitado o desactivado: se resuelve como "automatico". Cantidad por
    encima de UMBRAL_POCAS_UNIDADES: "repuesto". Si sigue quedando poco, el
    aviso sigue abierto (y muestra la cantidad nueva).
    """

    if producto.ilimitado or not producto.activo:
        return resolver_aviso(producto, "automatico")
    if (producto.cantidad_disponible or 0) > UMBRAL_POCAS_UNIDADES:
        return resolver_aviso(producto, "repuesto")
    return None


def leer_booleano(valor):

    if isinstance(valor, bool):
        return valor
    if isinstance(valor, str) and valor.strip().lower() in ("true", "false"):
        return valor.strip().lower() == "true"
    return None


def parsear_disponibilidad(data, producto=None):
    """Lee ilimitado / cantidad_disponible / reinicio_diario.

    Devuelve (valores, mensaje_error); valores es None si la petición no
    trae ningún campo de disponibilidad. Los campos que faltan conservan el
    valor actual del producto, salvo la cantidad al pasar de "Ilimitado" a
    "Cantidad limitada", que es obligatoria.
    """

    if not any(campo in data for campo in CAMPOS_DISPONIBILIDAD):
        return None, None

    actual_ilimitado = producto.ilimitado if producto is not None else True
    ilimitado = actual_ilimitado
    if "ilimitado" in data:
        ilimitado = leer_booleano(data["ilimitado"])
        if ilimitado is None:
            return None, "La disponibilidad no es válida"

    if ilimitado:
        return {
            "ilimitado": True,
            "cantidad_disponible": 0,
            "reinicio_diario": False
        }, None

    if "cantidad_disponible" in data:
        valor = data["cantidad_disponible"]
        if isinstance(valor, str) and valor.strip().isdigit():
            valor = int(valor.strip())
        if (
            isinstance(valor, bool)
            or not isinstance(valor, int)
            or valor < 0
            or valor > MAXIMO_CANTIDAD_DISPONIBLE
        ):
            return None, (
                "La cantidad disponible debe ser un número entero entre 0 y "
                f"{MAXIMO_CANTIDAD_DISPONIBLE}"
            )
        cantidad = valor
    elif actual_ilimitado:
        return None, "Indica la cantidad disponible ahora"
    else:
        cantidad = producto.cantidad_disponible

    reinicio = producto.reinicio_diario if producto is not None else False
    if "reinicio_diario" in data:
        reinicio = leer_booleano(data["reinicio_diario"])
        if reinicio is None:
            return None, "El reinicio diario no es válido"

    return {
        "ilimitado": False,
        "cantidad_disponible": cantidad,
        "reinicio_diario": bool(reinicio)
    }, None


def aplicar_disponibilidad(producto, valores, es_nuevo=False):
    """Guarda la configuración y registra "fijar" o "cambio_modo".

    La cantidad que fija el admin es lo que queda disponible desde ese
    momento: las unidades en cuentas abiertas no se tocan. Llamar antes a
    asegurar_disponibilidad_del_dia(producto). No hace commit.
    """

    anterior_ilimitado = True if es_nuevo else bool(producto.ilimitado)
    anterior_cantidad = 0 if es_nuevo else int(producto.cantidad_disponible or 0)

    if es_nuevo:
        tipo = None if valores["ilimitado"] else "fijar"
    elif valores["ilimitado"] != anterior_ilimitado:
        tipo = "cambio_modo"
    elif valores["cantidad_disponible"] != anterior_cantidad:
        tipo = "fijar"
    else:
        tipo = None

    producto.ilimitado = valores["ilimitado"]
    producto.cantidad_disponible = valores["cantidad_disponible"]
    producto.reinicio_diario = valores["reinicio_diario"]
    # La cantidad guardada corresponde a hoy (así el reinicio diario no la
    # borra al activarlo sobre una fecha antigua).
    producto.fecha_disponibilidad = hoy_negocio()

    if tipo:
        db.session.add(MovimientoDisponibilidad(
            producto_id=producto.id,
            usuario_id=session["usuario_id"],
            tipo=tipo,
            cantidad_anterior=anterior_cantidad,
            cantidad_nueva=producto.cantidad_disponible
        ))
    return tipo


def datos_solicitud_producto():
    """Lee los datos de producto desde multipart/form-data o JSON.

    En multipart, la imagen (si llega) queda en data["imagen"] como
    FileStorage y "activo" se convierte a booleano.
    """

    if request.mimetype != "multipart/form-data":
        return obtener_json_dict()

    data = dict(request.form.items())
    if "activo" in data:
        valor = data["activo"].strip().lower()
        if valor in ("true", "false"):
            data["activo"] = valor == "true"
    # ilimitado / reinicio_diario / cantidad_disponible se validan en
    # parsear_disponibilidad (acepta "true"/"false" y enteros en texto).
    imagen = request.files.get("imagen")
    if imagen is not None and imagen.filename:
        data["imagen"] = imagen
    return data


def eliminar_imagen_si_no_se_usa(imagen_url):
    """Borra la imagen de Storage salvo que otro producto la utilice."""

    if not imagen_url:
        return
    if Producto.query.filter_by(imagen_url=imagen_url).first():
        return
    eliminar_imagen_producto(imagen_url)


def subir_imagen_desde_archivo(archivo):
    """Valida, optimiza y sube la imagen. Devuelve (url, respuesta_error)."""

    try:
        contenido = procesar_imagen_producto(archivo)
    except ImagenNoValida as exc:
        return None, (jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400)

    try:
        return subir_imagen_producto(contenido), None
    except ErrorAlmacenamiento as exc:
        app.logger.error("Fallo al subir imagen de producto: %s", exc)
        return None, (jsonify({
            "ok": False,
            "mensaje": (
                f"{exc}. La imagen no se guardó; inténtalo nuevamente."
            )
        }), 503)


@app.errorhandler(RequestEntityTooLarge)
def solicitud_demasiado_grande(_exc):

    if request.path == "/api/inventario/compras":
        return jsonify({
            "ok": False,
            "mensaje": (
                "Los comprobantes son demasiado grandes. Juntos no pueden "
                "superar 4 MB; quita alguno o usa fotos más ligeras"
            )
        }), 413
    if request.path.startswith("/api/"):
        return jsonify({
            "ok": False,
            "mensaje": "El archivo es demasiado grande. La imagen no puede superar 2 MB"
        }), 413
    return "Solicitud demasiado grande", 413


@app.route("/api/productos", methods=["POST"])
@app.route("/api/superadmin/productos", methods=["POST"])
@roles_required("SuperAdmin", "Administrador")
def crear_producto():

    data = datos_solicitud_producto()
    if data is None:

        return jsonify({
            "ok": False,
            "mensaje": "Los datos del producto no son válidos"
        }), 400

    if "imagen_url" in data:
        return jsonify({
            "ok": False,
            "mensaje": "La imagen debe subirse como archivo"
        }), 400

    nombre = data.get("nombre")
    if not isinstance(nombre, str):
        nombre = ""
    nombre = nombre.strip()

    categoria = normalizar_categoria_producto(
        data.get("categoria")
    )

    try:
        precio = parsear_float(
            data.get("precio"),
            "El precio",
            minimo=0.01
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    if not nombre:

        return jsonify({
            "ok": False,
            "mensaje": "El nombre es obligatorio"
        }), 400

    if len(nombre) > 100:

        return jsonify({
            "ok": False,
            "mensaje": "El nombre no puede superar 100 caracteres"
        }), 400

    if categoria is None:

        return jsonify({
            "ok": False,
            "mensaje": "Escribe una categoría de hasta 50 caracteres"
        }), 400

    disponibilidad, error_disponibilidad = parsear_disponibilidad(data)
    if error_disponibilidad:
        return jsonify({
            "ok": False,
            "mensaje": error_disponibilidad
        }), 400

    archivo = data.get("imagen")
    if not isinstance(archivo, FileStorage):
        return jsonify({
            "ok": False,
            "mensaje": "La imagen del producto es obligatoria"
        }), 400

    imagen_url, error = subir_imagen_desde_archivo(archivo)
    if error:
        return error

    producto = Producto(
        nombre=nombre,
        precio=precio,
        categoria=categoria,
        imagen_url=imagen_url,
        ilimitado=True,
        cantidad_disponible=0,
        reinicio_diario=False
    )

    db.session.add(
        producto
    )

    try:
        db.session.flush()
        if disponibilidad:
            aplicar_disponibilidad(producto, disponibilidad, es_nuevo=True)
        registrar_auditoria(
            "producto",
            producto.id,
            "crear",
            nuevos=snapshot_modelo(
                producto,
                CAMPOS_AUDITORIA_PRODUCTO + CAMPOS_DISPONIBILIDAD
            )
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo crear el producto")
        # El producto no existe: la imagen recién subida sobra.
        eliminar_imagen_producto(imagen_url)
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo crear el producto"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Producto creado correctamente",
        "id": producto.id,
        "imagen_url": producto.imagen_url
    })


def nombres_anteriores_auditados(entidad, entidad_id, campo, actual):

    nombres = {actual}
    registros = Auditoria.query.filter_by(
        entidad=entidad,
        entidad_id=str(entidad_id)
    ).all()
    for registro in registros:
        for valores in (
            registro.valores_anteriores,
            registro.valores_nuevos
        ):
            if isinstance(valores, dict):
                nombre = valores.get(campo)
                if isinstance(nombre, str) and nombre:
                    nombres.add(nombre)
    return {nombre.casefold() for nombre in nombres if nombre}


def producto_tiene_historial(producto):

    if DetalleCuenta.query.filter_by(
        producto_id=producto.id
    ).first():
        return True

    nombres = nombres_anteriores_auditados(
        "producto",
        producto.id,
        "nombre",
        producto.nombre
    )
    return db.session.query(Venta.id).filter(
        func.lower(Venta.producto).in_(nombres)
    ).first() is not None


def inventario_tiene_historial(item):

    if AjusteInventario.query.filter_by(
        inventario_id=item.id
    ).first():
        return True

    nombres = nombres_anteriores_auditados(
        "inventario",
        item.id,
        "nombre",
        item.nombre
    )
    return (
        db.session.query(Compra.id).filter(
            func.lower(Compra.producto).in_(nombres)
        ).first() is not None
        or db.session.query(Consumo.id).filter(
            func.lower(Consumo.producto).in_(nombres)
        ).first() is not None
    )


def usuario_tiene_historial(usuario):

    referencias = (
        Venta,
        Gasto,
        Caja,
        Compra,
        AjusteInventario,
        Cuenta,
        MovimientoFondo,
        EntradaFondo,
        TransferenciaFondo,
        ConciliacionFondo
    )
    if any(
        modelo.query.filter_by(
            usuario_id=usuario.id
        ).first()
        for modelo in referencias
    ):
        return True

    if TransferenciaCuenta.query.filter(
        or_(
            TransferenciaCuenta.remitente_id == usuario.id,
            TransferenciaCuenta.destinatario_id == usuario.id
        )
    ).first():
        return True

    return (
        Auditoria.query.filter(
            or_(
                Auditoria.usuario_id == usuario.id,
                (
                    Auditoria.entidad == "usuario"
                ) & (
                    Auditoria.entidad_id == str(usuario.id)
                )
            )
        ).first()
        is not None
    )


@app.route(
    "/api/superadmin/productos/<int:producto_id>",
    methods=["DELETE"]
)
@roles_required("SuperAdmin")
def eliminar_producto_superadmin(producto_id):

    producto = db.session.get(Producto, producto_id)
    if not producto:
        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404

    if producto_tiene_historial(producto):
        return jsonify({
            "ok": False,
            "mensaje": (
                "El producto tiene ventas o detalles de cuenta asociados. "
                "Desactívalo para conservar el historial."
            )
        }), 409

    anteriores = snapshot_modelo(
        producto,
        CAMPOS_AUDITORIA_PRODUCTO
    )
    imagen_anterior = producto.imagen_url
    try:
        registrar_auditoria(
            "producto",
            producto.id,
            "eliminar",
            anteriores=anteriores
        )
        db.session.delete(producto)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo eliminar el producto")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo eliminar el producto"
        }), 500

    eliminar_imagen_si_no_se_usa(imagen_anterior)

    return jsonify({
        "ok": True,
        "mensaje": "Producto eliminado"
    })


@app.route(
    "/api/superadmin/inventario/<int:inventario_id>",
    methods=["PATCH"]
)
@roles_required("SuperAdmin")
def editar_inventario_superadmin(inventario_id):

    item = db.session.get(Inventario, inventario_id)
    if not item:
        return jsonify({
            "ok": False,
            "mensaje": "Artículo de inventario no encontrado"
        }), 404

    data = obtener_json_dict()
    if data is None or not data:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos del artículo no son válidos"
        }), 400

    anteriores = snapshot_modelo(
        item,
        (
            "nombre",
            "categoria",
            "unidad",
            "precio_unitario",
            "activo",
            "archivado"
        )
    )
    if "nombre" in data:
        nombre = data["nombre"]
        if (
            not isinstance(nombre, str)
            or not nombre.strip()
            or len(nombre.strip()) > 100
        ):
            return jsonify({
                "ok": False,
                "mensaje": "El nombre es obligatorio y no puede superar 100 caracteres"
            }), 400
        duplicado = Inventario.query.filter(
            func.lower(Inventario.nombre) == nombre.strip().lower(),
            Inventario.id != item.id
        ).first()
        if duplicado:
            return jsonify({
                "ok": False,
                "mensaje": "Ya existe un artículo con ese nombre"
            }), 409
        item.nombre = nombre.strip()

    if "categoria" in data:
        categoria = normalizar_categoria_inventario(data["categoria"])
        if categoria is None:
            return jsonify({
                "ok": False,
                "mensaje": "La categoría debe tener entre 1 y 50 caracteres"
            }), 400
        item.categoria = categoria

    if "unidad" in data:
        unidad = data["unidad"]
        if (
            not isinstance(unidad, str)
            or not unidad.strip()
            or len(unidad.strip()) > 20
        ):
            return jsonify({
                "ok": False,
                "mensaje": "La unidad es obligatoria y no puede superar 20 caracteres"
            }), 400
        item.unidad = unidad.strip()

    # El precio unitario sale de las compras (costo promedio ponderado); se
    # corrige solo con un ajuste «Corrección de error» o «Carga inicial».
    if "precio_unitario" in data:
        try:
            precio_enviado = parsear_float(
                data["precio_unitario"],
                "El precio unitario",
                minimo=0
            )
        except ValueError:
            precio_enviado = None
        if (
            precio_enviado is None
            or round(precio_enviado, 2) != round(item.precio_unitario, 2)
        ):
            return jsonify({
                "ok": False,
                "mensaje": (
                    "El precio unitario sale de las compras. Si una compra "
                    "tiene un error, el SuperAdmin puede anularla y "
                    "registrarla bien"
                )
            }), 400

    if "activo" in data:
        if not isinstance(data["activo"], bool):
            return jsonify({
                "ok": False,
                "mensaje": "El estado del artículo no es válido"
            }), 400
        item.activo = data["activo"]

    if "archivado" in data:
        if not isinstance(data["archivado"], bool):
            return jsonify({
                "ok": False,
                "mensaje": "El estado de archivo no es válido"
            }), 400
        item.archivado = data["archivado"]
        if item.archivado:
            item.activo = False

    nuevos = snapshot_modelo(
        item,
        (
            "nombre",
            "categoria",
            "unidad",
            "precio_unitario",
            "activo",
            "archivado"
        )
    )
    if anteriores == nuevos:
        return jsonify({
            "ok": False,
            "mensaje": "No hay cambios para guardar"
        }), 400

    try:
        registrar_auditoria(
            "inventario",
            item.id,
            "editar",
            anteriores=anteriores,
            nuevos=nuevos
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo actualizar el artículo de inventario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo actualizar el artículo de inventario"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Artículo de inventario actualizado",
        "articulo": {
            "id": item.id,
            **nuevos
        }
    })


@app.route(
    "/api/superadmin/inventario/<int:inventario_id>",
    methods=["DELETE"]
)
@roles_required("SuperAdmin")
def eliminar_inventario_superadmin(inventario_id):

    item = db.session.get(Inventario, inventario_id)
    if not item:
        return jsonify({
            "ok": False,
            "mensaje": "Artículo de inventario no encontrado"
        }), 404

    if inventario_tiene_historial(item):
        return jsonify({
            "ok": False,
            "mensaje": (
                "El artículo tiene compras, consumos o ajustes asociados. "
                "Archívalo para conservar el historial."
            )
        }), 409
    if item.stock != 0:
        return jsonify({
            "ok": False,
            "mensaje": (
                "El artículo mantiene stock. Ajusta el inventario a cero "
                "o archívalo antes de eliminarlo."
            )
        }), 409

    anteriores = snapshot_modelo(
        item,
        (
            "nombre",
            "categoria",
            "unidad",
            "stock",
            "precio_unitario",
            "activo",
            "archivado"
        )
    )
    try:
        registrar_auditoria(
            "inventario",
            item.id,
            "eliminar",
            anteriores=anteriores
        )
        db.session.delete(item)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo eliminar el artículo de inventario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo eliminar el artículo de inventario"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Artículo de inventario eliminado"
    })

@app.route("/productos")
def pantalla_productos():

    if "usuario_id" not in session:

        return redirect(
            "/login"
        )

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return redirect(
            "/dashboard"
        )

    asegurar_disponibilidad_del_dia()
    db.session.commit()

    # Activos primero; dentro de cada grupo, por nombre.
    productos = Producto.query.order_by(
        Producto.categoria,
        case((Producto.activo.is_(True), 0), else_=1),
        Producto.nombre
    ).all()

    con_historial = (
        productos_con_historial(productos)
        if session.get("rol") == "SuperAdmin"
        else set()
    )

    return render_template(
        "productos.html",
        # Pestaña inicial: "productos" o "disponibilidad" (?vista=...).
        vista_inicial=(
            "disponibilidad"
            if request.args.get("vista") == "disponibilidad"
            else "productos"
        ),
        categorias=obtener_categorias_productos(),
        productos_carta=[
            {
                "id": producto.id,
                "nombre": producto.nombre,
                "categoria": producto.categoria,
                "precio": producto.precio,
                "activo": bool(producto.activo),
                "imagen_url": url_imagen_producto(producto),
                "tiene_historial": producto.id in con_historial,
                **datos_disponibilidad(producto)
            }
            for producto in productos
        ]
    )


def productos_con_historial(productos):
    """Versión por lotes de producto_tiene_historial (mismo criterio)."""

    ids_con_detalle = {
        fila[0]
        for fila in db.session.query(DetalleCuenta.producto_id).distinct()
    }
    nombres_vendidos = {
        fila[0].casefold()
        for fila in db.session.query(Venta.producto).distinct()
        if fila[0]
    }
    nombres_auditados = {}
    for registro in Auditoria.query.filter_by(entidad="producto").all():
        for valores in (
            registro.valores_anteriores,
            registro.valores_nuevos
        ):
            if isinstance(valores, dict):
                nombre = valores.get("nombre")
                if isinstance(nombre, str) and nombre:
                    nombres_auditados.setdefault(
                        registro.entidad_id,
                        set()
                    ).add(nombre.casefold())

    resultado = set()
    for producto in productos:
        if producto.id in ids_con_detalle:
            resultado.add(producto.id)
            continue
        nombres = nombres_auditados.get(str(producto.id), set()) | {
            producto.nombre.casefold()
        }
        if nombres & nombres_vendidos:
            resultado.add(producto.id)
    return resultado

@app.route(
    "/api/productos/<int:producto_id>",
    methods=["PATCH"]
)
@app.route(
    "/api/superadmin/productos/<int:producto_id>",
    methods=["PATCH"]
)
@roles_required("SuperAdmin", "Administrador")
def editar_producto(producto_id):

    producto = db.session.get(
        Producto,
        producto_id
    )

    if not producto:

        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404

    data = datos_solicitud_producto()

    if data is None:

        return jsonify({
            "ok": False,
            "mensaje": "Los datos del producto no son válidos"
        }), 400

    if session.get("rol") == "Administrador" and set(data) != {"precio"}:
        return jsonify({
            "ok": False,
            "mensaje": "Los administradores solo pueden editar el precio del producto"
        }), 403

    if "imagen_url" in data:
        return jsonify({
            "ok": False,
            "mensaje": "La imagen debe subirse como archivo"
        }), 400

    asegurar_disponibilidad_del_dia(producto)
    disponibilidad, error_disponibilidad = parsear_disponibilidad(
        data,
        producto
    )
    if error_disponibilidad:
        return jsonify({
            "ok": False,
            "mensaje": error_disponibilidad
        }), 400

    campos_auditoria = CAMPOS_AUDITORIA_PRODUCTO + (
        CAMPOS_DISPONIBILIDAD if disponibilidad else ()
    )
    anterior = snapshot_modelo(
        producto,
        campos_auditoria
    )
    if "nombre" in data:
        nombre = data["nombre"]
        if (
            not isinstance(nombre, str)
            or not nombre.strip()
            or len(nombre.strip()) > 100
        ):
            return jsonify({
                "ok": False,
                "mensaje": "El nombre es obligatorio y no puede superar 100 caracteres"
            }), 400
        producto.nombre = nombre.strip()

    if "precio" in data:
        try:
            producto.precio = parsear_float(
                data["precio"],
                "El precio",
                minimo=0.01
            )
        except ValueError as exc:
            return jsonify({
                "ok": False,
                "mensaje": str(exc)
            }), 400

    if "categoria" in data:
        categoria = normalizar_categoria_producto(
            data["categoria"]
        )
        if categoria is None:
            return jsonify({
                "ok": False,
                "mensaje": "La categoría debe tener entre 1 y 50 caracteres"
            }), 400
        producto.categoria = categoria

    if "activo" in data:
        if not isinstance(data["activo"], bool):
            return jsonify({
                "ok": False,
                "mensaje": "El estado del producto no es válido"
            }), 400
        producto.activo = data["activo"]

    imagen_nueva_url = None
    if "imagen" in data:
        if not isinstance(data["imagen"], FileStorage):
            return jsonify({
                "ok": False,
                "mensaje": "La imagen debe subirse como archivo"
            }), 400
        # Primero se sube la nueva; la anterior solo se borra si todo
        # termina bien.
        imagen_nueva_url, error = subir_imagen_desde_archivo(data["imagen"])
        if error:
            db.session.rollback()
            return error
        producto.imagen_url = imagen_nueva_url

    if disponibilidad:
        aplicar_disponibilidad(producto, disponibilidad)

    nuevos = snapshot_modelo(
        producto,
        campos_auditoria
    )
    if anterior == nuevos:
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": "No hay cambios para guardar"
        }), 400

    try:
        registrar_auditoria(
            "producto",
            producto.id,
            "editar",
            anteriores=anterior,
            nuevos=nuevos
        )
        resolver_aviso_si_corresponde(producto)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo actualizar el producto")
        if imagen_nueva_url:
            # Se conserva la imagen anterior; la nueva queda huérfana.
            eliminar_imagen_producto(imagen_nueva_url)
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo actualizar el producto"
        }), 500

    if imagen_nueva_url and anterior["imagen_url"] != imagen_nueva_url:
        eliminar_imagen_si_no_se_usa(anterior["imagen_url"])

    return jsonify({
        "ok": True,
        "mensaje": "Producto actualizado",
        "producto": {
            "id": producto.id,
            **nuevos
        }
    })


@app.route(
    "/api/productos/<int:producto_id>/disponibilidad",
    methods=["PATCH"]
)
@roles_required("SuperAdmin", "Administrador")
def configurar_disponibilidad_producto(producto_id):
    """Ilimitado o cantidad limitada (con o sin reinicio diario)."""

    producto = db.session.get(Producto, producto_id)
    if not producto:
        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404

    data = obtener_json_dict()
    if data is None or set(data) - set(CAMPOS_DISPONIBILIDAD):
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de disponibilidad no son válidos"
        }), 400

    asegurar_disponibilidad_del_dia(producto)
    valores, error = parsear_disponibilidad(data, producto)
    if error or valores is None:
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": error or "Los datos de disponibilidad no son válidos"
        }), 400

    campos = ("nombre",) + CAMPOS_DISPONIBILIDAD
    anterior = snapshot_modelo(producto, campos)
    aplicar_disponibilidad(producto, valores)
    nuevos = snapshot_modelo(producto, campos)
    if anterior == nuevos:
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": "No hay cambios para guardar"
        }), 400

    try:
        registrar_auditoria(
            "producto",
            producto.id,
            "editar",
            anteriores=anterior,
            nuevos=nuevos
        )
        resolver_aviso_si_corresponde(producto)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo guardar la disponibilidad")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo guardar la disponibilidad"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Disponibilidad actualizada",
        "producto": {
            "id": producto.id,
            **datos_disponibilidad(producto)
        },
        "aviso_abierto": producto.id in ids_con_aviso_abierto()
    })


def texto_opcional(valor, maximo=250):
    """Motivo opcional: None si viene vacío; error si no es texto o es largo."""

    if valor is None:
        return None, None
    if not isinstance(valor, str):
        return None, "El motivo no es válido"
    valor = valor.strip()
    if len(valor) > maximo:
        return None, f"El motivo no puede superar {maximo} caracteres"
    return valor or None, None


def rango_dia(dia):
    """[00:00 del día, 00:00 del siguiente) para filtrar por fecha."""

    inicio = datetime.combine(dia, datetime.min.time())
    return inicio, inicio + timedelta(days=1)


@app.route(
    "/api/productos/<int:producto_id>/disponibilidad/reponer",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def reponer_disponibilidad_producto(producto_id):
    """Suma unidades de forma atómica (no pisa ventas simultáneas)."""

    data = obtener_json_dict()
    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de la reposición no son válidos"
        }), 400

    cantidad = data.get("cantidad")
    if isinstance(cantidad, str) and cantidad.strip().isdigit():
        cantidad = int(cantidad.strip())
    if (
        isinstance(cantidad, bool)
        or not isinstance(cantidad, int)
        or not 1 <= cantidad <= MAXIMO_REPOSICION
    ):
        return jsonify({
            "ok": False,
            "mensaje": (
                "La cantidad a reponer debe ser un número entero entre 1 y "
                f"{MAXIMO_REPOSICION}"
            )
        }), 400

    motivo, error = texto_opcional(data.get("motivo"))
    if error:
        return jsonify({"ok": False, "mensaje": error}), 400

    producto = db.session.get(Producto, producto_id)
    if not producto:
        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404
    if producto.ilimitado:
        return jsonify({
            "ok": False,
            "mensaje": "Este producto es ilimitado: no hace falta reponerlo"
        }), 400

    asegurar_disponibilidad_del_dia(producto)
    nueva = db.session.execute(
        update(Producto)
        .where(
            Producto.id == producto.id,
            Producto.ilimitado.is_(False),
            Producto.cantidad_disponible + cantidad
            <= MAXIMO_CANTIDAD_DISPONIBLE
        )
        .values(
            cantidad_disponible=Producto.cantidad_disponible + cantidad,
            fecha_disponibilidad=hoy_negocio()
        )
        .returning(Producto.cantidad_disponible)
        .execution_options(synchronize_session=False)
    ).scalar()
    expirar_disponibilidad([producto.id])
    if nueva is None:
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": (
                "No se pudo reponer: el producto es ilimitado o superaría "
                f"{MAXIMO_CANTIDAD_DISPONIBLE} unidades"
            )
        }), 400

    anterior = int(nueva) - cantidad
    try:
        db.session.add(MovimientoDisponibilidad(
            producto_id=producto.id,
            usuario_id=session["usuario_id"],
            tipo="reponer",
            cantidad_anterior=anterior,
            cantidad_nueva=int(nueva),
            motivo=motivo
        ))
        registrar_auditoria(
            "producto",
            producto.id,
            "reponer",
            anteriores={
                "nombre": producto.nombre,
                "cantidad_disponible": anterior
            },
            nuevos={
                "nombre": producto.nombre,
                "cantidad_disponible": int(nueva)
            },
            motivo=motivo
        )
        resolver_aviso_si_corresponde(producto)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo reponer el producto")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo reponer el producto"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": f"{producto.nombre}: +{cantidad} (quedan {int(nueva)})",
        "producto": {
            "id": producto.id,
            **datos_disponibilidad(producto)
        },
        "aviso_abierto": producto.id in ids_con_aviso_abierto()
    })


@app.route(
    "/api/productos/<int:producto_id>/avisos",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador", "Cajero")
def avisar_disponibilidad_producto(producto_id):
    """Aviso manual desde la caja: agotado o quedan pocas unidades."""

    producto = db.session.get(Producto, producto_id)
    if not producto or not producto.activo:
        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404

    asegurar_disponibilidad_del_dia(producto)
    if (
        producto.ilimitado
        or (producto.cantidad_disponible or 0) > UMBRAL_POCAS_UNIDADES
    ):
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": (
                "Solo se puede avisar de productos agotados o con "
                f"{UMBRAL_POCAS_UNIDADES} unidades o menos"
            )
        }), 400

    registrar_aviso(
        producto.id,
        producto.cantidad_disponible,
        "cajero",
        session["usuario_id"]
    )
    db.session.commit()

    return jsonify({
        "ok": True,
        "mensaje": "Aviso enviado a administración",
        "aviso_abierto": True
    })


@app.route("/api/disponibilidad/avisos/resumen")
@roles_required("SuperAdmin", "Administrador")
def resumen_avisos_disponibilidad():
    """Ligero: solo el número de avisos abiertos (campana de los admins)."""

    abiertos = db.session.query(func.count(AvisoDisponibilidad.id)).filter(
        AvisoDisponibilidad.resuelto.is_(False)
    ).scalar()
    return jsonify({
        "ok": True,
        "abiertos": int(abiertos or 0)
    })


@app.route("/api/disponibilidad/avisos")
@roles_required("SuperAdmin", "Administrador")
def listar_avisos_disponibilidad():
    """Avisos abiertos: primero los agotados y luego los más recientes."""

    asegurar_disponibilidad_del_dia()
    db.session.commit()

    avisado_por = aliased(Usuario)
    filas = db.session.query(
        AvisoDisponibilidad,
        Producto,
        avisado_por.nombre,
        avisado_por.usuario
    ).join(
        Producto,
        Producto.id == AvisoDisponibilidad.producto_id
    ).outerjoin(
        avisado_por,
        avisado_por.id == AvisoDisponibilidad.ultimo_aviso_por_id
    ).filter(
        AvisoDisponibilidad.resuelto.is_(False)
    ).order_by(
        case((condicion_agotado(), 0), else_=1),
        AvisoDisponibilidad.fecha_ultimo_aviso.desc(),
        AvisoDisponibilidad.id.desc()
    ).all()

    return jsonify({
        "ok": True,
        "avisos": [
            {
                "id": aviso.id,
                "motivo": aviso.motivo,
                "origen": aviso.origen,
                "veces_avisado": aviso.veces_avisado,
                # None: el último aviso fue automático.
                "avisado_por": (nombre or usuario) if aviso.ultimo_aviso_por_id else None,
                "fecha_ultimo_aviso": aviso.fecha_ultimo_aviso.isoformat(timespec="seconds"),
                "producto": {
                    "id": producto.id,
                    "nombre": producto.nombre,
                    "categoria": producto.categoria,
                    **datos_disponibilidad(producto)
                }
            }
            for aviso, producto, nombre, usuario in filas
        ]
    })


@app.route(
    "/api/disponibilidad/avisos/<int:aviso_id>/descartar",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def descartar_aviso_disponibilidad(aviso_id):
    """Para cuando no se hará más hoy. Motivo opcional."""

    data = obtener_json_dict() or {}
    motivo, error = texto_opcional(data.get("motivo"))
    if error:
        return jsonify({"ok": False, "mensaje": error}), 400

    aviso = db.session.get(AvisoDisponibilidad, aviso_id)
    if not aviso:
        return jsonify({
            "ok": False,
            "mensaje": "Aviso no encontrado"
        }), 404
    if aviso.resuelto:
        return jsonify({
            "ok": False,
            "mensaje": "El aviso ya estaba resuelto"
        }), 409

    producto = db.session.get(Producto, aviso.producto_id)
    try:
        resolver_aviso(producto, "descartado", motivo)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo descartar el aviso")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo descartar el aviso"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Aviso descartado"
    })


def seccion_disponibilidad(producto, cargado_hoy):
    """Sección del panel: "agotados", "por_cargar", "pocos" o "disponibles".

    "Por cargar hoy": con reinicio diario, en 0 y sin reposición ni
    fijación hoy (normalmente al abrir); no cuenta como agotado.
    """

    cantidad = int(producto.cantidad_disponible or 0)
    if cantidad <= 0:
        if producto.reinicio_diario and not cargado_hoy:
            return "por_cargar"
        return "agotados"
    if cantidad <= UMBRAL_POCAS_UNIDADES:
        return "pocos"
    return "disponibles"


@app.route("/api/disponibilidad")
@roles_required("SuperAdmin", "Administrador")
def api_disponibilidad():
    """Panel "Disponibilidad de hoy" en una sola petición (sin N+1)."""

    asegurar_disponibilidad_del_dia()
    db.session.commit()

    hoy = hoy_negocio()
    inicio, fin = rango_dia(hoy)

    productos = Producto.query.filter(
        Producto.activo.is_(True),
        Producto.ilimitado.is_(False)
    ).order_by(
        Producto.categoria,
        Producto.nombre
    ).all()
    ids = [producto.id for producto in productos]

    def unidades_por_producto(*condiciones):
        if not ids:
            return {}
        return {
            producto_id: int(total or 0)
            for producto_id, total in db.session.query(
                DetalleCuenta.producto_id,
                func.sum(DetalleCuenta.cantidad)
            ).join(
                Cuenta,
                Cuenta.id == DetalleCuenta.cuenta_id
            ).filter(
                DetalleCuenta.producto_id.in_(ids),
                *condiciones
            ).group_by(
                DetalleCuenta.producto_id
            )
        }

    # Cobradas hoy (las anuladas y canceladas no están "confirmada").
    vendidas = unidades_por_producto(
        Cuenta.estado == "confirmada",
        Cuenta.fecha_cierre >= inicio,
        Cuenta.fecha_cierre < fin
    )
    en_abiertas = unidades_por_producto(Cuenta.estado == "abierta")
    cargados_hoy = {
        fila[0]
        for fila in db.session.query(
            MovimientoDisponibilidad.producto_id
        ).filter(
            MovimientoDisponibilidad.producto_id.in_(ids),
            MovimientoDisponibilidad.tipo.in_(TIPOS_CARGA_DISPONIBILIDAD),
            MovimientoDisponibilidad.fecha >= inicio,
            MovimientoDisponibilidad.fecha < fin
        ).distinct()
    } if ids else set()
    avisos = ids_con_aviso_abierto()

    return jsonify({
        "ok": True,
        "hoy": hoy.isoformat(),
        "umbral": UMBRAL_POCAS_UNIDADES,
        "productos": [
            {
                "id": producto.id,
                "nombre": producto.nombre,
                "categoria": producto.categoria,
                **datos_disponibilidad(producto),
                "vendidas_hoy": vendidas.get(producto.id, 0),
                "en_cuentas_abiertas": en_abiertas.get(producto.id, 0),
                "aviso_abierto": producto.id in avisos,
                "seccion": seccion_disponibilidad(
                    producto,
                    producto.id in cargados_hoy
                )
            }
            for producto in productos
        ]
    })


@app.route("/api/disponibilidad/movimientos")
@roles_required("SuperAdmin", "Administrador")
def api_movimientos_disponibilidad():
    """Historial paginado, del más reciente al más antiguo.

    Filtros: producto_id, tipo y fecha (AAAA-MM-DD; vacía = todos los días).
    """

    try:
        pagina = max(int(request.args.get("pagina", 1)), 1)
    except (TypeError, ValueError):
        pagina = 1

    usuario_movimiento = aliased(Usuario)
    consulta = db.session.query(
        MovimientoDisponibilidad,
        Producto.nombre,
        usuario_movimiento.nombre,
        usuario_movimiento.usuario
    ).join(
        Producto,
        Producto.id == MovimientoDisponibilidad.producto_id
    ).outerjoin(
        usuario_movimiento,
        usuario_movimiento.id == MovimientoDisponibilidad.usuario_id
    )

    producto_id = request.args.get("producto_id", "").strip()
    if producto_id:
        if not producto_id.isdigit():
            return jsonify({
                "ok": False,
                "mensaje": "El producto seleccionado no es válido"
            }), 400
        consulta = consulta.filter(
            MovimientoDisponibilidad.producto_id == int(producto_id)
        )

    tipo = request.args.get("tipo", "").strip()
    if tipo:
        if tipo not in TIPOS_MOVIMIENTO_DISPONIBILIDAD:
            return jsonify({
                "ok": False,
                "mensaje": "El tipo de movimiento no es válido"
            }), 400
        consulta = consulta.filter(MovimientoDisponibilidad.tipo == tipo)

    fecha = request.args.get("fecha", "").strip()
    if fecha:
        try:
            inicio, fin = rango_dia(datetime.strptime(fecha, "%Y-%m-%d").date())
        except ValueError:
            return jsonify({
                "ok": False,
                "mensaje": "Selecciona un día válido"
            }), 400
        consulta = consulta.filter(
            MovimientoDisponibilidad.fecha >= inicio,
            MovimientoDisponibilidad.fecha < fin
        )

    total = consulta.count()
    paginas = max(
        (total + MOVIMIENTOS_DISPONIBILIDAD_POR_PAGINA - 1)
        // MOVIMIENTOS_DISPONIBILIDAD_POR_PAGINA,
        1
    )
    pagina = min(pagina, paginas)
    filas = consulta.order_by(
        MovimientoDisponibilidad.fecha.desc(),
        MovimientoDisponibilidad.id.desc()
    ).offset(
        (pagina - 1) * MOVIMIENTOS_DISPONIBILIDAD_POR_PAGINA
    ).limit(
        MOVIMIENTOS_DISPONIBILIDAD_POR_PAGINA
    ).all()

    productos_filtro = db.session.query(
        Producto.id,
        Producto.nombre
    ).filter(
        Producto.id.in_(
            db.session.query(MovimientoDisponibilidad.producto_id).distinct()
        )
    ).order_by(
        Producto.nombre
    ).all()

    return jsonify({
        "ok": True,
        "movimientos": [
            {
                "id": movimiento.id,
                "fecha": movimiento.fecha.isoformat(timespec="seconds"),
                "producto_id": movimiento.producto_id,
                "producto": nombre_producto,
                "tipo": movimiento.tipo,
                "cantidad_anterior": movimiento.cantidad_anterior,
                "cantidad_nueva": movimiento.cantidad_nueva,
                "diferencia": (
                    movimiento.cantidad_nueva - movimiento.cantidad_anterior
                ),
                # None: automático (reinicio diario).
                "usuario": (nombre or usuario) if movimiento.usuario_id else None,
                "motivo": movimiento.motivo
            }
            for movimiento, nombre_producto, nombre, usuario in filas
        ],
        "paginacion": {
            "pagina": pagina,
            "paginas": paginas,
            "total": total
        },
        "productos": [
            {"id": fila.id, "nombre": fila.nombre}
            for fila in productos_filtro
        ]
    })


@app.route("/disponibilidad")
def pantalla_disponibilidad():
    """Ahora es una pestaña de la Carta: los enlaces antiguos siguen valiendo."""

    if "usuario_id" not in session:
        return redirect("/login")

    if session.get("rol") not in ("SuperAdmin", "Administrador"):
        return "No autorizado", 403

    # Se conservan los parámetros (filtros) que traiga el enlace.
    parametros = [
        (clave, valor)
        for clave, valor in request.args.items(multi=True)
        if clave != "vista"
    ]
    return redirect(
        "/productos?" + urlencode([("vista", "disponibilidad"), *parametros])
    )

@app.route("/api/productos/<int:id>/desactivar",
           methods=["POST"])
@roles_required("SuperAdmin", "Administrador")
def desactivar_producto(id):

    producto = db.session.get(Producto, id)
    if not producto:
        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404
    anterior = snapshot_modelo(
        producto,
        ("nombre", "categoria", "precio", "activo")
    )
    producto.activo = False
    try:
        registrar_auditoria(
            "producto",
            producto.id,
            "desactivar",
            anteriores=anterior,
            nuevos=snapshot_modelo(
                producto,
                ("nombre", "categoria", "precio", "activo")
            )
        )
        resolver_aviso_si_corresponde(producto)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo desactivar el producto")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo desactivar el producto"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Producto desactivado"
    })

@app.route("/api/productos/<int:id>/activar",
           methods=["POST"])
@roles_required("SuperAdmin", "Administrador")
def activar_producto(id):

    producto = db.session.get(Producto, id)
    if not producto:
        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404
    anterior = snapshot_modelo(
        producto,
        ("nombre", "categoria", "precio", "activo")
    )
    producto.activo = True
    try:
        registrar_auditoria(
            "producto",
            producto.id,
            "activar",
            anteriores=anterior,
            nuevos=snapshot_modelo(
                producto,
                ("nombre", "categoria", "precio", "activo")
            )
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo activar el producto")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo activar el producto"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Producto activado"
    })

@app.route("/api/caja/apertura", methods=["POST"])
def abrir_caja():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    data = obtener_json_dict()

    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de la apertura no son válidos"
        }), 400

    caja_abierta = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()

    if caja_abierta:

        return jsonify({
            "ok": False,
            "mensaje": "Ya tienes una caja abierta"
        }), 400

    # El dinero inicial se calcula aquí a partir del conteo por
    # denominaciones; cualquier total enviado por el cliente se ignora.
    if "desglose_efectivo" not in data:
        return jsonify({
            "ok": False,
            "mensaje": "Falta el conteo del efectivo por denominaciones"
        }), 400

    try:
        desglose_efectivo, apertura = parsear_desglose_efectivo(
            data.get("desglose_efectivo")
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    caja = Caja(
        apertura=apertura,
        apertura_desglose_efectivo=desglose_efectivo,
        usuario_id=session["usuario_id"]
    )

    db.session.add(caja)
    db.session.commit()

    return jsonify({
        "ok": True,
        "apertura": apertura,
        "desglose_efectivo": desglose_efectivo
    })

@app.route("/api/caja")
def estado_caja():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    caja = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()

    if not caja:

        return jsonify({
            "abierta": False
        })

    gastos_caja = Gasto.query.filter_by(
    caja_id=caja.id
    ).all()

    ventas_por_metodo = resumen_ventas_caja(caja.id)

    total_gastos = sum(
        gasto.valor
        for gasto in gastos_caja
    )

    caja_esperada = (
        caja.apertura +
        ventas_por_metodo["Efectivo"] -
        total_gastos
    )

    cuentas_abiertas = Cuenta.query.filter_by(
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).count()

    return jsonify({
        "abierta": True,
        "caja_id": caja.id,
        "apertura": caja.apertura,
        "ventas": ventas_por_metodo["total"],
        "ventas_efectivo": ventas_por_metodo["Efectivo"],
        "ventas_transferencia": ventas_por_metodo["Transferencia"],
        "ventas_tarjeta": ventas_por_metodo["Tarjeta"],
        "gastos": total_gastos,
        "esperada": caja_esperada,
        "cuentas_abiertas": cuentas_abiertas
    })

@app.route(
    "/api/caja/cierre",
    methods=["POST"]
)
def cerrar_caja():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    caja = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()

    if not caja:

        return jsonify({
            "ok": False,
            "mensaje": "No tienes una caja abierta"
        }), 400

    cuentas_abiertas = Cuenta.query.filter_by(
    usuario_id=session["usuario_id"],
    estado="abierta"
    ).count()

    if cuentas_abiertas > 0:

        return jsonify({
            "ok": False,
            "mensaje": (
                f"No puedes cerrar la caja. "
                f"Tienes {cuentas_abiertas} "
                f"cuenta(s) abierta(s). "
                f"Confírmalas o cancélalas primero."
            )
    }), 400
    
    data = obtener_json_dict()

    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos del cierre no son válidos"
        }), 400

    gastos_caja = Gasto.query.filter_by(
    caja_id=caja.id
    ).all()

    ventas_por_metodo = resumen_ventas_caja(caja.id)

    total_gastos = sum(
        gasto.valor
        for gasto in gastos_caja
    )

    cantidad_cuentas_cobradas = db.session.query(
        func.count(Cuenta.id)
    ).filter(
        Cuenta.caja_id == caja.id,
        Cuenta.estado == "confirmada"
    ).scalar()

    esperada = (
        caja.apertura +
        ventas_por_metodo["Efectivo"] -
        total_gastos
    )

    # El efectivo se calcula aquí a partir del conteo por denominaciones;
    # cualquier total enviado por el cliente se ignora.
    if "desglose_efectivo" not in data:
        return jsonify({
            "ok": False,
            "mensaje": "Falta el conteo del efectivo por denominaciones"
        }), 400

    try:
        desglose_efectivo, cierre_efectivo = parsear_desglose_efectivo(
            data.get("desglose_efectivo")
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    desactivar_electronicos = data.get(
        "desactivar_electronicos",
        False
    )

    if not isinstance(desactivar_electronicos, bool):
        return jsonify({
            "ok": False,
            "mensaje": "La opción de pagos electrónicos no es válida"
        }), 400

    try:
        cierre_transferencia = parsear_float(
            data.get("cierre_transferencia") or 0,
            "El total de transferencias",
            minimo=0
        )
        cierre_tarjeta = parsear_float(
            data.get("cierre_tarjeta") or 0,
            "El total de tarjetas",
            minimo=0
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    if desactivar_electronicos:
        cierre_transferencia = 0
        cierre_tarjeta = 0

    recaudo_neto = round(
        cierre_efectivo +
        cierre_transferencia +
        cierre_tarjeta -
        total_gastos,
        2
    )

    diferencia = (
        cierre_efectivo -
        esperada
    )

    caja.cierre_real = cierre_efectivo
    caja.cierre_efectivo = cierre_efectivo
    caja.cierre_transferencia = cierre_transferencia
    caja.cierre_tarjeta = cierre_tarjeta
    caja.cierre_desglose_efectivo = desglose_efectivo
    caja.diferencia = diferencia
    caja.fecha_cierre = ahora_negocio()
    caja.abierta = False

    db.session.commit()

    return jsonify({
        "ok": True,
        "cierre_efectivo": cierre_efectivo,
        "desglose_efectivo": desglose_efectivo,
        "cierre_transferencia": cierre_transferencia,
        "cierre_tarjeta": cierre_tarjeta,
        "total_gastos": round(total_gastos, 2),
        "recaudo_neto": recaudo_neto,
        "cantidad_cuentas_cobradas": cantidad_cuentas_cobradas
    })

@app.route("/api/cajas")
def listar_cajas():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    cajas = Caja.query.filter_by(
        usuario_id=session["usuario_id"]
    ).order_by(
        Caja.fecha.desc()
    ).all()

    return jsonify([
        {
            "id": caja.id,

            "fecha": caja.fecha.strftime(
                "%d/%m/%Y %H:%M"
            ),

            "apertura": caja.apertura,

            "cierre_real": caja.cierre_real,

            "diferencia": caja.diferencia,

            "abierta": caja.abierta
        }

        for caja in cajas
    ])

@app.route("/cajas")
def pantalla_cajas():

    if "usuario_id" not in session:

        return redirect(
            "/login"
        )

    return redirect(
        "/dashboard"
    )

@app.route("/api/inventario")
def listar_inventario():

    if "usuario" not in session:

        return jsonify({
            "ok": False
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return jsonify({
            "ok": False
        }), 403

    inventario = Inventario.query.order_by(
        Inventario.nombre
    ).all()

    return jsonify([
        {
            "id": i.id,

            "nombre": i.nombre,

            "categoria": i.categoria,

            "stock": i.stock,

            "unidad": i.unidad,

            "precio_compra": i.precio_compra,

            "precio_unitario": i.precio_unitario,

            "valor_total": i.stock * i.precio_unitario
        }

        for i in inventario
    ])

def formatear_stock_inventario(stock):
    """Stock sin decimales cuando es entero (igual que mostraba la tabla)."""
    stock = stock or 0
    return int(stock) if stock == int(stock) else stock


def agrupar_inventario_para_vista(inventario, totales_categoria):
    """Datos de "Stock actual" para la tabla (tablet/PC) y las tarjetas (móvil).

    Ambas vistas salen de aquí para que no se desincronicen. `inventario`
    viene ordenado por categoría; `totales_categoria` es
    {categoria: (valor, productos)} sobre el mismo filtro, para que el
    subtotal sea el de toda la categoría aunque esté repartida en páginas.
    """
    grupos = []

    for item in inventario:
        if not grupos or grupos[-1]["categoria"] != item.categoria:
            valor_categoria, productos_categoria = totales_categoria.get(
                item.categoria,
                (0, 0)
            )
            grupos.append({
                "categoria": item.categoria,
                "subtotal": valor_categoria or 0,
                "productos_categoria": productos_categoria or 0,
                "filas": [],
            })

        grupos[-1]["filas"].append({
            "item": item,
            "stock": formatear_stock_inventario(item.stock),
            "valor": (item.stock or 0) * (item.precio_unitario or 0),
        })

    for grupo in grupos:
        grupo["productos_en_pagina"] = len(grupo["filas"])
        grupo["parcial"] = grupo["productos_categoria"] > len(grupo["filas"])

    return grupos


@app.route("/inventario")
def pantalla_inventario():

    if "usuario_id" not in session:

        return redirect(
            "/login"
        )

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return redirect(
            "/dashboard"
        )

    pagina = request.args.get(
        "pagina",
        default=1,
        type=int
    )

    categorias = obtener_categorias_inventario()

    categoria_actual = request.args.get(
        "categoria",
        default="",
        type=str
    ).strip()

    if categoria_actual not in categorias:
        categoria_actual = ""

    producto_actual_id = request.args.get(
        "producto",
        default="",
        type=str
    ).strip()
    producto_balance = None

    if producto_actual_id:
        try:
            producto_balance = db.session.get(
                Inventario,
                int(producto_actual_id)
            )
        except ValueError:
            producto_balance = None

    if producto_balance is None:
        producto_actual_id = ""

    por_pagina = 10

    if pagina < 1:

        pagina = 1

    consulta = Inventario.query

    if categoria_actual and not producto_balance:
        consulta = consulta.filter_by(
            categoria=categoria_actual
        )

    if producto_balance:
        consulta = consulta.filter_by(
            id=producto_balance.id
        )

    totales_categoria = {
        categoria: (valor, productos)
        for categoria, valor, productos in consulta.with_entities(
            Inventario.categoria,
            func.coalesce(
                func.sum(Inventario.stock * Inventario.precio_unitario),
                0
            ),
            func.count(Inventario.id)
        ).group_by(
            Inventario.categoria
        ).all()
    }

    consulta = consulta.order_by(
        Inventario.categoria,
        Inventario.nombre
    )

    total_registros = consulta.count()

    total_paginas = max(
        1,
        (
            total_registros +
            por_pagina -
            1
        ) // por_pagina
    )

    if pagina > total_paginas:

        pagina = total_paginas

    inventario = consulta.offset(
        (pagina - 1) * por_pagina
    ).limit(
        por_pagina
    ).all()

    balance_consulta = db.session.query(
        func.coalesce(
            func.sum(Inventario.stock * Inventario.precio_unitario),
            0
        )
    )

    if categoria_actual and not producto_balance:
        balance_consulta = balance_consulta.filter_by(
            categoria=categoria_actual
        )

    if producto_balance:
        balance_consulta = balance_consulta.filter_by(
            id=producto_balance.id
        )

    balance_inventario = balance_consulta.scalar() or 0

    balance_total_inventario = db.session.query(
        func.coalesce(
            func.sum(Inventario.stock * Inventario.precio_unitario),
            0
        )
    ).scalar() or 0

    return render_template(
        "inventario.html",
        config_compra=configuracion_formulario_compra(),
        estado_conteos=estado_conteos_inventario(),
        abrir_nueva_compra=request.args.get("compra") == "nueva",
        inventario=inventario,
        grupos_inventario=agrupar_inventario_para_vista(
            inventario,
            totales_categoria
        ),
        categorias=categorias,
        categoria_actual=categoria_actual,
        productos_filtro=Inventario.query.order_by(
            Inventario.nombre
        ).all(),
        producto_actual_id=producto_actual_id,
        producto_balance=producto_balance,
        balance_inventario=balance_inventario,
        balance_total_inventario=balance_total_inventario,
        pagina_actual=pagina,
        total_paginas=total_paginas,
        total_registros=total_registros,
        inventario_con_historial={
            item.id
            for item in inventario
            if inventario_tiene_historial(item)
        }
    )

@app.route("/compras")
def pantalla_compras():

    if "usuario_id" not in session:

        return redirect(
            "/login"
        )

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return redirect(
            "/dashboard"
        )

    return redirect(
        "/inventario/compras"
    )

@app.route("/consumos")
def pantalla_consumos():

    if "usuario_id" not in session:

        return redirect(
            "/login"
        )

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return redirect(
            "/dashboard"
        )

    return redirect(
        "/inventario/ajustes"
    )

@app.route(
    "/api/inventario",
    methods=["POST"]
)
@app.route(
    "/api/superadmin/inventario",
    methods=["POST"]
)
def crear_item_inventario():
    """Deshabilitado: los artículos nuevos entran con su compra (o en el
    conteo inicial)."""

    if "usuario_id" not in session:
        return jsonify({"ok": False, "mensaje": "Sesión no iniciada"}), 401
    return jsonify({
        "ok": False,
        "mensaje": MENSAJE_CREAR_ARTICULO_DESHABILITADO
    }), 410

@app.route(
    "/setup",
    methods=["POST"]
)
def crear_superadmin():

    if Usuario.query.first():

        return jsonify({
            "ok": False,
            "mensaje": "La configuración inicial ya fue completada"
        }), 409

    setup_token = os.environ.get("SETUP_TOKEN", "")
    if len(setup_token) < 32:
        return jsonify({
            "ok": False,
            "mensaje": (
                "La configuración inicial no está habilitada. "
                "Configura SETUP_TOKEN en el servidor."
            )
        }), 503

    token_proporcionado = request.headers.get(
        "X-Setup-Token",
        ""
    )
    if not hmac.compare_digest(
        token_proporcionado.encode("utf-8"),
        setup_token.encode("utf-8")
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Token de configuración inválido"
        }), 401

    data = obtener_json_dict()

    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de registro no son válidos"
        }), 400

    nombre = data.get("nombre")
    if not isinstance(nombre, str) or not nombre.strip() or len(nombre.strip()) > 100:
        return jsonify({
            "ok": False,
            "mensaje": "El nombre es obligatorio y no puede superar 100 caracteres"
        }), 400

    usuario_login = data.get("usuario")
    if (
        not isinstance(usuario_login, str)
        or not usuario_login.strip()
        or len(usuario_login.strip()) > 100
    ):
        return jsonify({
            "ok": False,
            "mensaje": "El usuario es obligatorio y no puede superar 100 caracteres"
        }), 400

    password = data.get("password")

    if not isinstance(password, str) or len(password) < 6:
        return jsonify({
            "ok": False,
            "mensaje": "La contraseña debe tener al menos 6 caracteres"
        }), 400

    password_hash = generate_password_hash(password)

    usuario = Usuario(
        nombre=nombre.strip(),
        usuario=usuario_login.strip(),
        password_hash=password_hash,
        rol="SuperAdmin"
    )

    db.session.add(usuario)

    db.session.commit()

    return jsonify({
        "ok": True
    })

@app.route(
    "/login",
    methods=["POST"]
)
def login_post():

    data = request.get_json() or {}

    usuario = Usuario.query.filter_by(
        usuario=data.get("usuario", "")
    ).first()

    if not usuario:

        return jsonify({
            "ok": False
        })

    if not check_password_hash(
        usuario.password_hash,
        data.get("password", "")
    ):

        return jsonify({
            "ok": False
        })

    if not usuario.activo:

        return jsonify({
            "ok": False,
            "mensaje": "Este usuario está desactivado. Contacta con un administrador."
        }), 403

    version = db.session.get(
        VersionSesionUsuario,
        usuario.id
    )
    if version is None:
        version = VersionSesionUsuario(
            usuario_id=usuario.id,
            token=secrets.token_urlsafe(32)
        )
        db.session.add(version)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("No se pudo inicializar la sesión del usuario")
            return jsonify({
                "ok": False,
                "mensaje": "No se pudo iniciar sesión. Inténtalo nuevamente."
            }), 500

    session.clear()
    session["usuario_id"] = usuario.id
    session["usuario"] = usuario.usuario
    session["nombre"] = usuario.nombre or usuario.usuario
    session["rol"] = usuario.rol
    session["auth_token"] = version.token

    return jsonify({
        "ok": True
    })


@app.before_request
def validar_usuario_activo():

    usuario_id = session.get("usuario_id")

    if usuario_id is None or request.endpoint in [
        "login",
        "login_post",
        "setup",
        "crear_superadmin"
    ]:
        return None

    usuario = db.session.get(
        Usuario,
        usuario_id
    )

    if usuario and usuario.activo:
        version = db.session.get(
            VersionSesionUsuario,
            usuario.id
        )
        if (
            not version
            or not isinstance(session.get("auth_token"), str)
            or not secrets.compare_digest(
                session.get("auth_token", ""),
                version.token
            )
        ):
            session.clear()
            if request.path.startswith("/api/"):
                return jsonify({
                    "ok": False,
                    "mensaje": "La sesión fue cerrada por un cambio de seguridad"
                }), 401
            return redirect("/login")

        session["usuario"] = usuario.usuario
        session["nombre"] = usuario.nombre or usuario.usuario
        session["rol"] = usuario.rol
        return None

    session.clear()

    if request.path.startswith("/api/"):
        return jsonify({
            "ok": False,
            "mensaje": "La cuenta está desactivada o ya no existe"
        }), 401

    return redirect("/login")


@app.teardown_request
def descartar_transaccion_pendiente(_exc):
    # Si una petición sale con error después de bloquear el Fondo
    # (BEGIN IMMEDIATE en SQLite), no dejamos la transacción abierta.
    db.session.rollback()


@app.route("/logout")
def logout():

    session.clear()

    return redirect(
        "/login"
    )

@app.route("/api/usuarios")
@roles_required("SuperAdmin", "Administrador")
def listar_usuarios():

    usuarios = Usuario.query.order_by(
        Usuario.usuario
    ).all()

    return jsonify([
        {
            "id": u.id,
            "nombre": u.nombre or u.usuario,
            "usuario": u.usuario,
            "rol": u.rol,
            "activo": u.activo,
            "archivado": u.archivado,
            "es_actual": u.id == session["usuario_id"],
            "puede_administrar": (
                session.get("rol") == "SuperAdmin"
                or u.rol in ("Cajero", "Consulta")
                or u.id == session.get("usuario_id")
            ),
            "puede_editar": session.get("rol") == "SuperAdmin",
            "puede_editar_nombre": (
                session.get("rol") == "SuperAdmin"
                or u.rol in ("Cajero", "Consulta")
                or u.id == session.get("usuario_id")
            ),
            "puede_cambiar_estado": (
                session.get("rol") == "SuperAdmin"
                or (
                    session.get("rol") == "Administrador"
                    and u.rol in ("Cajero", "Consulta")
                )
            ),
            "puede_cambiar_password": (
                session.get("rol") == "SuperAdmin"
                or u.rol in ("Cajero", "Consulta")
                or u.id == session.get("usuario_id")
            ),
            "puede_eliminar": session.get("rol") == "SuperAdmin",
            "tiene_historial": usuario_tiene_historial(u)
        }

        for u in usuarios
    ])

@app.route(
    "/api/usuarios",
    methods=["POST"]
)
@app.route(
    "/api/superadmin/usuarios",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def crear_usuario():

    data = obtener_json_dict()
    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos del usuario no son válidos"
        }), 400

    nombre = data.get("nombre")
    if not isinstance(nombre, str) or not nombre.strip() or len(nombre.strip()) > 100:
        return jsonify({
            "ok": False,
            "mensaje": "El nombre es obligatorio y no puede superar 100 caracteres"
        }), 400

    rol_nuevo = data.get("rol")
    if rol_nuevo not in [
        "SuperAdmin",
        "Administrador",
        "Cajero",
        "Consulta"
    ]:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona un rol válido"
        }), 400

    if rol_nuevo == "SuperAdmin":
        return jsonify({
            "ok": False,
            "mensaje": MENSAJE_UNICO_SUPERADMIN
        }), 409

    if (
        session.get("rol") == "Administrador"
        and rol_nuevo not in ("Cajero", "Consulta")
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Los administradores solo pueden crear usuarios Cajero o Consulta"
        }), 403

    usuario_login = data.get("usuario")
    if (
        not isinstance(usuario_login, str)
        or not usuario_login.strip()
        or len(usuario_login.strip()) > 100
    ):
        return jsonify({
            "ok": False,
            "mensaje": "El usuario es obligatorio y no puede superar 100 caracteres"
        }), 400

    password = data.get("password")
    if not isinstance(password, str) or len(password) < 6:
        return jsonify({
            "ok": False,
            "mensaje": "La contraseña debe tener al menos 6 caracteres"
        }), 400

    usuario_login = usuario_login.strip()
    existe = Usuario.query.filter_by(
        usuario=usuario_login
    ).first()

    if existe:

        return jsonify({
            "ok": False,
            "mensaje": "Usuario ya existe"
        }), 409

    nuevo_usuario = Usuario(

        nombre=nombre.strip(),

        usuario=usuario_login,

        password_hash=
        generate_password_hash(
            password
        ),

        rol=rol_nuevo
    )

    db.session.add(
        nuevo_usuario
    )

    try:
        db.session.flush()
        registrar_auditoria(
            "usuario",
            nuevo_usuario.id,
            "crear",
            nuevos={
                "nombre": nuevo_usuario.nombre,
                "usuario": nuevo_usuario.usuario,
                "rol": nuevo_usuario.rol,
                "activo": nuevo_usuario.activo,
                "archivado": nuevo_usuario.archivado
            }
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo crear el usuario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo crear el usuario"
        }), 500

    return jsonify({
        "ok": True
    })

@app.route(
    "/api/usuarios/<int:usuario_id>/nombre",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def actualizar_nombre_usuario(usuario_id):

    usuario = db.session.get(Usuario, usuario_id)
    if not usuario:
        return jsonify({
            "ok": False,
            "mensaje": "Usuario no encontrado"
        }), 404

    if (
        session.get("rol") == "Administrador"
        and usuario.rol not in ("Cajero", "Consulta")
        and usuario.id != session.get("usuario_id")
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Los administradores solo pueden editar su propio nombre y el de Cajeros o usuarios de Consulta"
        }), 403
    if not puede_administrar_usuario(usuario):
        return jsonify({
            "ok": False,
            "mensaje": "No tienes permiso para modificar este usuario"
        }), 403

    data = obtener_json_dict()
    nombre = data.get("nombre") if data else None
    if not isinstance(nombre, str) or not nombre.strip() or len(nombre.strip()) > 100:
        return jsonify({
            "ok": False,
            "mensaje": "El nombre es obligatorio y no puede superar 100 caracteres"
        }), 400

    anterior = {
        "nombre": usuario.nombre,
        "usuario": usuario.usuario,
        "rol": usuario.rol,
        "activo": usuario.activo,
        "archivado": usuario.archivado
    }
    usuario.nombre = nombre.strip()
    try:
        registrar_auditoria(
            "usuario",
            usuario.id,
            "editar",
            anteriores=anterior,
            nuevos={
                "nombre": usuario.nombre,
                "usuario": usuario.usuario,
                "rol": usuario.rol,
                "activo": usuario.activo,
                "archivado": usuario.archivado
            }
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo actualizar el nombre del usuario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo actualizar el nombre del usuario"
        }), 500

    if usuario.id == session.get("usuario_id"):
        session["nombre"] = usuario.nombre

    return jsonify({
        "ok": True,
        "mensaje": "Nombre actualizado correctamente"
    })

@app.route(
    "/api/usuarios/<int:usuario_id>/password",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def cambiar_password_usuario(usuario_id):

    usuario = db.session.get(Usuario, usuario_id)
    if not usuario:
        return jsonify({
            "ok": False,
            "mensaje": "Usuario no encontrado"
        }), 404

    if not puede_administrar_usuario(usuario):
        return jsonify({
            "ok": False,
            "mensaje": (
                "Los administradores solo pueden cambiar contraseñas "
                "de cajeros, usuarios de consulta y su propia cuenta"
            )
        }), 403

    data = obtener_json_dict()
    password = data.get("password") if data else None
    if not isinstance(password, str) or len(password) < 6:
        return jsonify({
            "ok": False,
            "mensaje": "La contraseña debe tener al menos 6 caracteres"
        }), 400

    usuario.password_hash = generate_password_hash(password)
    rotar_version_sesion(usuario.id)
    try:
        registrar_auditoria(
            "usuario",
            usuario.id,
            "restablecer_password",
            anteriores={"password": "[redactada]"},
            nuevos={"password": "[redactada]"}
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo restablecer la contraseña")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo restablecer la contraseña"
        }), 500

    sesion_cerrada = usuario.id == session.get("usuario_id")
    if sesion_cerrada:
        session.clear()

    return jsonify({
        "ok": True,
        "mensaje": f"Contraseña de {usuario.usuario} actualizada correctamente",
        "sesion_cerrada": sesion_cerrada
    })


@app.route(
    "/api/usuarios/<int:usuario_id>/estado",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def cambiar_estado_usuario(usuario_id):

    data = request.get_json() or {}
    activo = data.get("activo")

    if not isinstance(activo, bool):

        return jsonify({
            "ok": False,
            "mensaje": "El estado solicitado no es válido"
        }), 400

    usuario = db.session.get(
        Usuario,
        usuario_id
    )

    if not usuario:

        return jsonify({
            "ok": False,
            "mensaje": "Usuario no encontrado"
        }), 404

    if (
        session.get("rol") == "Administrador"
        and usuario.rol not in ("Cajero", "Consulta")
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Los administradores solo pueden activar o desactivar Cajeros y usuarios de Consulta"
        }), 403
    if (
        session.get("rol") != "Administrador"
        and not puede_administrar_usuario(usuario)
    ):
        return jsonify({
            "ok": False,
            "mensaje": (
                "Los administradores solo pueden modificar cajeros, "
                "usuarios de consulta y su propia cuenta"
            )
        }), 403

    if usuario.rol == "SuperAdmin" and not activo:
        return jsonify({
            "ok": False,
            "mensaje": "El SuperAdmin no se puede desactivar"
        }), 409

    anterior = {
        "nombre": usuario.nombre,
        "usuario": usuario.usuario,
        "rol": usuario.rol,
        "activo": usuario.activo,
        "archivado": usuario.archivado
    }
    usuario.activo = activo
    rotar_version_sesion(usuario.id)
    try:
        registrar_auditoria(
            "usuario",
            usuario.id,
            "activar" if activo else "desactivar",
            anteriores=anterior,
            nuevos={
                "nombre": usuario.nombre,
                "usuario": usuario.usuario,
                "rol": usuario.rol,
                "activo": usuario.activo,
                "archivado": usuario.archivado
            }
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo cambiar el estado del usuario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo cambiar el estado del usuario"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": (
            "Usuario activado correctamente"
            if activo
            else "Usuario desactivado correctamente"
        )
    })


@app.route(
    "/api/usuarios/<int:usuario_id>",
    methods=["DELETE"]
)
@app.route(
    "/api/superadmin/usuarios/<int:usuario_id>",
    methods=["DELETE"]
)
@roles_required("SuperAdmin")
def eliminar_usuario(usuario_id):

    usuario = db.session.get(
        Usuario,
        usuario_id
    )

    if not usuario:

        return jsonify({
            "ok": False,
            "mensaje": "Usuario no encontrado"
        }), 404

    if not puede_administrar_usuario(usuario):
        return jsonify({
            "ok": False,
            "mensaje": (
                "Los administradores solo pueden eliminar cajeros, "
                "usuarios de consulta y su propia cuenta"
            )
        }), 403

    referencias = [
        ("ventas", Venta),
        ("gastos", Gasto),
        ("cajas", Caja),
        ("compras", Compra),
        ("ajustes de inventario", AjusteInventario),
        ("cuentas", Cuenta),
        ("movimientos de fondo", MovimientoFondo),
        ("entradas de fondo", EntradaFondo),
        ("transferencias de fondo", TransferenciaFondo),
        ("conciliaciones de fondo", ConciliacionFondo)
    ]

    referencias_existentes = [
        nombre
        for nombre, modelo in referencias
        if modelo.query.filter_by(
            usuario_id=usuario.id
        ).first()
    ]

    if TransferenciaCuenta.query.filter(
        or_(
            TransferenciaCuenta.remitente_id == usuario.id,
            TransferenciaCuenta.destinatario_id == usuario.id
        )
    ).first():
        referencias_existentes.append("transferencias de cuentas")

    if referencias_existentes:

        return jsonify({
            "ok": False,
            "mensaje": (
                "No se puede eliminar este usuario porque tiene registros "
                "asociados (" + ", ".join(referencias_existentes) + "). "
                "Puedes desactivarlo para impedir su acceso."
            )
        }), 409

    if usuario.id == session.get("usuario_id"):
        return jsonify({
            "ok": False,
            "mensaje": "No puedes eliminar tu propia cuenta mientras estás conectado"
        }), 409

    if usuario.rol == "SuperAdmin":
        return jsonify({
            "ok": False,
            "mensaje": "El SuperAdmin no se puede eliminar"
        }), 409

    if usuario_tiene_historial(usuario):
        return jsonify({
            "ok": False,
            "mensaje": (
                "El usuario tiene movimientos o auditorías asociados. "
                "Archívalo para conservar el historial."
            )
        }), 409

    version = db.session.get(VersionSesionUsuario, usuario.id)
    try:
        db.session.add(Auditoria(
            usuario_id=session["usuario_id"],
            entidad="usuario",
            entidad_id=str(usuario.id),
            accion="eliminar",
            valores_anteriores={
                "nombre": usuario.nombre,
                "usuario": usuario.usuario,
                "rol": usuario.rol,
                "activo": usuario.activo,
                "archivado": usuario.archivado
            }
        ))
        if version:
            db.session.delete(version)
        db.session.delete(usuario)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo eliminar el usuario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo eliminar el usuario"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Usuario eliminado correctamente"
    })


@app.route(
    "/api/superadmin/usuarios/<int:usuario_id>",
    methods=["PATCH"]
)
@roles_required("SuperAdmin")
def editar_usuario_superadmin(usuario_id):

    usuario = db.session.get(Usuario, usuario_id)
    if not usuario:
        return jsonify({
            "ok": False,
            "mensaje": "Usuario no encontrado"
        }), 404

    data = obtener_json_dict()
    campos_permitidos = {
        "nombre",
        "usuario",
        "rol",
        "activo",
        "archivado",
        "password"
    }
    if (
        not isinstance(data, dict)
        or not data
        or set(data) - campos_permitidos
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Los datos del usuario no son válidos"
        }), 400

    anterior = {
        "nombre": usuario.nombre,
        "usuario": usuario.usuario,
        "rol": usuario.rol,
        "activo": usuario.activo,
        "archivado": usuario.archivado
    }
    if "nombre" in data:
        nombre = data["nombre"]
        if (
            not isinstance(nombre, str)
            or not nombre.strip()
            or len(nombre.strip()) > 100
        ):
            return jsonify({
                "ok": False,
                "mensaje": "El nombre es obligatorio y no puede superar 100 caracteres"
            }), 400
        usuario.nombre = nombre.strip()

    if "usuario" in data:
        username = data["usuario"]
        if (
            not isinstance(username, str)
            or not username.strip()
            or len(username.strip()) > 100
        ):
            return jsonify({
                "ok": False,
                "mensaje": "El usuario es obligatorio y no puede superar 100 caracteres"
            }), 400
        username = username.strip()
        duplicado = Usuario.query.filter(
            func.lower(Usuario.usuario) == username.lower(),
            Usuario.id != usuario.id
        ).first()
        if duplicado:
            return jsonify({
                "ok": False,
                "mensaje": "Ya existe ese nombre de usuario"
            }), 409
        usuario.usuario = username

    if "rol" in data:
        rol = data["rol"]
        if rol not in ("SuperAdmin", "Administrador", "Cajero", "Consulta"):
            return jsonify({
                "ok": False,
                "mensaje": "Selecciona un rol válido"
            }), 400
        if rol == "SuperAdmin" and usuario.rol != "SuperAdmin":
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": MENSAJE_UNICO_SUPERADMIN
            }), 409
        usuario.rol = rol

    if "activo" in data:
        if not isinstance(data["activo"], bool):
            return jsonify({
                "ok": False,
                "mensaje": "El estado del usuario no es válido"
            }), 400
        usuario.activo = data["activo"]

    if "archivado" in data:
        if not isinstance(data["archivado"], bool):
            return jsonify({
                "ok": False,
                "mensaje": "El estado de archivo no es válido"
            }), 400
        usuario.archivado = data["archivado"]
        if usuario.archivado:
            usuario.activo = False

    cambio_seguridad = (
        usuario.rol != anterior["rol"]
        or usuario.activo != anterior["activo"]
        or "password" in data
    )
    if (
        anterior["rol"] == "SuperAdmin"
        and (
            usuario.rol != "SuperAdmin"
            or not usuario.activo
            or usuario.archivado
        )
    ):
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": "El SuperAdmin no se puede desactivar, archivar ni cambiar de rol"
        }), 409

    password = data.get("password")
    if "password" in data:
        if not isinstance(password, str) or len(password) < 6:
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": "La contraseña debe tener al menos 6 caracteres"
            }), 400
        usuario.password_hash = generate_password_hash(password)

    nuevos = {
        "nombre": usuario.nombre,
        "usuario": usuario.usuario,
        "rol": usuario.rol,
        "activo": usuario.activo,
        "archivado": usuario.archivado
    }
    if anterior == nuevos and "password" not in data:
        return jsonify({
            "ok": False,
            "mensaje": "No hay cambios para guardar"
        }), 400

    try:
        if cambio_seguridad:
            rotar_version_sesion(usuario.id)
        registrar_auditoria(
            "usuario",
            usuario.id,
            "restablecer_password" if "password" in data else "editar",
            anteriores={
                **anterior,
                **(
                    {"password": "[redactada]"}
                    if "password" in data
                    else {}
                )
            },
            nuevos={
                **nuevos,
                **(
                    {"password": "[redactada]"}
                    if "password" in data
                    else {}
                )
            }
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo actualizar el usuario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo actualizar el usuario"
        }), 500

    sesion_cerrada = (
        cambio_seguridad
        and usuario.id == session.get("usuario_id")
    )
    if usuario.id == session.get("usuario_id"):
        if cambio_seguridad:
            session.clear()
        else:
            session["nombre"] = usuario.nombre
            session["usuario"] = usuario.usuario

    return jsonify({
        "ok": True,
        "mensaje": "Usuario actualizado",
        "usuario": {
            "id": usuario.id,
            **nuevos
        },
        "sesion_cerrada": sesion_cerrada
    })


@app.route("/superadmin/auditoria")
def pantalla_auditoria_superadmin():

    if "usuario_id" not in session:
        return redirect("/login")
    if session.get("rol") != "SuperAdmin":
        return "No autorizado", 403
    return render_template("auditoria.html")


@app.route("/api/superadmin/auditoria")
@roles_required("SuperAdmin")
def listar_auditoria_superadmin():

    pagina = request.args.get("pagina", default=1, type=int)
    if pagina < 1:
        return jsonify({
            "ok": False,
            "mensaje": "La página solicitada no es válida"
        }), 400

    administrador_parametro = request.args.get(
        "administrador_id",
        default="all",
        type=str
    ).strip()
    administradores = Usuario.query.filter_by(
        rol="Administrador"
    ).order_by(
        Usuario.nombre,
        Usuario.usuario
    ).all()

    por_pagina = 50
    consulta = Auditoria.query
    if administrador_parametro == "todos":
        ids_administradores = [usuario.id for usuario in administradores]
        consulta = consulta.filter(
            Auditoria.usuario_id.in_(ids_administradores)
        )
    elif administrador_parametro != "all":
        if not administrador_parametro.isdigit():
            return jsonify({
                "ok": False,
                "mensaje": "El filtro de administrador no es válido"
            }), 400
        administrador = Usuario.query.filter_by(
            id=int(administrador_parametro),
            rol="Administrador"
        ).first()
        if not administrador:
            return jsonify({
                "ok": False,
                "mensaje": "Administrador no encontrado"
            }), 404
        consulta = consulta.filter(
            Auditoria.usuario_id == administrador.id
        )

    total = consulta.count()
    paginas = max(1, (total + por_pagina - 1) // por_pagina)
    pagina = min(pagina, paginas)
    registros = consulta.order_by(
        Auditoria.fecha.desc(),
        Auditoria.id.desc()
    ).offset(
        (pagina - 1) * por_pagina
    ).limit(por_pagina).all()

    usuario_ids = {
        registro.usuario_id
        for registro in registros
    }
    usuarios = {
        usuario.id: usuario.usuario
        for usuario in Usuario.query.filter(
            Usuario.id.in_(usuario_ids)
        ).all()
    } if usuario_ids else {}

    return jsonify({
        "ok": True,
        "administradores": [
            {
                "id": usuario.id,
                "nombre": usuario.nombre or usuario.usuario,
                "usuario": usuario.usuario,
                "activo": usuario.activo
            }
            for usuario in administradores
        ],
        "registros": [
            {
                "id": registro.id,
                "usuario": usuarios.get(
                    registro.usuario_id,
                    f"Usuario #{registro.usuario_id}"
                ),
                "fecha": registro.fecha.isoformat(),
                "entidad": registro.entidad,
                "entidad_id": registro.entidad_id,
                "accion": registro.accion,
                "anteriores": registro.valores_anteriores,
                "nuevos": registro.valores_nuevos,
                "motivo": registro.motivo
            }
            for registro in registros
        ],
        "paginacion": {
            "pagina_actual": pagina,
            "total_registros": total,
            "total_paginas": paginas
        }
    })


@app.route("/supervision-cajas")
def supervision_cajas():

    if "usuario_id" not in session:

        return redirect(
            "/login"
        )

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return redirect(
            "/dashboard"
        )

    return render_template(
        "supervision_cajas.html"
    )

@app.route("/api/supervision/cajas")
def api_supervision_cajas():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    usuario_id = request.args.get(
        "usuario_id",
        type=int
    )

    pagina = request.args.get(
        "pagina",
        default=1,
        type=int
    )

    por_pagina = 10

    if pagina < 1:

        pagina = 1

    consulta = Caja.query

    if usuario_id:

        consulta = consulta.filter_by(
            usuario_id=usuario_id
        )

    total_registros = consulta.count()

    total_paginas = max(
        1,
        (
            total_registros +
            por_pagina -
            1
        ) // por_pagina
    )

    if pagina > total_paginas:

        pagina = total_paginas

    # Importes de toda la página en una sola consulta: cada caja se une a
    # sus totales ya agregados (ventas directas por método, pagos de cuentas
    # confirmadas -las anuladas no cuentan- y gastos). Mismo cálculo que
    # resumen_ventas_caja y el cierre, sin una consulta por caja.
    metodos_venta = ("Efectivo", "Transferencia", "Tarjeta")

    def suma_venta(metodo):
        return func.sum(
            case(
                (Venta.metodo_pago == metodo, Venta.precio),
                else_=0
            )
        ).label(metodo.lower())

    ventas_directas = db.session.query(
        Venta.caja_id.label("caja_id"),
        *(suma_venta(metodo) for metodo in metodos_venta)
    ).filter(
        Venta.metodo_pago.in_(metodos_venta)
    ).group_by(
        Venta.caja_id
    ).subquery()

    pagos_cuentas = db.session.query(
        Cuenta.caja_id.label("caja_id"),
        func.sum(Cuenta.pago_efectivo).label("efectivo"),
        func.sum(Cuenta.pago_transferencia).label("transferencia"),
        func.sum(Cuenta.pago_tarjeta).label("tarjeta")
    ).filter(
        Cuenta.estado == "confirmada"
    ).group_by(
        Cuenta.caja_id
    ).subquery()

    gastos_por_caja = db.session.query(
        Gasto.caja_id.label("caja_id"),
        func.sum(Gasto.valor).label("total")
    ).group_by(
        Gasto.caja_id
    ).subquery()

    def total_metodo(metodo):
        clave = metodo.lower()
        return (
            func.coalesce(ventas_directas.c[clave], 0) +
            func.coalesce(pagos_cuentas.c[clave], 0)
        )

    filas = db.session.query(
        Caja,
        Usuario.usuario,
        total_metodo("Efectivo"),
        total_metodo("Transferencia"),
        total_metodo("Tarjeta"),
        func.coalesce(gastos_por_caja.c.total, 0)
    ).outerjoin(
        Usuario,
        Usuario.id == Caja.usuario_id
    ).outerjoin(
        ventas_directas,
        ventas_directas.c.caja_id == Caja.id
    ).outerjoin(
        pagos_cuentas,
        pagos_cuentas.c.caja_id == Caja.id
    ).outerjoin(
        gastos_por_caja,
        gastos_por_caja.c.caja_id == Caja.id
    )

    if usuario_id:

        filas = filas.filter(
            Caja.usuario_id == usuario_id
        )

    filas = filas.order_by(
        Caja.fecha.desc()
    ).offset(
        (pagina - 1) * por_pagina
    ).limit(
        por_pagina
    ).all()

    resultado = []

    for (
        caja,
        nombre_usuario_caja,
        ventas_efectivo,
        ventas_transferencia,
        ventas_tarjeta,
        total_gastos
    ) in filas:

        ventas_efectivo = float(ventas_efectivo or 0)
        ventas_transferencia = float(ventas_transferencia or 0)
        ventas_tarjeta = float(ventas_tarjeta or 0)
        total_gastos = float(total_gastos or 0)
        total_ventas = round(
            ventas_efectivo +
            ventas_transferencia +
            ventas_tarjeta,
            2
        )

        esperada = (
            caja.apertura +
            ventas_efectivo -
            total_gastos
        )

        resultado.append({
            "id": caja.id,

            "usuario_id": caja.usuario_id,

            "usuario": (
                nombre_usuario_caja
                if nombre_usuario_caja
                else "Usuario eliminado"
            ),

            "fecha_apertura":
                caja.fecha.strftime(
                    "%d/%m/%Y %H:%M"
                ),

            "fecha_cierre": (
                caja.fecha_cierre.strftime(
                    "%d/%m/%Y %H:%M"
                )
                if caja.fecha_cierre
                else "-"
            ),

            "apertura": caja.apertura,

            "ventas": total_ventas,

            # Total vendido (efectivo + transferencia + tarjeta, sin
            # cuentas anuladas) para la línea de la caja en la lista.
            "total_ventas": total_ventas,

            "ventas_efectivo": ventas_efectivo,

            "ventas_transferencia": ventas_transferencia,

            "ventas_tarjeta": ventas_tarjeta,

            "gastos": total_gastos,

            "esperada": esperada,

            "cierre_real": caja.cierre_real,

            "cierre_efectivo": (
                caja.cierre_efectivo
                if caja.cierre_efectivo is not None
                else caja.cierre_real
            ),

            "cierre_transferencia": (
                caja.cierre_transferencia
                if caja.cierre_transferencia is not None
                else 0
            ),

            "cierre_tarjeta": (
                caja.cierre_tarjeta
                if caja.cierre_tarjeta is not None
                else 0
            ),

            # Solo existe en cajas cerradas (None si sigue abierta).
            "diferencia": (
                None
                if caja.abierta
                else caja.diferencia
            ),

            "abierta": caja.abierta
        })

    return jsonify({
        "ok": True,

        "cajas": resultado,

        "paginacion": {
            "pagina_actual": pagina,
            "por_pagina": por_pagina,
            "total_registros": total_registros,
            "total_paginas": total_paginas,
            "tiene_anterior": pagina > 1,
            "tiene_siguiente":
                pagina < total_paginas
        }
    })

@app.route(
    "/api/supervision/cajas/<int:caja_id>/detalle"
)
def api_detalle_caja_supervision(
    caja_id
):

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    caja = db.session.get(
        Caja,
        caja_id
    )

    if not caja:

        return jsonify({
            "ok": False,
            "mensaje": "Caja no encontrada"
        }), 404

    propietario = db.session.get(
        Usuario,
        caja.usuario_id
    )

    pagina_cuentas = request.args.get(
        "pagina_cuentas",
        default=1,
        type=int
    )

    por_pagina = 10

    if pagina_cuentas < 1:

        pagina_cuentas = 1

    # Se listan también los cobros anulados (marcados en la interfaz);
    # el número de cuentas y los totales solo incluyen los confirmados.
    consulta_cuentas = Cuenta.query.filter(
        Cuenta.caja_id == caja.id,
        Cuenta.estado.in_(("confirmada", "anulada"))
    )

    total_cuentas = consulta_cuentas.count()

    numero_cuentas_confirmadas = Cuenta.query.filter_by(
        caja_id=caja.id,
        estado="confirmada"
    ).count()

    total_paginas = max(
        1,
        (
            total_cuentas +
            por_pagina -
            1
        ) // por_pagina
    )

    if pagina_cuentas > total_paginas:

        pagina_cuentas = total_paginas

    cuentas = consulta_cuentas.order_by(
        Cuenta.fecha_cierre.desc()
    ).offset(
        (
            pagina_cuentas - 1
        ) * por_pagina
    ).limit(
        por_pagina
    ).all()

    correcciones_pago = ultimas_correcciones_pago(
        [cuenta.id for cuenta in cuentas]
    )

    cuentas_resultado = []

    for cuenta in cuentas:

        detalles = DetalleCuenta.query.filter_by(
            cuenta_id=cuenta.id
        ).order_by(
            DetalleCuenta.id
        ).all()

        productos = []

        total_cuenta = 0

        for detalle in detalles:

            subtotal = (
                detalle.precio_unitario *
                detalle.cantidad
            )

            total_cuenta += subtotal

            productos.append({
                "nombre":
                    detalle.producto_nombre,

                "cantidad":
                    detalle.cantidad,

                "precio_unitario":
                    detalle.precio_unitario,

                "subtotal":
                    subtotal
            })

        cuentas_resultado.append({
            "id": cuenta.id,

            "nombre": cuenta.nombre,

            "fecha_cierre": (
                cuenta.fecha_cierre.strftime(
                    "%d/%m/%Y %H:%M"
                )
                if cuenta.fecha_cierre
                else "-"
            ),

            "metodo_pago": cuenta.metodo_pago or "No registrado",

            "pagos": {
                "Efectivo": cuenta.pago_efectivo or 0,
                "Transferencia": cuenta.pago_transferencia or 0,
                "Tarjeta": cuenta.pago_tarjeta or 0
            },

            "efectivo_recibido": cuenta.efectivo_recibido or 0,
            "cambio_devuelto": cuenta.cambio_devuelto or 0,

            "total": total_cuenta,

            "productos": productos,

            "cajero": nombre_usuario(cuenta.usuario_id),

            "estado": cuenta.estado,

            "anulacion": (
                {
                    "fecha": (
                        cuenta.fecha_anulacion.strftime("%d/%m/%Y %H:%M")
                        if cuenta.fecha_anulacion
                        else "-"
                    ),
                    "usuario": nombre_usuario(cuenta.anulada_por_id),
                    "motivo": cuenta.motivo_anulacion or ""
                }
                if cuenta.estado == "anulada"
                else None
            ),

            "correccion_pago": correcciones_pago.get(cuenta.id)
        })

    ventas_por_metodo = resumen_ventas_caja(caja.id)

    gastos = Gasto.query.filter_by(
        caja_id=caja.id
    ).all()

    total_gastos = sum(
        gasto.valor
        for gasto in gastos
    )

    caja_esperada = (
        caja.apertura +
        ventas_por_metodo["Efectivo"] -
        total_gastos
    )

    return jsonify({
        "ok": True,

        "caja": {
            "id": caja.id,

            "usuario": (
                propietario.usuario
                if propietario
                else "Usuario no disponible"
            ),

            "fecha_apertura":
                caja.fecha.strftime(
                    "%d/%m/%Y %H:%M"
                ),

            "fecha_cierre": (
                caja.fecha_cierre.strftime(
                    "%d/%m/%Y %H:%M"
                )
                if caja.fecha_cierre
                else "-"
            ),

            "apertura":
                caja.apertura,

            "ventas":
                ventas_por_metodo["total"],

            "ventas_efectivo":
                ventas_por_metodo["Efectivo"],

            "ventas_transferencia":
                ventas_por_metodo["Transferencia"],

            "ventas_tarjeta":
                ventas_por_metodo["Tarjeta"],

            "gastos":
                total_gastos,

            "esperada":
                caja_esperada,

            "cierre_real":
                caja.cierre_real,

            "cierre_efectivo": (
                caja.cierre_efectivo
                if caja.cierre_efectivo is not None
                else caja.cierre_real
            ),

            "cierre_transferencia": (
                caja.cierre_transferencia
                if caja.cierre_transferencia is not None
                else 0
            ),

            "cierre_tarjeta": (
                caja.cierre_tarjeta
                if caja.cierre_tarjeta is not None
                else 0
            ),

            "diferencia":
                caja.diferencia,

            "abierta":
                caja.abierta,

            "apertura_desglose_efectivo":
                caja.apertura_desglose_efectivo,

            "cierre_desglose_efectivo":
                caja.cierre_desglose_efectivo,

            "numero_cuentas":
                numero_cuentas_confirmadas,

            "total_cuentas":
                ventas_por_metodo["total"]
        },

        "cuentas":
            cuentas_resultado,

        "paginacion_cuentas": {
            "pagina_actual":
                pagina_cuentas,

            "por_pagina":
                por_pagina,

            "total_registros":
                total_cuentas,

            "total_paginas":
                total_paginas,

            "tiene_anterior":
                pagina_cuentas > 1,

            "tiene_siguiente":
                pagina_cuentas <
                total_paginas
        }
    })

MOTIVO_ANULACION_MINIMO = 10
MOTIVO_ANULACION_MAXIMO = 250
ACCION_CORREGIR_MEDIOS_PAGO = "corregir_medios_pago"


def efectivo_esperado_caja(caja):
    """Mismo cálculo que el cierre: apertura + ventas en efectivo - gastos."""

    ventas_por_metodo = resumen_ventas_caja(caja.id)
    total_gastos = db.session.query(
        func.coalesce(func.sum(Gasto.valor), 0)
    ).filter_by(
        caja_id=caja.id
    ).scalar()
    return (
        caja.apertura +
        ventas_por_metodo["Efectivo"] -
        float(total_gastos or 0)
    )


def normalizar_motivo_supervision(data):
    """Motivo sin espacios repetidos; "" si no es texto."""

    motivo = data.get("motivo")
    return " ".join(motivo.split()) if isinstance(motivo, str) else ""


def error_motivo_supervision(motivo, accion):
    """Mensaje de error si el motivo no cumple 10-250 caracteres."""

    if len(motivo) < MOTIVO_ANULACION_MINIMO:
        return (
            f"Indica el motivo de la {accion} "
            f"(mínimo {MOTIVO_ANULACION_MINIMO} caracteres)"
        )
    if len(motivo) > MOTIVO_ANULACION_MAXIMO:
        return (
            "El motivo no puede superar los "
            f"{MOTIVO_ANULACION_MAXIMO} caracteres"
        )
    return None


def conciliacion_posterior_a_cuenta(cuenta):
    """Conciliación del Fondo registrada en o después del cobro.

    Una conciliación fija los saldos reales del Fondo en ese momento, así
    que cualquier cobro anterior ya forma parte de un periodo conciliado.
    """

    if cuenta.fecha_cierre is None:
        return None
    return ConciliacionFondo.query.filter(
        ConciliacionFondo.fecha >= cuenta.fecha_cierre
    ).order_by(
        ConciliacionFondo.fecha.desc(),
        ConciliacionFondo.id.desc()
    ).first()


def mensaje_periodo_conciliado(conciliacion, accion):

    return (
        f"No se puede {accion} este cobro: el Fondo ya se concilió el "
        f"{conciliacion.fecha.strftime('%d/%m/%Y %H:%M')}, después de "
        "la fecha del cobro. Cambiarlo descuadraría esa conciliación."
    )


def recalcular_diferencia_caja_cerrada(caja_id, anteriores, nuevos):
    """Si la caja ya cerró, recalcula su diferencia como en el cierre.

    Guarda el valor anterior y el nuevo en los diccionarios de auditoría.
    """

    caja = db.session.get(Caja, caja_id) if caja_id else None
    if not caja or caja.abierta:
        return
    efectivo_contado = (
        caja.cierre_efectivo
        if caja.cierre_efectivo is not None
        else caja.cierre_real
    )
    if efectivo_contado is None:
        return
    anteriores["caja_diferencia"] = caja.diferencia
    caja.diferencia = round(
        efectivo_contado - efectivo_esperado_caja(caja),
        2
    )
    nuevos["caja_diferencia"] = caja.diferencia


def total_detalles_cuenta(cuenta_id):

    total = db.session.query(
        func.coalesce(
            func.sum(
                DetalleCuenta.precio_unitario *
                DetalleCuenta.cantidad
            ),
            0
        )
    ).filter_by(
        cuenta_id=cuenta_id
    ).scalar()
    return float(total or 0)


@app.route(
    "/api/supervision/cuentas/<int:cuenta_id>/anular",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def anular_cobro_cuenta(cuenta_id):

    data = obtener_json_dict()
    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de la anulación no son válidos"
        }), 400

    motivo = normalizar_motivo_supervision(data)
    error_motivo = error_motivo_supervision(motivo, "anulación")
    if error_motivo:
        return jsonify({
            "ok": False,
            "mensaje": error_motivo
        }), 400

    try:
        # Serializa con el resto de operaciones que mueven dinero (Fondo,
        # cierres) y evita dos anulaciones simultáneas de la misma cuenta.
        bloquear_operacion_fondo()

        cuenta = db.session.get(Cuenta, cuenta_id, populate_existing=True)
        if not cuenta:
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": "Cuenta no encontrada"
            }), 404

        if cuenta.estado == "anulada":
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": "Este cobro ya fue anulado"
            }), 409

        if cuenta.estado != "confirmada":
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": (
                    "Solo se pueden anular cuentas cobradas. "
                    f"Esta cuenta está {cuenta.estado}."
                )
            }), 409

        conciliacion = conciliacion_posterior_a_cuenta(cuenta)
        if conciliacion:
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": mensaje_periodo_conciliado(conciliacion, "anular")
            }), 409

        anteriores = {
            "estado": cuenta.estado,
            "nombre": cuenta.nombre,
            "caja_id": cuenta.caja_id,
            "total": total_detalles_cuenta(cuenta.id),
            "pago_efectivo": cuenta.pago_efectivo,
            "pago_transferencia": cuenta.pago_transferencia,
            "pago_tarjeta": cuenta.pago_tarjeta
        }

        ahora = ahora_negocio()
        cuenta.estado = "anulada"
        cuenta.fecha_anulacion = ahora
        cuenta.anulada_por_id = session["usuario_id"]
        cuenta.motivo_anulacion = motivo
        db.session.flush()

        nuevos = {
            "estado": cuenta.estado,
            "fecha_anulacion": ahora.isoformat(timespec="seconds"),
            "anulada_por_id": cuenta.anulada_por_id
        }

        # Caja ya cerrada: el efectivo esperado baja, así que se recalcula
        # la diferencia con el mismo cálculo del cierre.
        recalcular_diferencia_caja_cerrada(cuenta.caja_id, anteriores, nuevos)

        registrar_auditoria(
            "cuenta",
            cuenta.id,
            "anular_cobro",
            anteriores=anteriores,
            nuevos=nuevos,
            motivo=motivo
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo anular el cobro de la cuenta")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo anular el cobro. Inténtalo nuevamente."
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Cobro anulado correctamente",
        "cuenta_id": cuenta.id,
        "estado": cuenta.estado,
        "caja_diferencia": nuevos.get("caja_diferencia")
    })


@app.route(
    "/api/supervision/cuentas/<int:cuenta_id>/medios-pago",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def corregir_medios_pago_cuenta(cuenta_id):

    data = obtener_json_dict()
    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de la corrección no son válidos"
        }), 400

    try:
        importes_pago = parsear_importes_pago({
            "Efectivo": data.get("pago_efectivo", 0),
            "Transferencia": data.get("pago_transferencia", 0),
            "Tarjeta": data.get("pago_tarjeta", 0)
        })
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    motivo = normalizar_motivo_supervision(data)
    error_motivo = error_motivo_supervision(motivo, "corrección")
    if error_motivo:
        return jsonify({
            "ok": False,
            "mensaje": error_motivo
        }), 400

    try:
        # Mismo bloqueo que la anulación y el Fondo: evita correcciones
        # simultáneas y saldos calculados a medias.
        bloquear_operacion_fondo()

        cuenta = db.session.get(Cuenta, cuenta_id, populate_existing=True)
        if not cuenta:
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": "Cuenta no encontrada"
            }), 404

        if cuenta.estado != "confirmada":
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": (
                    "Solo se pueden corregir cuentas cobradas. "
                    f"Esta cuenta está {cuenta.estado}."
                )
            }), 409

        conciliacion = conciliacion_posterior_a_cuenta(cuenta)
        if conciliacion:
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": mensaje_periodo_conciliado(conciliacion, "corregir")
            }), 409

        total_cuenta = round(total_detalles_cuenta(cuenta.id), 2)
        total_pago = round(sum(importes_pago.values()), 2)
        if total_pago != total_cuenta:
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": (
                    "La suma de los pagos debe coincidir con el total "
                    f"de la cuenta ({formato_dinero(total_cuenta)})"
                )
            }), 400

        importes_actuales = {
            campo: round(getattr(cuenta, campo) or 0, 2)
            for campo in CAMPOS_PAGO_CUENTA.values()
        }
        if importes_actuales == importes_pago:
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": (
                    "El nuevo reparto es igual al actual; "
                    "no hay nada que corregir"
                )
            }), 400

        anteriores = {
            **importes_actuales,
            "metodo_pago": cuenta.metodo_pago,
            "efectivo_recibido": cuenta.efectivo_recibido,
            "cambio_devuelto": cuenta.cambio_devuelto
        }

        efectivo = importes_pago["pago_efectivo"]
        cuenta.pago_efectivo = efectivo
        cuenta.pago_transferencia = importes_pago["pago_transferencia"]
        cuenta.pago_tarjeta = importes_pago["pago_tarjeta"]
        cuenta.metodo_pago = metodo_pago_desde_importes(importes_pago)
        # Sin efectivo queda igual que en confirmar_cuenta (0 y 0). Con
        # efectivo, el cambio real no se puede reconstruir: se registra
        # como recibido el importe exacto y cambio 0.
        cuenta.efectivo_recibido = efectivo
        cuenta.cambio_devuelto = 0
        db.session.flush()

        nuevos = {
            **importes_pago,
            "metodo_pago": cuenta.metodo_pago,
            "efectivo_recibido": cuenta.efectivo_recibido,
            "cambio_devuelto": cuenta.cambio_devuelto
        }

        recalcular_diferencia_caja_cerrada(cuenta.caja_id, anteriores, nuevos)

        registrar_auditoria(
            "cuenta",
            cuenta.id,
            ACCION_CORREGIR_MEDIOS_PAGO,
            anteriores=anteriores,
            nuevos=nuevos,
            motivo=motivo
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudieron corregir los medios de pago")
        return jsonify({
            "ok": False,
            "mensaje": (
                "No se pudieron corregir los medios de pago. "
                "Inténtalo nuevamente."
            )
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Medios de pago corregidos correctamente",
        "cuenta_id": cuenta.id,
        "metodo_pago": cuenta.metodo_pago,
        "pagos": importes_pago,
        "caja_diferencia": nuevos.get("caja_diferencia")
    })

@app.route("/api/supervision/usuarios")
def api_usuarios_supervision():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return jsonify({
            "ok": False
        }), 403

    usuarios = Usuario.query.filter(
        Usuario.rol.in_([
            "SuperAdmin",
            "Administrador",
            "Cajero"
        ])
    ).order_by(
        Usuario.usuario
    ).all()

    return jsonify({
        "ok": True,

        "usuarios": [
            {
                "id": usuario.id,
                "usuario": usuario.usuario,
                "rol": usuario.rol
            }

            for usuario in usuarios
        ]
    })

@app.route("/api/supervision/transferencias-cuentas")
@roles_required("SuperAdmin", "Administrador")
def api_supervision_transferencias_cuentas():

    estado = request.args.get("estado", default="", type=str).strip()
    if estado and estado not in ("pendiente", "aceptada"):
        return jsonify({
            "ok": False,
            "mensaje": "El filtro de estado no es válido"
        }), 400

    pagina = max(1, request.args.get("pagina", default=1, type=int))
    por_pagina = 20

    pendientes = TransferenciaCuenta.query.filter_by(
        estado="pendiente"
    ).count()

    consulta = TransferenciaCuenta.query
    if estado:
        consulta = consulta.filter_by(estado=estado)

    total_registros = consulta.count()
    total_paginas = max(
        1,
        (total_registros + por_pagina - 1) // por_pagina
    )
    pagina = min(pagina, total_paginas)

    transferencias = consulta.order_by(
        # Las pendientes primero, luego las más recientes.
        case((TransferenciaCuenta.estado == "pendiente", 0), else_=1),
        TransferenciaCuenta.fecha_solicitud.desc(),
        TransferenciaCuenta.id.desc()
    ).offset(
        (pagina - 1) * por_pagina
    ).limit(por_pagina).all()

    cuenta_ids = {t.cuenta_id for t in transferencias}
    usuario_ids = {
        usuario_id
        for t in transferencias
        for usuario_id in (t.remitente_id, t.destinatario_id)
    }
    cuentas = {
        cuenta.id: cuenta
        for cuenta in Cuenta.query.filter(Cuenta.id.in_(cuenta_ids)).all()
    } if cuenta_ids else {}
    usuarios = {
        usuario.id: usuario.nombre or usuario.usuario
        for usuario in Usuario.query.filter(
            Usuario.id.in_(usuario_ids)
        ).all()
    } if usuario_ids else {}
    totales = dict(
        db.session.query(
            DetalleCuenta.cuenta_id,
            func.coalesce(
                func.sum(DetalleCuenta.precio_unitario * DetalleCuenta.cantidad),
                0
            )
        ).filter(
            DetalleCuenta.cuenta_id.in_(cuenta_ids)
        ).group_by(DetalleCuenta.cuenta_id).all()
    ) if cuenta_ids else {}

    formato_fecha = "%d/%m/%Y %H:%M"
    resultado = []
    for transferencia in transferencias:
        cuenta = cuentas.get(transferencia.cuenta_id)
        resultado.append({
            "id": transferencia.id,
            "cuenta_id": transferencia.cuenta_id,
            "cuenta": cuenta.nombre if cuenta else "Cuenta no disponible",
            "estado_cuenta": cuenta.estado if cuenta else None,
            "total": float(totales.get(transferencia.cuenta_id, 0) or 0),
            "remitente": usuarios.get(
                transferencia.remitente_id,
                "Usuario no disponible"
            ),
            "destinatario": usuarios.get(
                transferencia.destinatario_id,
                "Usuario no disponible"
            ),
            "estado": transferencia.estado,
            "fecha_envio": transferencia.fecha_solicitud.strftime(formato_fecha),
            "fecha_recepcion": (
                transferencia.fecha_respuesta.strftime(formato_fecha)
                if transferencia.fecha_respuesta
                else None
            )
        })

    return jsonify({
        "ok": True,
        "pendientes": pendientes,
        "transferencias": resultado,
        "paginacion": {
            "pagina_actual": pagina,
            "total_registros": total_registros,
            "total_paginas": total_paginas,
            "tiene_anterior": pagina > 1,
            "tiene_siguiente": pagina < total_paginas
        }
    })

@app.route("/api/supervision/arqueo-diario")
def api_arqueo_diario():

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:
        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    tipo_periodo = request.args.get("tipo_periodo", "dia")
    try:
        if tipo_periodo == "dia":
            fecha = datetime.strptime(
                request.args.get("fecha", ""),
                "%Y-%m-%d"
            ).date()
            fecha_inicio = fecha
            fecha_fin = fecha
        elif tipo_periodo == "rango":
            fecha_inicio = datetime.strptime(
                request.args.get("desde", ""),
                "%Y-%m-%d"
            ).date()
            fecha_fin = datetime.strptime(
                request.args.get("hasta", ""),
                "%Y-%m-%d"
            ).date()
        else:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona un día o un rango de fechas válido"
        }), 400

    if fecha_inicio > fecha_fin:
        return jsonify({
            "ok": False,
            "mensaje": "La fecha inicial no puede ser posterior a la fecha final"
        }), 400

    hoy = hoy_negocio()
    if fecha_fin > hoy:
        return jsonify({
            "ok": False,
            "mensaje": "No se puede consultar una fecha futura"
        }), 400

    desde = datetime.combine(fecha_inicio, datetime.min.time())
    hasta_exclusivo = datetime.combine(
        fecha_fin + timedelta(days=1),
        datetime.min.time()
    )

    usuario_id = None
    usuario_parametro = request.args.get("usuario_id", "").strip()
    if usuario_parametro:
        try:
            usuario_id = int(usuario_parametro)
        except ValueError:
            return jsonify({
                "ok": False,
                "mensaje": "El usuario seleccionado no es válido"
            }), 400

        if not db.session.get(Usuario, usuario_id):
            return jsonify({
                "ok": False,
                "mensaje": "El usuario seleccionado no existe"
            }), 404

    consulta_cajas = Caja.query.filter(
        Caja.fecha < hasta_exclusivo,
        or_(
            Caja.fecha_cierre.is_(None),
            Caja.fecha_cierre > desde
        )
    )
    if usuario_id is not None:
        consulta_cajas = consulta_cajas.filter_by(
            usuario_id=usuario_id
        )

    cajas = consulta_cajas.order_by(
        Caja.fecha,
        Caja.id
    ).all()
    usuario_ids = {
        caja.usuario_id
        for caja in cajas
    }
    usuarios = {
        usuario.id: usuario.usuario
        for usuario in Usuario.query.filter(
            Usuario.id.in_(usuario_ids)
        ).all()
    } if usuario_ids else {}
    cajas_por_id = {
        caja.id: {
            "id": caja.id,
            "usuario": usuarios.get(
                caja.usuario_id,
                "Usuario eliminado"
            ),
            "fecha_apertura": caja.fecha.strftime("%d/%m/%Y %H:%M"),
            "fecha_cierre": (
                caja.fecha_cierre.strftime("%d/%m/%Y %H:%M")
                if caja.fecha_cierre
                else None
            ),
            "abierta": caja.abierta,
            "ventas_efectivo": 0,
            "ventas_transferencia": 0,
            "ventas_tarjeta": 0,
            "ventas_total": 0,
            "gastos": 0
        }
        for caja in cajas
    }

    caja_ids = list(cajas_por_id)
    if caja_ids:
        ventas_directas = db.session.query(
            Venta.caja_id,
            Venta.metodo_pago,
            func.coalesce(func.sum(Venta.precio), 0)
        ).filter(
            Venta.caja_id.in_(caja_ids),
            Venta.fecha >= desde,
            Venta.fecha < hasta_exclusivo,
            Venta.metodo_pago.in_(("Efectivo", "Transferencia", "Tarjeta"))
        ).group_by(
            Venta.caja_id,
            Venta.metodo_pago
        ).all()

        for caja_id, metodo_pago, total in ventas_directas:
            campo = {
                "Efectivo": "ventas_efectivo",
                "Transferencia": "ventas_transferencia",
                "Tarjeta": "ventas_tarjeta"
            }[metodo_pago]
            cajas_por_id[caja_id][campo] += float(total or 0)

        pagos_cuentas = db.session.query(
            Cuenta.caja_id,
            func.coalesce(func.sum(Cuenta.pago_efectivo), 0),
            func.coalesce(func.sum(Cuenta.pago_transferencia), 0),
            func.coalesce(func.sum(Cuenta.pago_tarjeta), 0)
        ).filter(
            Cuenta.caja_id.in_(caja_ids),
            Cuenta.estado == "confirmada",
            Cuenta.fecha_cierre >= desde,
            Cuenta.fecha_cierre < hasta_exclusivo
        ).group_by(
            Cuenta.caja_id
        ).all()

        for caja_id, efectivo, transferencia, tarjeta in pagos_cuentas:
            resumen = cajas_por_id[caja_id]
            resumen["ventas_efectivo"] += float(efectivo or 0)
            resumen["ventas_transferencia"] += float(transferencia or 0)
            resumen["ventas_tarjeta"] += float(tarjeta or 0)

        gastos = Gasto.query.filter(
            Gasto.caja_id.in_(caja_ids),
            Gasto.fecha >= desde,
            Gasto.fecha < hasta_exclusivo
        ).order_by(
            Gasto.fecha,
            Gasto.id
        ).all()
    else:
        gastos = []

    resultado_gastos = []
    for gasto in gastos:
        caja_resumen = cajas_por_id[gasto.caja_id]
        caja_resumen["gastos"] += float(gasto.valor or 0)
        resultado_gastos.append({
            "fecha": gasto.fecha.strftime("%d/%m/%Y %H:%M"),
            "caja_id": gasto.caja_id,
            "usuario": caja_resumen["usuario"],
            "categoria": gasto.categoria or "Otros",
            "concepto": gasto.concepto,
            "valor": gasto.valor
        })

    resultado_cajas = []
    for caja in cajas:
        resumen = cajas_por_id[caja.id]
        resumen["ventas_total"] = sum((
            resumen["ventas_efectivo"],
            resumen["ventas_transferencia"],
            resumen["ventas_tarjeta"]
        ))
        resultado_cajas.append(resumen)

    totales = {
        "ventas_efectivo": sum(
            caja["ventas_efectivo"] for caja in resultado_cajas
        ),
        "ventas_transferencia": sum(
            caja["ventas_transferencia"] for caja in resultado_cajas
        ),
        "ventas_tarjeta": sum(
            caja["ventas_tarjeta"] for caja in resultado_cajas
        ),
        "ventas_total": sum(
            caja["ventas_total"] for caja in resultado_cajas
        ),
        "gastos": sum(
            caja["gastos"] for caja in resultado_cajas
        )
    }

    return jsonify({
        "ok": True,
        "tipo_periodo": tipo_periodo,
        "desde": fecha_inicio.isoformat(),
        "hasta": fecha_fin.isoformat(),
        "usuario": (
            db.session.get(Usuario, usuario_id).usuario
            if usuario_id is not None
            else "Todos los usuarios"
        ),
        "cajas": resultado_cajas,
        "totales": totales,
        "gastos": resultado_gastos
    })

@app.route("/api/cuentas")
def listar_cuentas():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    asegurar_disponibilidad_del_dia()
    db.session.commit()

    cuentas = Cuenta.query.filter_by(
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).order_by(
        Cuenta.fecha_creacion
    ).all()

    # Productos sin unidades (para desactivar el + de sus líneas).
    agotados = {
        fila[0]
        for fila in db.session.query(Producto.id).filter(
            condicion_agotado()
        )
    }

    resultado = []

    for cuenta in cuentas:

        detalles = DetalleCuenta.query.filter_by(
            cuenta_id=cuenta.id
        ).all()

        total = sum(
            detalle.precio_unitario *
            detalle.cantidad
            for detalle in detalles
        )

        unidades = sum(
            detalle.cantidad
            for detalle in detalles
        )

        items = [
            {
                "id": detalle.id,
                "nombre": detalle.producto_nombre,
                "precio_unitario":
                    detalle.precio_unitario,
                "cantidad": detalle.cantidad,
                "subtotal":
                    detalle.precio_unitario *
                    detalle.cantidad,
                "producto_id": detalle.producto_id,
                "sin_unidades": detalle.producto_id in agotados
            }
            for detalle in detalles
        ]

        resultado.append({
            "id": cuenta.id,
            "nombre": cuenta.nombre,
            "total": total,
            "unidades": unidades,
            "items": items,
            "fecha_creacion":
                cuenta.fecha_creacion.strftime(
                    "%d/%m/%Y %H:%M"
                )
        })

    return jsonify({
        "ok": True,
        "cuentas": resultado
    })

@app.route("/api/cuentas/transferencias/destinatarios")
def destinatarios_transferencia_cuenta():

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:
        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    usuarios = Usuario.query.filter(
        Usuario.activo.is_(True),
        Usuario.rol.in_(["SuperAdmin", "Administrador", "Cajero"]),
        Usuario.id != session["usuario_id"]
    ).order_by(
        Usuario.usuario
    ).all()

    return jsonify({
        "ok": True,
        "usuarios": [
            {
                "id": usuario.id,
                "usuario": usuario.usuario,
                "rol": usuario.rol
            }
            for usuario in usuarios
        ]
    })


@app.route(
    "/api/cuentas/<int:cuenta_id>/transferir",
    methods=["POST"]
)
def transferir_cuenta(cuenta_id):

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:
        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    caja = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()
    if not caja:
        return jsonify({
            "ok": False,
            "mensaje": "Debes abrir tu caja antes de transferir una cuenta"
        }), 400

    cuenta = Cuenta.query.filter_by(
        id=cuenta_id,
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).first()
    if not cuenta:
        return jsonify({
            "ok": False,
            "mensaje": "La cuenta ya no está disponible para transferir"
        }), 404

    data = obtener_json_dict()
    try:
        destinatario_id = int(data.get("destinatario_id")) if data else 0
    except (TypeError, ValueError):
        destinatario_id = 0

    destinatario = db.session.get(Usuario, destinatario_id)
    if (
        not destinatario
        or not destinatario.activo
        or destinatario.rol not in ["SuperAdmin", "Administrador", "Cajero"]
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona un usuario activo que pueda recibir cuentas"
        }), 400

    if destinatario.id == session["usuario_id"]:
        return jsonify({
            "ok": False,
            "mensaje": "No puedes transferir una cuenta a tu propio usuario"
        }), 400

    transferencia_pendiente = TransferenciaCuenta.query.filter_by(
        cuenta_id=cuenta.id,
        estado="pendiente"
    ).first()
    if transferencia_pendiente:
        return jsonify({
            "ok": False,
            "mensaje": "Esta cuenta ya tiene una transferencia pendiente"
        }), 409

    cuenta.estado = "transferida"
    cuenta.caja_id = caja.id
    db.session.add(
        TransferenciaCuenta(
            cuenta_id=cuenta.id,
            remitente_id=session["usuario_id"],
            destinatario_id=destinatario.id
        )
    )
    db.session.commit()

    return jsonify({
        "ok": True,
        "mensaje": f"Cuenta enviada a {destinatario.usuario}"
    })


@app.route("/api/cuentas/transferencias/recibidas")
def transferencias_cuenta_recibidas():

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:
        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    transferencias = TransferenciaCuenta.query.filter_by(
        destinatario_id=session["usuario_id"],
        estado="pendiente"
    ).order_by(
        TransferenciaCuenta.fecha_solicitud.desc(),
        TransferenciaCuenta.id.desc()
    ).all()

    resultado = []
    for transferencia in transferencias:
        cuenta = db.session.get(Cuenta, transferencia.cuenta_id)
        remitente = db.session.get(Usuario, transferencia.remitente_id)
        if (
            not cuenta
            or cuenta.estado != "transferida"
            or cuenta.usuario_id != transferencia.remitente_id
        ):
            continue

        resultado.append({
            "id": transferencia.id,
            "cuenta_id": cuenta.id,
            "nombre": cuenta.nombre,
            "remitente": (
                remitente.usuario
                if remitente
                else "Usuario no disponible"
            ),
            "fecha": transferencia.fecha_solicitud.strftime(
                "%d/%m/%Y %H:%M"
            ),
            "productos": db.session.query(
                func.coalesce(func.sum(DetalleCuenta.cantidad), 0)
            ).filter_by(
                cuenta_id=cuenta.id
            ).scalar()
        })

    return jsonify({
        "ok": True,
        "transferencias": resultado
    })


@app.route(
    "/api/cuentas/transferencias/<int:transferencia_id>/aceptar",
    methods=["POST"]
)
def aceptar_transferencia_cuenta(transferencia_id):

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:
        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    transferencia = TransferenciaCuenta.query.filter_by(
        id=transferencia_id,
        destinatario_id=session["usuario_id"],
        estado="pendiente"
    ).first()
    if not transferencia:
        return jsonify({
            "ok": False,
            "mensaje": "La transferencia ya no está disponible"
        }), 404

    caja = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()
    if not caja:
        return jsonify({
            "ok": False,
            "mensaje": "Debes abrir tu caja para recibir cuentas transferidas"
        }), 400

    cuenta = db.session.get(Cuenta, transferencia.cuenta_id)
    if (
        not cuenta
        or cuenta.estado != "transferida"
        or cuenta.usuario_id != transferencia.remitente_id
    ):
        return jsonify({
            "ok": False,
            "mensaje": "La cuenta transferida ya no está disponible"
        }), 409

    cuenta.usuario_id = session["usuario_id"]
    cuenta.caja_id = caja.id
    cuenta.estado = "abierta"
    transferencia.estado = "aceptada"
    transferencia.fecha_respuesta = ahora_negocio()
    db.session.commit()

    return jsonify({
        "ok": True,
        "mensaje": f"Recibiste la cuenta «{cuenta.nombre}»"
    })

@app.route(
    "/api/cuentas",
    methods=["POST"]
)
def crear_cuenta():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    caja_abierta = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()

    if not caja_abierta:

        return jsonify({
            "ok": False,
            "mensaje":
                "Debes abrir tu caja antes de crear una cuenta"
        }), 400

    data = request.get_json() or {}

    nombre = str(
        data.get(
            "nombre",
            ""
        )
    ).strip()

    if not nombre:

        return jsonify({
            "ok": False,
            "mensaje":
                "Escribe un nombre para la cuenta"
        }), 400

    cuenta = Cuenta(
        nombre=nombre,
        estado="abierta",
        usuario_id=session["usuario_id"],
        caja_id=caja_abierta.id
    )

    db.session.add(cuenta)
    db.session.commit()

    return jsonify({
        "ok": True,
        "cuenta": {
            "id": cuenta.id,
            "nombre": cuenta.nombre
        }
    })

@app.route(
    "/api/cuentas/<int:cuenta_id>"
)
def ver_cuenta(cuenta_id):

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    cuenta = Cuenta.query.filter_by(
        id=cuenta_id,
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).first()

    if not cuenta:

        return jsonify({
            "ok": False,
            "mensaje": "Cuenta no encontrada"
        }), 404

    detalles = DetalleCuenta.query.filter_by(
        cuenta_id=cuenta.id
    ).order_by(
        DetalleCuenta.id
    ).all()

    items = []

    total = 0

    for detalle in detalles:

        subtotal = (
            detalle.precio_unitario *
            detalle.cantidad
        )

        total += subtotal

        items.append({
            "id": detalle.id,
            "producto_id": detalle.producto_id,
            "nombre": detalle.producto_nombre,
            "precio_unitario":
                detalle.precio_unitario,
            "cantidad": detalle.cantidad,
            "subtotal": subtotal
        })

    return jsonify({
        "ok": True,
        "cuenta": {
            "id": cuenta.id,
            "nombre": cuenta.nombre,
            "items": items,
            "total": total
        }
    })

@app.route(
    "/api/cuentas/<int:cuenta_id>/productos",
    methods=["POST"]
)
def agregar_producto_cuenta(cuenta_id):

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    cuenta = Cuenta.query.filter_by(
        id=cuenta_id,
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).first()

    if not cuenta:

        return jsonify({
            "ok": False,
            "mensaje": "Cuenta no encontrada"
        }), 404

    data = request.get_json() or {}

    producto_id = data.get(
        "producto_id"
    )

    producto = db.session.get(
        Producto,
        producto_id
    )

    if not producto or not producto.activo:

        return jsonify({
            "ok": False,
            "mensaje": "Producto no disponible"
        }), 404

    detalle = DetalleCuenta.query.filter_by(
        cuenta_id=cuenta.id,
        producto_id=producto.id
    ).first()

    if detalle and detalle.cantidad >= MAXIMO_UNIDADES_LINEA_CUENTA:
        return jsonify({
            "ok": False,
            "mensaje": (
                "No se pueden agregar más de "
                f"{MAXIMO_UNIDADES_LINEA_CUENTA} unidades del mismo producto"
            )
        }), 400

    # Reserva la unidad en la misma transacción que el cambio de la cuenta.
    quedan = reservar_unidades(producto, 1)
    if quedan is not None:
        return respuesta_sin_unidades(producto, quedan)
    avisar_si_se_agoto(producto)

    if detalle:

        detalle.cantidad += 1
        detalle.fecha_reserva = hoy_negocio()

    else:

        detalle = DetalleCuenta(
            cuenta_id=cuenta.id,
            producto_id=producto.id,
            producto_nombre=producto.nombre,
            precio_unitario=producto.precio,
            cantidad=1,
            fecha_reserva=hoy_negocio()
        )

        db.session.add(detalle)

    db.session.commit()

    return jsonify({
        "ok": True
    })

@app.route(
    "/api/cuentas/<int:cuenta_id>/productos/<int:detalle_id>",
    methods=["PATCH"]
)
def cambiar_cantidad_cuenta(
    cuenta_id,
    detalle_id
):

    if "usuario_id" not in session:

        return jsonify({
            "ok": False
        }), 401

    cuenta = Cuenta.query.filter_by(
        id=cuenta_id,
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).first()

    if not cuenta:

        return jsonify({
            "ok": False,
            "mensaje": "Cuenta no encontrada"
        }), 404

    detalle = DetalleCuenta.query.filter_by(
        id=detalle_id,
        cuenta_id=cuenta.id
    ).first()

    if not detalle:

        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404

    data = request.get_json() or {}

    try:

        cantidad = int(
            data.get(
                "cantidad",
                0
            )
        )

    except (TypeError, ValueError):

        return jsonify({
            "ok": False,
            "mensaje": "Cantidad no válida"
        }), 400

    if cantidad > MAXIMO_UNIDADES_LINEA_CUENTA:

        return jsonify({
            "ok": False,
            "mensaje": (
                "La cantidad máxima por producto es "
                f"{MAXIMO_UNIDADES_LINEA_CUENTA}"
            )
        }), 400

    nueva_cantidad = max(cantidad, 0)
    diferencia = nueva_cantidad - detalle.cantidad

    if diferencia > 0:
        producto = (
            db.session.get(Producto, detalle.producto_id)
            if detalle.producto_id is not None
            else None
        )
        if producto:
            quedan = reservar_unidades(producto, diferencia)
            if quedan is not None:
                return respuesta_sin_unidades(producto, quedan)
            avisar_si_se_agoto(producto)
        detalle.fecha_reserva = hoy_negocio()
    elif diferencia < 0:
        devolver_unidades(
            detalle.producto_id,
            -diferencia,
            detalle.fecha_reserva
        )

    if cantidad <= 0:

        db.session.delete(detalle)

    else:

        detalle.cantidad = cantidad

    db.session.commit()

    return jsonify({
        "ok": True
    })

@app.route(
    "/api/cuentas/<int:cuenta_id>/productos/<int:detalle_id>",
    methods=["DELETE"]
)
def eliminar_producto_cuenta(
    cuenta_id,
    detalle_id
):

    if "usuario_id" not in session:

        return jsonify({
            "ok": False
        }), 401

    cuenta = Cuenta.query.filter_by(
        id=cuenta_id,
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).first()

    if not cuenta:

        return jsonify({
            "ok": False,
            "mensaje": "Cuenta no encontrada"
        }), 404

    detalle = DetalleCuenta.query.filter_by(
        id=detalle_id,
        cuenta_id=cuenta.id
    ).first()

    if not detalle:

        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404

    devolver_unidades(
        detalle.producto_id,
        detalle.cantidad,
        detalle.fecha_reserva
    )
    db.session.delete(detalle)
    db.session.commit()

    return jsonify({
        "ok": True
    })

@app.route(
    "/api/cuentas/<int:cuenta_id>/cancelar",
    methods=["POST"]
)
def cancelar_cuenta(cuenta_id):

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    cuenta = Cuenta.query.filter_by(
        id=cuenta_id,
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).first()

    if not cuenta:

        return jsonify({
            "ok": False,
            "mensaje": "Cuenta no encontrada"
        }), 404

    detalles = DetalleCuenta.query.filter_by(
        cuenta_id=cuenta.id
    ).all()

    for detalle in detalles:

        devolver_unidades(
            detalle.producto_id,
            detalle.cantidad,
            detalle.fecha_reserva
        )
        db.session.delete(detalle)

    cuenta.estado = "cancelada"
    cuenta.fecha_cierre = ahora_negocio()

    db.session.commit()

    return jsonify({
        "ok": True,
        "mensaje": "Cuenta cancelada"
    })

CAMPOS_PAGO_CUENTA = {
    "Efectivo": "pago_efectivo",
    "Transferencia": "pago_transferencia",
    "Tarjeta": "pago_tarjeta"
}


def parsear_importes_pago(pagos):
    """Valida los importes por método (>= 0, redondeados a 2 decimales).

    Recibe {"Efectivo": x, "Transferencia": y, "Tarjeta": z} y devuelve
    {"pago_efectivo": ..., "pago_transferencia": ..., "pago_tarjeta": ...}.
    """

    importes_pago = {}
    for metodo, campo in CAMPOS_PAGO_CUENTA.items():
        importe = pagos.get(metodo, 0)
        if isinstance(importe, bool):
            raise ValueError(f"El importe de {metodo.lower()} no es válido")
        importes_pago[campo] = round(
            parsear_float(
                importe,
                f"El importe de {metodo.lower()}",
                minimo=0
            ),
            2
        )
    return importes_pago


def metodo_pago_desde_importes(importes_pago):
    """Un solo método con importe > 0 o "Mixto"."""

    metodos_usados = [
        metodo
        for metodo, campo in CAMPOS_PAGO_CUENTA.items()
        if importes_pago[campo] > 0
    ]
    return (
        metodos_usados[0]
        if len(metodos_usados) == 1
        else "Mixto"
    )


@app.route(
    "/api/cuentas/<int:cuenta_id>/confirmar",
    methods=["POST"]
)
def confirmar_cuenta(cuenta_id):

    if "usuario_id" not in session:

        return jsonify({
            "ok": False
        }), 401

    data = obtener_json_dict()

    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona un método de pago válido"
        }), 400

    pagos = data.get("pagos")

    if not isinstance(pagos, dict):
        return jsonify({
            "ok": False,
            "mensaje": "Indica el valor pagado en cada forma de pago"
        }), 400

    cuenta = Cuenta.query.filter_by(
        id=cuenta_id,
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).first()

    if not cuenta:

        return jsonify({
            "ok": False,
            "mensaje": "Cuenta no encontrada"
        }), 404

    caja = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()

    if not caja:

        return jsonify({
            "ok": False,
            "mensaje":
                "Debes abrir tu caja antes de confirmar la venta"
        }), 400

    detalles = DetalleCuenta.query.filter_by(
        cuenta_id=cuenta.id
    ).all()

    if not detalles:

        return jsonify({
            "ok": False,
            "mensaje": "La cuenta está vacía"
        }), 400

    total = 0

    for detalle in detalles:
        total += (
            detalle.precio_unitario *
            detalle.cantidad
        )

    try:
        importes_pago = parsear_importes_pago(pagos)
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    total_pago = round(sum(importes_pago.values()), 2)
    total_cuenta = round(total, 2)

    if total_pago <= 0:
        return jsonify({
            "ok": False,
            "mensaje": "El importe pagado debe ser mayor que cero"
        }), 400

    if total_pago != total_cuenta:
        return jsonify({
            "ok": False,
            "mensaje": (
                "La suma de los pagos debe coincidir con el total "
                f"de la cuenta ({formato_dinero(total_cuenta)})"
            )
        }), 400

    efectivo_aplicado = importes_pago["pago_efectivo"]
    efectivo_recibido = data.get("efectivo_recibido", 0)
    if isinstance(efectivo_recibido, bool):
        return jsonify({
            "ok": False,
            "mensaje": "El efectivo recibido no es válido"
        }), 400

    try:
        efectivo_recibido = round(
            parsear_float(
                efectivo_recibido,
                "El efectivo recibido",
                minimo=0
            ),
            2
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    if efectivo_aplicado > 0 and efectivo_recibido < efectivo_aplicado:
        return jsonify({
            "ok": False,
            "mensaje": "El efectivo recibido no puede ser menor al efectivo aplicado"
        }), 400

    if efectivo_aplicado == 0 and efectivo_recibido != 0:
        return jsonify({
            "ok": False,
            "mensaje": "No se puede registrar efectivo recibido si no se paga en efectivo"
        }), 400

    cambio_devuelto = round(
        efectivo_recibido - efectivo_aplicado,
        2
    )

    metodo_pago = metodo_pago_desde_importes(importes_pago)

    for detalle in detalles:
        for _ in range(
            detalle.cantidad
        ):

            venta = Venta(
                producto=
                    detalle.producto_nombre,

                precio=
                    detalle.precio_unitario,

                metodo_pago="Cuenta",

                usuario_id=
                    session["usuario_id"],

                caja_id=
                    caja.id,

                cuenta_id=
                    cuenta.id
            )

            db.session.add(venta)

    cuenta.estado = "confirmada"
    cuenta.fecha_cierre = ahora_negocio()
    cuenta.caja_id = caja.id
    cuenta.metodo_pago = metodo_pago
    cuenta.pago_efectivo = importes_pago["pago_efectivo"]
    cuenta.pago_transferencia = importes_pago["pago_transferencia"]
    cuenta.pago_tarjeta = importes_pago["pago_tarjeta"]
    cuenta.efectivo_recibido = efectivo_recibido
    cuenta.cambio_devuelto = cambio_devuelto

    db.session.commit()

    return jsonify({
        "ok": True,
        "total": total,
        "metodo_pago": metodo_pago,
        "pagos": importes_pago,
        "efectivo_recibido": efectivo_recibido,
        "cambio_devuelto": cambio_devuelto
    })

@app.route(
    "/api/cajas/<int:caja_id>/detalle"
)
def detalle_caja(caja_id):

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador",
        "Cajero"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    caja = Caja.query.filter_by(
        id=caja_id,
        usuario_id=session["usuario_id"]
    ).first()

    if not caja:

        return jsonify({
            "ok": False,
            "mensaje": "Caja no encontrada"
        }), 404

    cuentas = Cuenta.query.filter_by(
        caja_id=caja.id,
        usuario_id=session["usuario_id"],
        estado="confirmada"
    ).order_by(
        Cuenta.fecha_cierre.desc()
    ).all()

    cuentas_resultado = []

    total_cuentas = 0

    for cuenta in cuentas:

        detalles = DetalleCuenta.query.filter_by(
            cuenta_id=cuenta.id
        ).order_by(
            DetalleCuenta.id
        ).all()

        productos = []

        total_cuenta = 0

        for detalle in detalles:

            subtotal = (
                detalle.precio_unitario *
                detalle.cantidad
            )

            total_cuenta += subtotal

            productos.append({
                "nombre":
                    detalle.producto_nombre,

                "precio_unitario":
                    detalle.precio_unitario,

                "cantidad":
                    detalle.cantidad,

                "subtotal":
                    subtotal
            })

        total_cuentas += total_cuenta

        cuentas_resultado.append({
            "id": cuenta.id,

            "nombre": cuenta.nombre,

            "fecha_cierre": (
                cuenta.fecha_cierre.strftime(
                    "%d/%m/%Y %H:%M"
                )
                if cuenta.fecha_cierre
                else "-"
            ),

            "total": total_cuenta,

            "productos": productos
        })

    return jsonify({
        "ok": True,

        "caja": {
            "id": caja.id,

            "fecha_apertura":
                caja.fecha.strftime(
                    "%d/%m/%Y %H:%M"
                ),

            "fecha_cierre": (
                caja.fecha_cierre.strftime(
                    "%d/%m/%Y %H:%M"
                )
                if caja.fecha_cierre
                else "-"
            ),

            "apertura": caja.apertura,

            "cierre_real":
                caja.cierre_real,

            "diferencia":
                caja.diferencia,

            "abierta":
                caja.abierta,

            "numero_cuentas":
                len(cuentas_resultado),

            "total_cuentas":
                total_cuentas
        },

        "cuentas":
            cuentas_resultado
    })

# ---------- Compras de inventario (varias líneas y comprobante) ----------

def carpeta_comprobantes_local():
    return app.config.get(
        "CARPETA_COMPROBANTES_LOCAL",
        os.path.join(app.instance_path, "comprobantes")
    )


class CompraNoValida(ValueError):
    """Datos de la compra no válidos (respuesta 400 con el mensaje)."""


def _texto_opcional(valor, maximo, nombre_campo):

    if valor is None:
        return None
    if not isinstance(valor, str):
        raise CompraNoValida(f"{nombre_campo} debe ser texto")
    valor = valor.strip()
    if len(valor) > maximo:
        raise CompraNoValida(
            f"{nombre_campo} no puede superar {maximo} caracteres"
        )
    return valor or None


def leer_fecha_compra(valor):
    """Fecha de la compra (YYYY-MM-DD) con la hora actual del negocio.

    Vacía = ahora. No se aceptan fechas futuras.
    """

    ahora = ahora_negocio()
    if valor in (None, ""):
        return ahora
    try:
        dia = date.fromisoformat(str(valor).strip())
    except ValueError as exc:
        raise CompraNoValida("La fecha de la compra no es válida") from exc
    if dia > ahora.date():
        raise CompraNoValida("La fecha de la compra no puede ser futura")
    if dia == ahora.date():
        return ahora
    return datetime.combine(dia, ahora.time().replace(microsecond=0))


def fecha_compra_fuera_de_periodo_cerrado(fecha):
    """Una compra no puede caer en un periodo ya contado: su día no puede
    ser anterior a la aplicación del último conteo. Si es ese mismo día,
    queda como mínimo a la hora de la aplicación (entra en el periodo
    siguiente)."""

    ultimo = ultimo_conteo_aplicado()
    if ultimo is None or ultimo.fecha_aplicacion is None:
        return fecha
    aplicado = ultimo.fecha_aplicacion
    if fecha.date() < aplicado.date():
        raise CompraNoValida(
            f"Ese periodo ya se contó el {aplicado.strftime('%d/%m')}; "
            "registra la compra con fecha posterior"
        )
    return max(fecha, aplicado)


def validar_lineas_compra(lineas):
    """Valida las líneas con las reglas de la compra de un producto.

    Devuelve dicts con: tipo, item (existente) o nombre/unidad/categoria
    (nuevo), cantidad (float), precio (Decimal) y precio_float.
    """

    if not isinstance(lineas, list) or not lineas:
        raise CompraNoValida("Añade al menos un producto a la compra")
    if len(lineas) > MAXIMO_LINEAS_COMPRA:
        raise CompraNoValida(
            f"Una compra puede tener como máximo {MAXIMO_LINEAS_COMPRA} "
            "productos"
        )

    validadas = []
    vistos = set()
    for numero, linea in enumerate(lineas, start=1):
        prefijo = f"Producto {numero}: " if len(lineas) > 1 else ""
        if not isinstance(linea, dict):
            raise CompraNoValida(f"{prefijo}los datos no son válidos")

        try:
            cantidad = parsear_float(
                linea.get("cantidad", 0),
                "La cantidad",
                minimo=0
            )
            precio = parsear_decimal_fondo(
                linea.get("precio", 0),
                "El precio",
                minimo=Decimal("0.00")
            )
        except ValueError as exc:
            raise CompraNoValida(f"{prefijo}{exc}") from exc
        if not isfinite(cantidad) or cantidad <= 0:
            raise CompraNoValida(
                f"{prefijo}la cantidad debe ser mayor que cero"
            )
        if precio <= 0:
            raise CompraNoValida(f"{prefijo}el precio debe ser mayor que cero")

        tipo = str(linea.get("tipo", "")).strip()
        if tipo == "existente":
            try:
                inventario_id = int(linea.get("inventario_id"))
            except (TypeError, ValueError) as exc:
                raise CompraNoValida(
                    f"{prefijo}selecciona un producto del inventario"
                ) from exc
            item = db.session.get(Inventario, inventario_id)
            if not item:
                raise CompraNoValida(
                    f"{prefijo}el producto no existe en el inventario"
                )
            clave = item.nombre.strip().lower()
            datos = {"tipo": tipo, "item": item, "nombre": item.nombre,
                     "unidad": item.unidad}
        elif tipo == "nuevo":
            nombre = linea.get("nombre")
            unidad = linea.get("unidad")
            nombre = nombre.strip() if isinstance(nombre, str) else ""
            unidad = unidad.strip() if isinstance(unidad, str) else ""
            categoria = normalizar_categoria_inventario(
                linea.get("categoria", "Otros")
            )
            if not nombre:
                raise CompraNoValida(f"{prefijo}escribe el nombre del producto")
            if len(nombre) > 100:
                raise CompraNoValida(
                    f"{prefijo}el nombre no puede superar 100 caracteres"
                )
            if not unidad:
                raise CompraNoValida(f"{prefijo}selecciona una unidad")
            if len(unidad) > 20:
                raise CompraNoValida(
                    f"{prefijo}la unidad no puede superar 20 caracteres"
                )
            if categoria is None:
                raise CompraNoValida(
                    f"{prefijo}escribe una categoría de hasta 50 caracteres"
                )
            if Inventario.query.filter(
                func.lower(Inventario.nombre) == nombre.lower()
            ).first():
                raise CompraNoValida(
                    f"{prefijo}«{nombre}» ya existe. "
                    "Selecciónalo como producto existente."
                )
            clave = nombre.lower()
            datos = {"tipo": tipo, "nombre": nombre, "unidad": unidad,
                     "categoria": categoria}
        else:
            raise CompraNoValida(
                f"{prefijo}selecciona si el producto es existente o nuevo"
            )

        if clave in vistos:
            raise CompraNoValida(
                f"«{datos['nombre']}» está repetido en la compra. "
                "Junta las cantidades en una sola línea."
            )
        vistos.add(clave)

        datos.update(
            cantidad=cantidad,
            precio=precio,
            precio_float=float(precio)
        )
        validadas.append(datos)
    return validadas


def leer_solicitud_compra():
    """Cabecera, líneas y archivos desde multipart (formulario) o JSON.

    El JSON es el formato anterior de un solo producto (tipo_producto,
    inventario_id o nombre/unidad/categoria, cantidad, precio, metodo_pago)
    y no admite comprobantes.
    """

    if request.mimetype == "multipart/form-data":
        formulario = request.form
        try:
            lineas = json.loads(formulario.get("lineas", ""))
        except ValueError as exc:
            raise CompraNoValida(
                "Los productos de la compra no son válidos"
            ) from exc
        cabecera = {
            "fecha": formulario.get("fecha"),
            "proveedor": formulario.get("proveedor"),
            "numero_factura": formulario.get("numero_factura"),
            "metodo_pago": formulario.get("metodo_pago", ""),
            "observaciones": formulario.get("observaciones")
        }
        return cabecera, lineas, request.files.getlist("comprobantes")

    data = obtener_json_dict()
    if data is None:
        raise CompraNoValida("Los datos de la compra no son válidos")
    if "lineas" in data:
        lineas = data.get("lineas")
    else:
        lineas = [{
            "tipo": data.get("tipo_producto"),
            "inventario_id": data.get("inventario_id"),
            "nombre": data.get("nombre"),
            "unidad": data.get("unidad"),
            "categoria": data.get("categoria", "Otros"),
            "cantidad": data.get("cantidad", 0),
            "precio": data.get("precio", 0)
        }]
    cabecera = {
        clave: data.get(clave)
        for clave in (
            "fecha", "proveedor", "numero_factura", "observaciones"
        )
    }
    cabecera["metodo_pago"] = data.get("metodo_pago", "")
    return cabecera, lineas, []


def aplicar_linea_compra(linea, documento):
    """Suma el stock (o crea el artículo) y añade la fila Compra."""

    cantidad = linea["cantidad"]
    precio = linea["precio_float"]
    if linea["tipo"] == "existente":
        item = linea["item"]
        stock_anterior = item.stock
        stock_nuevo = stock_anterior + cantidad
        linea["precio_unitario_anterior"] = item.precio_unitario
        item.stock = stock_nuevo
        item.precio_unitario = (
            (stock_anterior * item.precio_unitario + precio) / stock_nuevo
            if stock_nuevo > 0
            else 0
        )
        linea["precio_unitario_nuevo"] = item.precio_unitario
    else:
        linea["precio_unitario_nuevo"] = precio / cantidad
        item = Inventario(
            nombre=linea["nombre"],
            stock=cantidad,
            categoria=linea["categoria"],
            unidad=linea["unidad"],
            precio_compra=precio,
            precio_unitario=precio / cantidad
        )
        db.session.add(item)
        db.session.flush()

    db.session.add(Compra(
        inventario_id=item.id,
        precio_unitario_anterior=linea.get("precio_unitario_anterior"),
        fecha=documento.fecha,
        producto=linea["nombre"],
        cantidad=cantidad,
        unidad=linea["unidad"],
        precio=precio,
        metodo_pago=documento.metodo_pago,
        usuario_id=documento.usuario_id,
        compra_documento_id=documento.id
    ))


def respuesta_compra(mensaje, estado=400):
    return jsonify({"ok": False, "mensaje": mensaje}), estado


@app.route(
    "/api/inventario/compras",
    methods=["POST"]
)
def registrar_compra_inventario():
    """Compra de inventario: cabecera, líneas y de 0 a 3 comprobantes.

    Orden: valida todo (también el saldo) → sube los archivos → crea el
    documento, las líneas, el stock y la auditoría en una transacción. Si
    falla una subida no se crea nada; si falla la base de datos se borran
    los archivos subidos.
    """

    if "usuario_id" not in session:
        return respuesta_compra("Sesión no iniciada", 401)

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:
        return respuesta_compra("No autorizado", 403)

    # Fotos comprimidas + PDF: hasta ~4,5 MB (límite de Vercel).
    request.max_content_length = TAMANO_MAXIMO_PETICION

    try:
        cabecera, lineas, archivos = leer_solicitud_compra()

        metodo_pago = str(cabecera.get("metodo_pago") or "").strip()
        if metodo_pago not in UBICACIONES_FONDO:
            raise CompraNoValida(
                "Selecciona si la compra se paga en efectivo o banco"
            )
        fecha = fecha_compra_fuera_de_periodo_cerrado(
            leer_fecha_compra(cabecera.get("fecha"))
        )
        proveedor = _texto_opcional(
            cabecera.get("proveedor"), 120, "El proveedor"
        )
        numero_factura = _texto_opcional(
            cabecera.get("numero_factura"), 60, "El número de factura"
        )
        observaciones = _texto_opcional(
            cabecera.get("observaciones"), 500, "Las observaciones"
        )

        lineas = validar_lineas_compra(lineas)
        total = sum(
            (linea["precio"] for linea in lineas),
            Decimal("0.00")
        )

        comprobantes = validar_comprobantes(archivos)
        if not comprobantes and total >= COMPROBANTE_OBLIGATORIO_DESDE:
            raise CompraNoValida(
                "Adjunta la foto o el PDF de la factura: es obligatorio "
                "en compras desde "
                f"{formato_dinero(Decimal(COMPROBANTE_OBLIGATORIO_DESDE))}"
            )
    except (CompraNoValida, ComprobanteNoValido) as exc:
        return respuesta_compra(str(exc))

    # Primera comprobación del saldo, antes de subir nada. Se repite con
    # el Fondo bloqueado justo antes de guardar.
    mensaje_saldo = saldo_insuficiente_fondo(metodo_pago, total)
    if mensaje_saldo:
        return respuesta_compra(mensaje_saldo)
    db.session.rollback()

    carpeta = carpeta_comprobantes_local()
    subidos = []
    try:
        for comprobante in comprobantes:
            ruta, url = subir_comprobante(comprobante, carpeta)
            subidos.append((comprobante, ruta, url))
    except ErrorAlmacenamiento:
        eliminar_comprobantes([(r, u) for _c, r, u in subidos], carpeta)
        app.logger.exception("No se pudo subir el comprobante de la compra")
        return respuesta_compra(
            "No se pudo guardar el comprobante. Inténtalo de nuevo; "
            "la compra no se ha registrado.",
            502
        )

    try:
        bloquear_operacion_fondo()
        mensaje_saldo = saldo_insuficiente_fondo(metodo_pago, total)
        if mensaje_saldo:
            db.session.rollback()
            eliminar_comprobantes([(r, u) for _c, r, u in subidos], carpeta)
            return respuesta_compra(mensaje_saldo)

        # Las líneas se validaron antes de subir: se vuelven a leer los
        # artículos dentro de la transacción.
        for linea in lineas:
            if linea["tipo"] == "existente":
                linea["item"] = db.session.get(Inventario, linea["item"].id)
                if linea["item"] is None:
                    raise CompraNoValida(
                        f"«{linea['nombre']}» ya no existe en el inventario"
                    )

        documento = CompraDocumento(
            fecha=fecha,
            proveedor=proveedor,
            numero_factura=numero_factura,
            metodo_pago=metodo_pago,
            total=total,
            observaciones=observaciones,
            usuario_id=session["usuario_id"]
        )
        db.session.add(documento)
        db.session.flush()

        for linea in lineas:
            aplicar_linea_compra(linea, documento)

        for comprobante, ruta, url in subidos:
            db.session.add(CompraComprobante(
                compra_documento_id=documento.id,
                ruta=ruta,
                url=url,
                tipo_mime=comprobante.tipo_mime,
                tamano_bytes=comprobante.tamano,
                nombre_original=comprobante.nombre_original or None
            ))

        registrar_auditoria(
            "compra",
            documento.id,
            "crear",
            nuevos={
                "fecha": documento.fecha.isoformat(),
                "proveedor": proveedor,
                "numero_factura": numero_factura,
                "metodo_pago": metodo_pago,
                "total": float(total),
                "observaciones": observaciones,
                "lineas": [
                    {
                        "producto": linea["nombre"],
                        "cantidad": linea["cantidad"],
                        "unidad": linea["unidad"],
                        "precio": linea["precio_float"],
                        # Costo promedio ponderado antes y después.
                        "precio_unitario_anterior": linea.get(
                            "precio_unitario_anterior"
                        ),
                        "precio_unitario_nuevo": round(
                            linea["precio_unitario_nuevo"], 2
                        ),
                        **(
                            {"nuevo": True}
                            if linea["tipo"] == "nuevo"
                            else {}
                        )
                    }
                    for linea in lineas
                ],
                "comprobantes": len(subidos)
            }
        )
        db.session.commit()
    except CompraNoValida as exc:
        db.session.rollback()
        eliminar_comprobantes([(r, u) for _c, r, u in subidos], carpeta)
        return respuesta_compra(str(exc))
    except SQLAlchemyError:
        db.session.rollback()
        eliminar_comprobantes([(r, u) for _c, r, u in subidos], carpeta)
        app.logger.exception("No se pudo registrar la compra")
        return respuesta_compra(
            "No se pudo registrar la compra. Inténtalo de nuevo.",
            500
        )
    except Exception:
        db.session.rollback()
        eliminar_comprobantes([(r, u) for _c, r, u in subidos], carpeta)
        raise

    return jsonify({
        "ok": True,
        "mensaje": "Compra registrada correctamente",
        "compra": {
            "id": documento.id,
            "total": float(total),
            "lineas": len(lineas),
            "comprobantes": len(subidos)
        }
    })


def comprobantes_json(comprobantes):
    return [
        {
            "id": comprobante.id,
            "url": comprobante.url,
            "tipo_mime": comprobante.tipo_mime,
            "es_pdf": comprobante.tipo_mime == "application/pdf",
            "nombre_original": comprobante.nombre_original or "",
            "tamano_bytes": comprobante.tamano_bytes
        }
        for comprobante in comprobantes
    ]


@app.route("/api/compras/<int:documento_id>/comprobantes")
def comprobantes_compra(documento_id):
    """URLs públicas de los comprobantes; solo para administración."""

    if "usuario_id" not in session:
        return respuesta_compra("Sesión no iniciada", 401)
    if session.get("rol") not in ["SuperAdmin", "Administrador"]:
        return respuesta_compra("No autorizado", 403)

    documento = db.session.get(CompraDocumento, documento_id)
    if documento is None:
        return respuesta_compra("La compra no existe", 404)

    comprobantes = CompraComprobante.query.filter_by(
        compra_documento_id=documento.id
    ).order_by(CompraComprobante.id).all()
    return jsonify({
        "ok": True,
        "comprobantes": comprobantes_json(comprobantes)
    })


@app.route(PREFIJO_URL_LOCAL + "<path:ruta>")
def comprobante_local(ruta):
    """Solo desarrollo sin Supabase: sirve instance/comprobantes."""

    if "usuario_id" not in session:
        return redirect("/login")
    if session.get("rol") not in ["SuperAdmin", "Administrador"]:
        return "No autorizado", 403
    if not RUTA_COMPROBANTE_VALIDA.match(ruta):
        return "No encontrado", 404
    return send_from_directory(carpeta_comprobantes_local(), ruta)

@app.route(
    "/api/inventario/<int:inventario_id>/ajuste",
    methods=["POST"]
)
def ajustar_inventario(inventario_id):
    """Deshabilitado: el stock solo entra por compras y se corrige con el
    conteo quincenal (AjusteInventario lo crea solo el conteo)."""

    if "usuario_id" not in session:
        return jsonify({"ok": False, "mensaje": "Sesión no iniciada"}), 401
    return jsonify({
        "ok": False,
        "mensaje": MENSAJE_AJUSTE_DESHABILITADO
    }), 410


@app.route("/inventario/compras")
def historial_compras_inventario():

    return redirect(
        url_for("historial_inventario")
    )

@app.route("/inventario/ajustes")
def historial_ajustes_inventario():

    return redirect(
        url_for("historial_inventario")
    )

@app.route("/inventario/historial")
def historial_inventario():

    if "usuario_id" not in session:

        return redirect(
            "/login"
        )

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return redirect(
            "/dashboard"
        )

    if request.args.get("vista") == "compras":
        return historial_compras_vista()
    if request.args.get("vista") == "conteos":
        return historial_conteos_vista()

    categorias = obtener_categorias_inventario()

    categoria_actual = request.args.get(
        "categoria",
        default="",
        type=str
    ).strip()

    if categoria_actual not in categorias:
        categoria_actual = ""

    movimiento_actual = request.args.get(
        "movimiento",
        default="",
        type=str
    ).strip()

    if movimiento_actual not in [
        "",
        "aumento",
        "disminucion",
        "precio"
    ]:
        movimiento_actual = ""

    pagina = max(
        1,
        request.args.get(
            "pagina",
            default=1,
            type=int
        )
    )

    por_pagina = 10

    categoria_inventario = func.coalesce(
        Inventario.categoria,
        literal("Otros")
    )

    compra_anulada = CompraDocumento.estado == "anulada"
    compras = db.session.query(
        Compra.id.label("id"),
        Compra.fecha.label("fecha"),
        Compra.producto.label("producto"),
        Compra.cantidad.label("variacion"),
        Compra.unidad.label("unidad"),
        case((compra_anulada, "Compra anulada"), else_="Entrada").label("tipo"),
        case((compra_anulada, "anulada"), else_="aumento").label("movimiento"),
        case(
            (
                compra_anulada,
                literal("Anulada: ") + func.coalesce(
                    CompraDocumento.motivo_anulacion, ""
                )
            ),
            else_="Compra registrada"
        ).label("motivo"),
        literal(None, type_=db.String).label("tipo_motivo"),
        Compra.usuario_id.label("usuario_id"),
        categoria_inventario.label("categoria"),
        literal(None).label("stock_anterior"),
        literal(None).label("stock_nuevo"),
        literal(None).label("precio_unitario_anterior"),
        literal(None).label("precio_unitario_nuevo")
    ).outerjoin(
        Inventario,
        func.lower(Inventario.nombre) ==
        func.lower(Compra.producto)
    ).outerjoin(
        CompraDocumento,
        CompraDocumento.id == Compra.compra_documento_id
    )

    ajuste_con_cambio_precio = (
        AjusteInventario.precio_unitario_anterior.isnot(None)
        & AjusteInventario.precio_unitario_nuevo.isnot(None)
        & (
            AjusteInventario.precio_unitario_anterior
            != AjusteInventario.precio_unitario_nuevo
        )
    )

    ajustes = db.session.query(
        AjusteInventario.id.label("id"),
        AjusteInventario.fecha.label("fecha"),
        AjusteInventario.producto.label("producto"),
        AjusteInventario.variacion.label("variacion"),
        AjusteInventario.unidad.label("unidad"),
        case(
            (
                ajuste_con_cambio_precio
                & (AjusteInventario.variacion == 0),
                "Cambio de precio"
            ),
            else_="Ajuste"
        ).label("tipo"),
        case(
            (
                ajuste_con_cambio_precio
                & (AjusteInventario.variacion == 0),
                "precio"
            ),
            (AjusteInventario.variacion > 0, "aumento"),
            else_="disminucion"
        ).label("movimiento"),
        AjusteInventario.motivo.label("motivo"),
        AjusteInventario.tipo_motivo.label("tipo_motivo"),
        AjusteInventario.usuario_id.label("usuario_id"),
        categoria_inventario.label("categoria"),
        AjusteInventario.stock_anterior.label(
            "stock_anterior"
        ),
        AjusteInventario.stock_nuevo.label(
            "stock_nuevo"
        ),
        AjusteInventario.precio_unitario_anterior.label(
            "precio_unitario_anterior"
        ),
        AjusteInventario.precio_unitario_nuevo.label(
            "precio_unitario_nuevo"
        )
    ).outerjoin(
        Inventario,
        Inventario.id == AjusteInventario.inventario_id
    )

    consumos = db.session.query(
        Consumo.id.label("id"),
        Consumo.fecha.label("fecha"),
        Consumo.producto.label("producto"),
        (-Consumo.cantidad).label("variacion"),
        Consumo.unidad.label("unidad"),
        literal("Consumo").label("tipo"),
        literal("disminucion").label("movimiento"),
        Consumo.motivo.label("motivo"),
        literal(None, type_=db.String).label("tipo_motivo"),
        literal(None).label("usuario_id"),
        categoria_inventario.label("categoria"),
        literal(None).label("stock_anterior"),
        literal(None).label("stock_nuevo"),
        literal(None).label("precio_unitario_anterior"),
        literal(None).label("precio_unitario_nuevo")
    ).outerjoin(
        Inventario,
        func.lower(Inventario.nombre) ==
        func.lower(Consumo.producto)
    )

    movimientos = union_all(
        compras,
        ajustes,
        consumos
    ).subquery()

    consulta = db.session.query(movimientos)

    if categoria_actual:
        consulta = consulta.filter(
            movimientos.c.categoria == categoria_actual
        )

    if movimiento_actual:
        consulta = consulta.filter(
            movimientos.c.movimiento == movimiento_actual
        )

    total_registros = consulta.count()

    total_paginas = max(
        1,
        (
            total_registros +
            por_pagina -
            1
        ) // por_pagina
    )

    if pagina > total_paginas:

        pagina = total_paginas

    registros = consulta.order_by(
        movimientos.c.fecha.desc(),
        movimientos.c.id.desc(),
        movimientos.c.tipo.desc()
    ).offset(
        (pagina - 1) * por_pagina
    ).limit(
        por_pagina
    ).all()

    ids_usuario = {
        registro.usuario_id
        for registro in registros
        if registro.usuario_id
    }

    usuarios = {
        usuario.id: usuario.usuario
        for usuario in Usuario.query.filter(
            Usuario.id.in_(ids_usuario)
        ).all()
    } if ids_usuario else {}

    resultado = [
        {
            "id": registro.id,
            "fecha": registro.fecha,
            "producto": registro.producto,
            "variacion": registro.variacion,
            "unidad": registro.unidad,
            "tipo": registro.tipo,
            "movimiento": registro.movimiento,
            "motivo": registro.motivo,
            "tipo_motivo": registro.tipo_motivo,
            "motivo_etiqueta": MOTIVOS_AJUSTE.get(registro.tipo_motivo),
            "categoria": registro.categoria,
            "stock_anterior": registro.stock_anterior,
            "stock_nuevo": registro.stock_nuevo,
            "precio_unitario_anterior": registro.precio_unitario_anterior,
            "precio_unitario_nuevo": registro.precio_unitario_nuevo,
            "usuario": usuarios.get(
                registro.usuario_id,
                "Sin usuario"
            )
        }
        for registro in registros
    ]

    return render_template(
        "inventario_historial.html",
        vista="movimientos",
        movimientos=resultado,
        categorias=categorias,
        categoria_actual=categoria_actual,
        movimiento_actual=movimiento_actual,
        pagina_actual=pagina,
        total_paginas=total_paginas,
        total_registros=total_registros
    )

# ---------- Conteo de inventario (cada ~15 días) ----------

ROLES_INVENTARIO = ("SuperAdmin", "Administrador")
CANTIDAD_MAXIMA_CONTEO = 10_000_000
TOLERANCIA_DIFERENCIA = 1e-9
# Orden y etiqueta de los ajustes valorados en el resumen del periodo.
ETIQUETAS_DESGLOSE_AJUSTES = {
    "merma_vencimiento": "Mermas y vencimientos",
    "dano": "Daños",
    "consumo_interno": "Consumo interno",
    "correccion_error": "Correcciones de error",
    "carga_inicial": "Cargas iniciales",
    "anterior": "Otros (anteriores)",
}


def respuesta_inventario_no_autorizado():
    """401/403 de las API de inventario; None si el rol puede."""

    if "usuario_id" not in session:
        return jsonify({"ok": False, "mensaje": "Sesión no iniciada"}), 401
    if session.get("rol") not in ROLES_INVENTARIO:
        return jsonify({"ok": False, "mensaje": "No autorizado"}), 403
    return None


def redireccion_inventario_no_autorizado():
    if "usuario_id" not in session:
        return redirect("/login")
    if session.get("rol") not in ROLES_INVENTARIO:
        return redirect("/dashboard")
    return None


def es_unidad_entera(unidad):
    return (unidad or "").strip().lower().rstrip(".") in UNIDADES_ENTERAS


def conteo_en_borrador():
    return ConteoInventario.query.filter_by(estado="borrador").first()


def es_conteo_inicial(conteo):
    """El primero que se aplica: mientras no hay ninguno aplicado, el
    borrador es el conteo inicial (carga lo que ya hay en bodega)."""

    if conteo.estado == "borrador":
        return ultimo_conteo_aplicado() is None
    return bool(conteo.inicial)


def nombre_conteo(conteo):
    return "Conteo inicial" if es_conteo_inicial(conteo) else f"Conteo #{conteo.id}"


def articulos_anadidos(conteo_id):
    return ConteoInventarioArticulo.query.filter_by(
        conteo_id=conteo_id
    ).order_by(ConteoInventarioArticulo.id).all()


def precios_pendientes(conteo_id):
    """Artículos sin precio, contados con más de 0 y sin precio indicado."""

    return [
        item.nombre
        for linea, item in lineas_conteo(conteo_id)
        if (
            linea.cantidad_contada is not None
            and linea.cantidad_contada > 0
            and (item.precio_unitario or 0) <= 0
            and not (linea.precio_unitario_contado or 0) > 0
        )
    ]


def leer_precio_unitario(valor, nombre="El precio por unidad"):
    precio = parsear_float(valor, nombre, minimo=0)
    if not isfinite(precio) or precio <= 0:
        raise ValueError(f"{nombre} debe ser mayor que cero")
    return round(precio, 2)


def progreso_conteo(conteo_id):
    total, contados = db.session.query(
        func.count(ConteoInventarioLinea.id),
        func.count(ConteoInventarioLinea.cantidad_contada)
    ).filter(
        ConteoInventarioLinea.conteo_id == conteo_id
    ).one()
    return {"contados": contados or 0, "total": total or 0}


def ultimo_conteo_aplicado(excluir_id=None):
    consulta = ConteoInventario.query.filter_by(estado="aplicado")
    if excluir_id is not None:
        consulta = consulta.filter(ConteoInventario.id != excluir_id)
    return consulta.order_by(
        ConteoInventario.fecha_aplicacion.desc(),
        ConteoInventario.id.desc()
    ).first()


def valor_inventario_actual():
    return decimal_fondo(db.session.query(
        func.coalesce(
            func.sum(Inventario.stock * Inventario.precio_unitario),
            0
        )
    ).scalar() or 0)


def inicio_de_los_registros():
    """Fecha más antigua con movimientos (periodo del primer conteo)."""

    fechas = [
        db.session.query(func.min(Compra.fecha)).scalar(),
        db.session.query(func.min(AjusteInventario.fecha)).scalar(),
        db.session.query(func.min(Cuenta.fecha_creacion)).scalar(),
        db.session.query(func.min(Venta.fecha)).scalar(),
    ]
    fechas = [fecha for fecha in fechas if fecha is not None]
    return min(fechas) if fechas else None


def compras_del_periodo(desde, hasta_exclusivo):
    consulta = db.session.query(
        func.coalesce(func.sum(Compra.precio), 0)
    ).filter(compra_vigente())
    if desde is not None:
        consulta = consulta.filter(Compra.fecha >= desde)
    return decimal_fondo(
        consulta.filter(Compra.fecha < hasta_exclusivo).scalar() or 0
    )


def ventas_del_periodo(desde, hasta_exclusivo):
    """Ventas con los mismos criterios que el Fondo: cuentas confirmadas
    (sin anuladas ni canceladas) por su fecha de cierre, más las ventas
    directas antiguas."""

    componentes = componentes_fondo(desde, hasta_exclusivo)
    return componentes["ventas"] + componentes["ventas_sin_clasificar"]


def ajustes_del_periodo(desde, hasta_exclusivo):
    """Ajustes manuales del periodo valorados, por tipo de motivo.

    No cuenta los de "conteo_fisico" (son la conciliación del conteo y ya
    forman parte del consumo). Cada ajuste se valora con el precio unitario
    que tenía el artículo en ese momento.
    """

    consulta = db.session.query(
        AjusteInventario.tipo_motivo,
        AjusteInventario.variacion,
        AjusteInventario.precio_unitario_anterior,
        Inventario.precio_unitario
    ).outerjoin(
        Inventario,
        Inventario.id == AjusteInventario.inventario_id
    ).filter(
        AjusteInventario.tipo_motivo != "conteo_fisico",
        AjusteInventario.variacion != 0,
        AjusteInventario.fecha < hasta_exclusivo
    )
    if desde is not None:
        consulta = consulta.filter(AjusteInventario.fecha >= desde)

    por_motivo = {}
    al_alza = Decimal("0.00")
    total = Decimal("0.00")
    for tipo, variacion, precio_entonces, precio_actual in consulta.all():
        precio = precio_entonces if precio_entonces is not None else (
            precio_actual or 0
        )
        valor = decimal_fondo(
            Decimal(str(variacion)) * Decimal(str(precio))
        )
        total += valor
        if valor > 0:
            al_alza += valor
        datos = por_motivo.setdefault(
            tipo, {"valor": Decimal("0.00"), "ajustes": 0}
        )
        datos["valor"] += valor
        datos["ajustes"] += 1

    desglose = [
        {
            "tipo": tipo,
            "etiqueta": etiqueta,
            "valor": por_motivo[tipo]["valor"],
            "ajustes": por_motivo[tipo]["ajustes"]
        }
        for tipo, etiqueta in ETIQUETAS_DESGLOSE_AJUSTES.items()
        if tipo in por_motivo
    ]
    return {"desglose": desglose, "al_alza": al_alza, "total": total}


def texto_hace_dias(fecha):
    dias = (hoy_negocio() - fecha.date()).days
    if dias <= 0:
        return "hoy"
    if dias == 1:
        return "ayer"
    return f"hace {dias} días"


def quincena_conteo(conteo):
    """(anio, mes, quincena) del conteo. Los aplicados antes del calendario
    no la tienen guardada: se deduce del corte más cercano a su aplicación."""

    if conteo.anio and conteo.mes and conteo.quincena:
        return (conteo.anio, conteo.mes, conteo.quincena)
    if conteo.fecha_aplicacion is not None:
        return quincena_mas_cercana(conteo.fecha_aplicacion.date())
    return None


def nombre_quincena_conteo(conteo):
    quincena = quincena_conteo(conteo)
    return nombre_quincena(*quincena) if quincena else None


def calendario_conteo(ultimo=None, consultar=True):
    """Quincena pendiente más antigua sin contar y su situación hoy.

    Sin ningún conteo aplicado toca el conteo inicial (cualquier día, para
    la quincena en curso).
    """

    hoy = hoy_negocio()
    if consultar and ultimo is None:
        ultimo = ultimo_conteo_aplicado()
    if ultimo is None:
        quincena = quincena_de(hoy)
        return {
            "inicial": True,
            "quincena": quincena,
            "nombre": nombre_quincena(*quincena),
            "en_ventana": True,
            "pendiente": False,
        }

    quincena = siguiente_quincena(*quincena_conteo(ultimo))
    corte = fecha_corte(*quincena)
    desde = apertura_quincena(*quincena)
    dias = (corte - hoy).days
    retraso = max(0, -dias)
    en_ventana = hoy >= desde
    return {
        "inicial": False,
        "quincena": quincena,
        "nombre": nombre_quincena(*quincena),
        "nombre_corto": nombre_quincena(
            *quincena, con_anio=quincena[0] != hoy.year
        ),
        "corte": corte,
        "apertura": desde,
        "dias": dias,
        "en_ventana": en_ventana,
        # Pendiente "en fecha": desde la apertura hasta que se aplique.
        "pendiente": en_ventana,
        "toca": dias <= 0,
        "retraso": retraso,
        "atrasado": retraso > DIAS_DE_GRACIA,
        "texto_proximo": (
            f"Próximo conteo: {corte.strftime('%d/%m/%Y')} ({texto_dias(dias)})"
            if dias >= 0
            else f"Conteo pendiente desde el {corte.strftime('%d/%m/%Y')}"
        ),
    }


def mensaje_conteo_fuera_de_fecha(calendario):
    return (
        f"Aún no toca: el conteo de la {calendario['nombre']} se puede "
        f"iniciar desde el {calendario['apertura'].strftime('%d/%m/%Y')}"
    )


def estado_conteos_inventario():
    """Para la pantalla de inventario: borrador abierto, último conteo y
    calendario quincenal."""

    borrador = conteo_en_borrador()
    ultimo = ultimo_conteo_aplicado()
    return {
        "calendario": calendario_conteo(ultimo, consultar=False),
        "inicial": ultimo is None,
        "borrador": (
            {"id": borrador.id, **progreso_conteo(borrador.id)}
            if borrador else None
        ),
        "ultimo": (
            {
                "id": ultimo.id,
                "fecha": ultimo.fecha_aplicacion,
                "hace": texto_hace_dias(ultimo.fecha_aplicacion)
            }
            if ultimo else None
        )
    }


def lineas_conteo(conteo_id):
    """[(linea, artículo)] ordenadas por categoría y nombre."""

    return db.session.query(
        ConteoInventarioLinea,
        Inventario
    ).join(
        Inventario,
        Inventario.id == ConteoInventarioLinea.inventario_id
    ).filter(
        ConteoInventarioLinea.conteo_id == conteo_id
    ).order_by(
        func.coalesce(Inventario.categoria, "Otros"),
        Inventario.nombre
    ).all()


def avisos_compras_tras_contar(conteo, filas):
    """Compras registradas después de contar un producto (no se resuelven
    solas: la cantidad contada no incluye esa compra)."""

    contadas = {
        item.nombre.strip().lower(): (linea, item)
        for linea, item in filas
        if linea.cantidad_contada is not None and linea.fecha_conteo
    }
    if not contadas:
        return []
    momento = func.coalesce(CompraDocumento.fecha_registro, Compra.fecha)
    compras = db.session.query(
        Compra.producto,
        momento
    ).outerjoin(
        CompraDocumento,
        CompraDocumento.id == Compra.compra_documento_id
    ).filter(
        momento >= conteo.fecha_inicio
    ).all()
    avisos = {}
    for producto, registrada in compras:
        clave = (producto or "").strip().lower()
        if clave in contadas and registrada > contadas[clave][0].fecha_conteo:
            avisos[contadas[clave][1].id] = contadas[clave][1].nombre
    return [
        {
            "inventario_id": inventario_id,
            "producto": nombre,
            "mensaje": (
                f"Ojo: se registró una compra de {nombre} después de "
                "contarla; revisa la cantidad"
            )
        }
        for inventario_id, nombre in sorted(
            avisos.items(), key=lambda par: par[1].lower()
        )
    ]


def revision_conteo(conteo):
    """Diferencias (mayores primero, en dinero) y productos sin contar,
    con el stock y el precio actuales."""

    filas = lineas_conteo(conteo.id)
    diferencias = []
    sin_diferencia = 0
    sin_contar = []
    for linea, item in filas:
        if linea.cantidad_contada is None:
            sin_contar.append({"linea": linea, "item": item})
            continue
        diferencia = linea.cantidad_contada - item.stock
        if abs(diferencia) <= TOLERANCIA_DIFERENCIA:
            sin_diferencia += 1
            continue
        precio = (
            item.precio_unitario
            if (item.precio_unitario or 0) > 0
            else (linea.precio_unitario_contado or 0)
        )
        diferencias.append({
            "linea": linea,
            "item": item,
            "stock_sistema": item.stock,
            "contado": linea.cantidad_contada,
            "diferencia": diferencia,
            "valor": decimal_fondo(
                Decimal(str(diferencia)) * Decimal(str(precio))
            )
        })
    diferencias.sort(key=lambda d: (-abs(d["valor"]), -abs(d["diferencia"])))
    inicial = es_conteo_inicial(conteo)
    return {
        "inicial": inicial,
        "articulos": articulos_anadidos(conteo.id) if inicial else [],
        "precios_pendientes": precios_pendientes(conteo.id) if inicial else [],
        "diferencias": diferencias,
        "sin_diferencia": sin_diferencia,
        "sin_contar": sin_contar,
        "avisos": avisos_compras_tras_contar(conteo, filas),
        "valor_diferencias": sum(
            (d["valor"] for d in diferencias), Decimal("0.00")
        ),
        **progreso_conteo(conteo.id)
    }


def resumen_periodo_conteo(conteo):
    """Totales guardados al aplicar + desglose de ajustes del periodo."""

    return {
        "quincena": nombre_quincena_conteo(conteo),
        "primero": conteo.valor_inicial is None,
        "valor_inicial": conteo.valor_inicial,
        "compras": conteo.compras_periodo,
        "ajustes": conteo.ajustes_periodo,
        "valor_final": conteo.valor_final,
        "consumo": conteo.consumo,
        "ventas": conteo.ventas_periodo,
        "porcentaje": conteo.porcentaje_consumo
    }


def cambiar_estado_borrador(conteo_id, valores):
    """Pasa el conteo de borrador a otro estado de forma atómica.

    True si este proceso lo cambió (nadie lo aplicó o canceló antes).
    """

    resultado = db.session.execute(
        update(ConteoInventario).where(
            ConteoInventario.id == conteo_id,
            ConteoInventario.estado == "borrador"
        ).values(**valores)
    )
    return resultado.rowcount == 1


@app.route("/api/inventario/conteos", methods=["POST"])
def iniciar_conteo_inventario():

    error = respuesta_inventario_no_autorizado()
    if error:
        return error

    abierto = conteo_en_borrador()
    if abierto:
        return jsonify({
            "ok": False,
            "mensaje": "Ya hay un conteo en curso. Continúalo o cancélalo",
            "conteo_id": abierto.id
        }), 409

    # Calendario: desde 1 día antes del corte de la quincena pendiente más
    # antigua (o después, atrasado). El conteo inicial, cualquier día. El
    # SuperAdmin puede adelantarlo con un comentario.
    data = obtener_json_dict() or {}
    calendario = calendario_conteo()
    forzado = False
    comentario = ""
    if not calendario["en_ventana"]:
        if not data.get("forzar"):
            return jsonify({
                "ok": False,
                "mensaje": mensaje_conteo_fuera_de_fecha(calendario)
            }), 400
        if session.get("rol") != "SuperAdmin":
            return jsonify({
                "ok": False,
                "mensaje": "Solo el SuperAdmin puede iniciar un conteo fuera de fecha"
            }), 403
        comentario = data.get("comentario")
        comentario = " ".join(comentario.split()) if isinstance(comentario, str) else ""
        if not (
            COMENTARIO_CONTEO_FORZADO_MINIMO
            <= len(comentario)
            <= COMENTARIO_CONTEO_FORZADO_MAXIMO
        ):
            return jsonify({
                "ok": False,
                "mensaje": (
                    "Explica por qué se adelanta el conteo (entre "
                    f"{COMENTARIO_CONTEO_FORZADO_MINIMO} y "
                    f"{COMENTARIO_CONTEO_FORZADO_MAXIMO} caracteres)"
                )
            }), 400
        forzado = True

    articulos = Inventario.query.filter(
        Inventario.archivado.isnot(True)
    ).order_by(Inventario.nombre).all()
    if not articulos:
        return jsonify({
            "ok": False,
            "mensaje": "No hay productos en el inventario para contar"
        }), 400

    anio, mes, quincena = calendario["quincena"]
    conteo = ConteoInventario(
        estado="borrador",
        fecha_inicio=ahora_negocio(),
        usuario_inicio_id=session["usuario_id"],
        anio=anio,
        mes=mes,
        quincena=quincena
    )
    try:
        db.session.add(conteo)
        db.session.flush()
        db.session.add_all([
            ConteoInventarioLinea(conteo_id=conteo.id, inventario_id=item.id)
            for item in articulos
        ])
        registrar_auditoria(
            "conteo_inventario",
            conteo.id,
            "iniciar",
            nuevos={
                "productos": len(articulos),
                "quincena": calendario["nombre"],
                **({"fuera_de_fecha": True} if forzado else {})
            },
            motivo=comentario or None
        )
        db.session.commit()
    except IntegrityError:
        # Otro administrador lo inició a la vez.
        db.session.rollback()
        abierto = conteo_en_borrador()
        return jsonify({
            "ok": False,
            "mensaje": "Ya hay un conteo en curso. Continúalo o cancélalo",
            "conteo_id": abierto.id if abierto else None
        }), 409

    return jsonify({
        "ok": True,
        "mensaje": "Conteo iniciado",
        "conteo_id": conteo.id,
        "url": url_for("contar_inventario", conteo_id=conteo.id)
    })


@app.route("/api/inventario/conteos/<int:conteo_id>")
def estado_conteo_inventario(conteo_id):
    """Cantidades guardadas (para sincronizar varios dispositivos)."""

    error = respuesta_inventario_no_autorizado()
    if error:
        return error
    conteo = db.session.get(ConteoInventario, conteo_id)
    if conteo is None:
        return jsonify({"ok": False, "mensaje": "El conteo no existe"}), 404
    lineas = ConteoInventarioLinea.query.filter_by(conteo_id=conteo.id).all()
    return jsonify({
        "ok": True,
        "estado": conteo.estado,
        "lineas": [
            {
                "id": linea.id,
                "cantidad_contada": linea.cantidad_contada,
                "precio_unitario": linea.precio_unitario_contado
            }
            for linea in lineas
        ],
        "progreso": progreso_conteo(conteo.id)
    })


@app.route(
    "/api/inventario/conteos/<int:conteo_id>/lineas/<int:linea_id>",
    methods=["PUT"]
)
def guardar_linea_conteo(conteo_id, linea_id):
    """Guarda (o borra, con null) la cantidad contada de un producto."""

    error = respuesta_inventario_no_autorizado()
    if error:
        return error

    linea = db.session.get(ConteoInventarioLinea, linea_id)
    if linea is None or linea.conteo_id != conteo_id:
        return jsonify({"ok": False, "mensaje": "La línea no existe"}), 404
    conteo = db.session.get(ConteoInventario, conteo_id)
    if conteo.estado != "borrador":
        return jsonify({
            "ok": False,
            "mensaje": "Este conteo ya no está en curso"
        }), 409

    data = obtener_json_dict()
    if data is None or not (
        "cantidad_contada" in data or "precio_unitario" in data
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Indica la cantidad contada"
        }), 400

    item = db.session.get(Inventario, linea.inventario_id)
    if "precio_unitario" in data:
        if not es_conteo_inicial(conteo) or (item.precio_unitario or 0) > 0:
            return jsonify({
                "ok": False,
                "mensaje": (
                    "El precio unitario sale de las compras; solo se indica "
                    "en el conteo inicial para artículos sin precio"
                )
            }), 400
        if data["precio_unitario"] in (None, ""):
            linea.precio_unitario_contado = None
        else:
            try:
                linea.precio_unitario_contado = leer_precio_unitario(
                    data["precio_unitario"]
                )
            except ValueError as exc:
                return jsonify({"ok": False, "mensaje": str(exc)}), 400

    valor = data.get("cantidad_contada")
    if "cantidad_contada" not in data:
        cantidad = linea.cantidad_contada
    elif valor is None or valor == "":
        cantidad = None
    else:
        try:
            cantidad = parsear_float(valor, "La cantidad contada", minimo=0)
        except ValueError as exc:
            return jsonify({"ok": False, "mensaje": str(exc)}), 400
        if not isfinite(cantidad) or cantidad > CANTIDAD_MAXIMA_CONTEO:
            return jsonify({
                "ok": False,
                "mensaje": "La cantidad contada no es válida"
            }), 400
        if es_unidad_entera(item.unidad) and cantidad != int(cantidad):
            return jsonify({
                "ok": False,
                "mensaje": f"{item.nombre} se cuenta en unidades enteras"
            }), 400
        cantidad = round(cantidad, 3)

    if "cantidad_contada" in data:
        linea.cantidad_contada = cantidad
        linea.fecha_conteo = ahora_negocio() if cantidad is not None else None
        linea.usuario_conteo_id = (
            session["usuario_id"] if cantidad is not None else None
        )
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo guardar la línea del conteo")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo guardar. Inténtalo de nuevo"
        }), 500

    return jsonify({
        "ok": True,
        "linea": {
            "id": linea.id,
            "cantidad_contada": linea.cantidad_contada,
            "precio_unitario": linea.precio_unitario_contado
        },
        "progreso": progreso_conteo(conteo_id)
    })


class ArticuloDuplicado(Exception):
    """Un artículo añadido en el conteo ya existe en el inventario."""


MOTIVO_CARGA_INICIAL = "Carga inicial"


def conteo_inicial_editable(conteo_id):
    """(conteo, None) si es un conteo inicial en borrador; si no,
    (None, respuesta de error)."""

    conteo = db.session.get(ConteoInventario, conteo_id)
    if conteo is None:
        return None, (jsonify({"ok": False, "mensaje": "El conteo no existe"}), 404)
    if conteo.estado != "borrador":
        return None, (jsonify({
            "ok": False,
            "mensaje": "Este conteo ya no está en curso"
        }), 409)
    if not es_conteo_inicial(conteo):
        return None, (jsonify({
            "ok": False,
            "mensaje": (
                "Solo en el conteo inicial se añaden artículos; los nuevos "
                "entran registrando su compra"
            )
        }), 400)
    return conteo, None


@app.route(
    "/api/inventario/conteos/<int:conteo_id>/articulos",
    methods=["POST"]
)
def anadir_articulo_conteo(conteo_id):
    """Conteo inicial: artículo que ya estaba en bodega (se crea al
    aplicar). Mismas reglas de nombre que en las compras."""

    error = respuesta_inventario_no_autorizado()
    if error:
        return error
    conteo, error = conteo_inicial_editable(conteo_id)
    if error:
        return error

    data = obtener_json_dict()
    if data is None:
        return jsonify({"ok": False, "mensaje": "Los datos no son válidos"}), 400
    nombre = data.get("nombre")
    unidad = data.get("unidad")
    nombre = " ".join(nombre.split()) if isinstance(nombre, str) else ""
    unidad = unidad.strip() if isinstance(unidad, str) else ""
    categoria = normalizar_categoria_inventario(data.get("categoria"))
    if not nombre or len(nombre) > 100:
        return jsonify({
            "ok": False,
            "mensaje": "Escribe el nombre del artículo (hasta 100 caracteres)"
        }), 400
    if not unidad or len(unidad) > 20:
        return jsonify({
            "ok": False,
            "mensaje": "Escribe la unidad (hasta 20 caracteres)"
        }), 400
    if categoria is None or not str(data.get("categoria") or "").strip():
        return jsonify({
            "ok": False,
            "mensaje": "Escribe una categoría de hasta 50 caracteres"
        }), 400
    try:
        cantidad = parsear_float(data.get("cantidad"), "La cantidad", minimo=0)
        precio = leer_precio_unitario(data.get("precio_unitario"))
    except ValueError as exc:
        return jsonify({"ok": False, "mensaje": str(exc)}), 400
    if not isfinite(cantidad) or cantidad <= 0 or cantidad > CANTIDAD_MAXIMA_CONTEO:
        return jsonify({
            "ok": False,
            "mensaje": "La cantidad debe ser mayor que cero"
        }), 400
    if es_unidad_entera(unidad) and cantidad != int(cantidad):
        return jsonify({
            "ok": False,
            "mensaje": f"{nombre} se cuenta en unidades enteras"
        }), 400
    if Inventario.query.filter(
        func.lower(Inventario.nombre) == nombre.lower()
    ).first():
        return jsonify({
            "ok": False,
            "mensaje": (
                f"«{nombre}» ya existe en el inventario: cuéntalo en su línea"
            )
        }), 400
    if ConteoInventarioArticulo.query.filter(
        ConteoInventarioArticulo.conteo_id == conteo.id,
        func.lower(ConteoInventarioArticulo.nombre) == nombre.lower()
    ).first():
        return jsonify({
            "ok": False,
            "mensaje": f"«{nombre}» ya está añadido en este conteo"
        }), 400

    articulo = ConteoInventarioArticulo(
        conteo_id=conteo.id,
        nombre=nombre,
        categoria=categoria,
        unidad=unidad,
        cantidad=round(cantidad, 3),
        precio_unitario=precio,
        usuario_id=session["usuario_id"],
        fecha=ahora_negocio()
    )
    db.session.add(articulo)
    db.session.commit()
    return jsonify({
        "ok": True,
        "mensaje": f"«{nombre}» añadido al conteo",
        "articulo": {
            "id": articulo.id,
            "nombre": articulo.nombre,
            "categoria": articulo.categoria,
            "unidad": articulo.unidad,
            "cantidad": articulo.cantidad,
            "precio_unitario": articulo.precio_unitario
        }
    })


@app.route(
    "/api/inventario/conteos/<int:conteo_id>/articulos/<int:articulo_id>",
    methods=["DELETE"]
)
def quitar_articulo_conteo(conteo_id, articulo_id):

    error = respuesta_inventario_no_autorizado()
    if error:
        return error
    conteo, error = conteo_inicial_editable(conteo_id)
    if error:
        return error
    articulo = db.session.get(ConteoInventarioArticulo, articulo_id)
    if articulo is None or articulo.conteo_id != conteo.id:
        return jsonify({"ok": False, "mensaje": "El artículo no existe"}), 404
    db.session.delete(articulo)
    db.session.commit()
    return jsonify({"ok": True, "mensaje": "Artículo quitado del conteo"})


@app.route(
    "/api/inventario/conteos/<int:conteo_id>/aplicar",
    methods=["POST"]
)
def aplicar_conteo_inventario(conteo_id):
    """Ajusta el stock de las líneas contadas con diferencia y guarda los
    totales del periodo. Todo en una transacción."""

    error = respuesta_inventario_no_autorizado()
    if error:
        return error

    conteo = db.session.get(ConteoInventario, conteo_id)
    if conteo is None:
        return jsonify({"ok": False, "mensaje": "El conteo no existe"}), 404

    if conteo.estado != "borrador":
        return jsonify({
            "ok": False,
            "mensaje": "Este conteo ya se aplicó o se canceló"
        }), 409

    data = obtener_json_dict() or {}
    comentario = data.get("comentario")
    comentario = comentario.strip()[:500] if isinstance(comentario, str) else ""

    inicial = es_conteo_inicial(conteo)
    anadidos = articulos_anadidos(conteo.id) if inicial else []
    if not progreso_conteo(conteo.id)["contados"] and not anadidos:
        return jsonify({
            "ok": False,
            "mensaje": "Cuenta al menos un producto antes de aplicar"
        }), 400
    if data.get("compras_comprobadas") is not True:
        return jsonify({"ok": False, "mensaje": MENSAJE_CASILLA_COMPRAS}), 400

    # Quincena: el inicial, la que está en curso al aplicarlo; los demás,
    # la pendiente más antigua (la misma con la que se inició).
    anio, mes, quincena = calendario_conteo()["quincena"]
    if inicial:
        pendientes = precios_pendientes(conteo.id)
        if pendientes:
            return jsonify({
                "ok": False,
                "mensaje": (
                    "Falta el precio por unidad de: " + ", ".join(pendientes)
                )
            }), 400

    ahora = ahora_negocio()
    try:
        if not cambiar_estado_borrador(conteo.id, {
            "estado": "aplicado",
            "fecha_aplicacion": ahora,
            "usuario_aplicacion_id": session["usuario_id"],
            "comentario": comentario or None,
            "inicial": inicial,
            "anio": anio,
            "mes": mes,
            "quincena": quincena
        }):
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": "Este conteo ya se aplicó o se canceló"
            }), 409
        db.session.refresh(conteo)

        anterior = ultimo_conteo_aplicado(excluir_id=conteo.id)
        desde = (
            anterior.fecha_aplicacion if anterior
            else inicio_de_los_registros()
        )

        comentario_ajuste = (
            f"Conteo inicial #{conteo.id}" if inicial else f"Conteo #{conteo.id}"
        )
        ajustes = 0
        for linea, item in lineas_conteo(conteo.id):
            if linea.cantidad_contada is None:
                continue
            diferencia = linea.cantidad_contada - item.stock
            if abs(diferencia) <= TOLERANCIA_DIFERENCIA:
                diferencia = 0.0
            precio_anterior = item.precio_unitario
            # Conteo inicial: precio de los artículos que no tenían.
            precio_nuevo = (
                linea.precio_unitario_contado
                if (
                    inicial
                    and (precio_anterior or 0) <= 0
                    and (linea.precio_unitario_contado or 0) > 0
                )
                else precio_anterior
            )
            linea.stock_sistema = item.stock
            linea.precio_unitario = precio_nuevo
            linea.diferencia = diferencia
            if diferencia or precio_nuevo != precio_anterior:
                anteriores = snapshot_modelo(
                    item, ("nombre", "stock", "precio_unitario")
                )
                db.session.add(AjusteInventario(
                    fecha=ahora,
                    inventario_id=item.id,
                    producto=item.nombre,
                    stock_anterior=item.stock,
                    stock_nuevo=linea.cantidad_contada,
                    precio_unitario_anterior=precio_anterior,
                    precio_unitario_nuevo=precio_nuevo,
                    variacion=diferencia,
                    unidad=item.unidad,
                    motivo=comentario_ajuste,
                    tipo_motivo="conteo_fisico",
                    usuario_id=session["usuario_id"]
                ))
                item.stock = linea.cantidad_contada
                item.precio_unitario = precio_nuevo
                if inicial:
                    registrar_auditoria(
                        "inventario",
                        item.id,
                        "ajustar",
                        anteriores=anteriores,
                        nuevos=snapshot_modelo(
                            item, ("nombre", "stock", "precio_unitario")
                        ),
                        motivo=MOTIVO_CARGA_INICIAL
                    )
                ajustes += 1

        # Conteo inicial: artículos que ya estaban en bodega.
        for anadido in anadidos:
            if Inventario.query.filter(
                func.lower(Inventario.nombre) == anadido.nombre.lower()
            ).first():
                raise ArticuloDuplicado(anadido.nombre)
            item = Inventario(
                nombre=anadido.nombre,
                categoria=anadido.categoria,
                unidad=anadido.unidad,
                stock=anadido.cantidad,
                precio_unitario=anadido.precio_unitario,
                precio_compra=anadido.cantidad * anadido.precio_unitario
            )
            db.session.add(item)
            db.session.flush()
            anadido.inventario_id = item.id
            db.session.add(AjusteInventario(
                fecha=ahora,
                inventario_id=item.id,
                producto=item.nombre,
                stock_anterior=0,
                stock_nuevo=item.stock,
                precio_unitario_anterior=None,
                precio_unitario_nuevo=item.precio_unitario,
                variacion=item.stock,
                unidad=item.unidad,
                motivo=comentario_ajuste,
                tipo_motivo="conteo_fisico",
                usuario_id=session["usuario_id"]
            ))
            registrar_auditoria(
                "inventario",
                item.id,
                "crear",
                nuevos=snapshot_modelo(
                    item,
                    ("nombre", "categoria", "unidad", "stock", "precio_unitario")
                ),
                motivo=MOTIVO_CARGA_INICIAL
            )
            ajustes += 1
        db.session.flush()

        valor_final = valor_inventario_actual()
        compras = compras_del_periodo(desde, ahora)
        ventas = ventas_del_periodo(desde, ahora)
        conteo.periodo_desde = desde
        conteo.periodo_hasta = ahora
        conteo.compras_periodo = compras
        conteo.ajustes_periodo = ajustes_del_periodo(desde, ahora)["total"]
        conteo.valor_final = valor_final
        conteo.ventas_periodo = ventas
        if anterior is not None and anterior.valor_final is not None:
            valor_inicial = decimal_fondo(anterior.valor_final)
            consumo = valor_inicial + compras - valor_final
            conteo.valor_inicial = valor_inicial
            conteo.consumo = consumo
            conteo.porcentaje_consumo = (
                (consumo / ventas * 100).quantize(CENTAVOS, ROUND_HALF_UP)
                if ventas > 0 else None
            )

        registrar_auditoria(
            "conteo_inventario",
            conteo.id,
            "aplicar",
            nuevos={
                "inicial": inicial,
                "quincena": nombre_quincena(anio, mes, quincena),
                "compras_comprobadas": True,
                "articulos_anadidos": len(anadidos),
                "ajustes": ajustes,
                "valor_inicial": (
                    float(conteo.valor_inicial)
                    if conteo.valor_inicial is not None else None
                ),
                "compras_periodo": float(compras),
                "valor_final": float(valor_final),
                "consumo": (
                    float(conteo.consumo)
                    if conteo.consumo is not None else None
                ),
                "ventas_periodo": float(ventas)
            },
            motivo=(MOTIVO_CARGA_INICIAL if inicial else comentario or None)
        )
        db.session.commit()
    except ArticuloDuplicado as exc:
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": (
                f"«{exc}» ya existe en el inventario: quítalo de los "
                "artículos añadidos y cuéntalo en su línea"
            )
        }), 409
    except IntegrityError:
        # Índice único: ya hay un conteo aplicado de esa quincena.
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": (
                "Ya hay un conteo aplicado de la "
                f"{nombre_quincena(anio, mes, quincena)}"
            )
        }), 409
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo aplicar el conteo")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo aplicar el conteo. Inténtalo de nuevo"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": f"Conteo aplicado: {ajustes} ajuste(s) de stock",
        "ajustes": ajustes,
        "url": url_for("detalle_conteo_inventario", conteo_id=conteo.id)
    })


@app.route(
    "/api/inventario/conteos/<int:conteo_id>/cancelar",
    methods=["POST"]
)
def cancelar_conteo_inventario(conteo_id):

    error = respuesta_inventario_no_autorizado()
    if error:
        return error
    if db.session.get(ConteoInventario, conteo_id) is None:
        return jsonify({"ok": False, "mensaje": "El conteo no existe"}), 404
    try:
        if not cambiar_estado_borrador(conteo_id, {"estado": "cancelado"}):
            db.session.rollback()
            return jsonify({
                "ok": False,
                "mensaje": "Este conteo ya se aplicó o se canceló"
            }), 409
        registrar_auditoria("conteo_inventario", conteo_id, "cancelar")
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo cancelar el conteo")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo cancelar el conteo"
        }), 500
    return jsonify({"ok": True, "mensaje": "Conteo cancelado"})


@app.route("/inventario/conteo")
def conteo_actual_inventario():
    """Atajo: el conteo en curso, o la lista de conteos."""

    error = redireccion_inventario_no_autorizado()
    if error:
        return error
    abierto = conteo_en_borrador()
    if abierto:
        return redirect(url_for("contar_inventario", conteo_id=abierto.id))
    return redirect(url_for("historial_inventario", vista="conteos"))


@app.route("/inventario/conteos/<int:conteo_id>/contar")
def contar_inventario(conteo_id):

    error = redireccion_inventario_no_autorizado()
    if error:
        return error
    conteo = db.session.get(ConteoInventario, conteo_id)
    if conteo is None:
        return redirect(url_for("historial_inventario", vista="conteos"))
    if conteo.estado != "borrador":
        return redirect(url_for("detalle_conteo_inventario", conteo_id=conteo.id))

    inicial = es_conteo_inicial(conteo)
    grupos = {}
    for linea, item in lineas_conteo(conteo.id):
        grupos.setdefault(item.categoria or "Otros", []).append({
            "linea": linea,
            "item": item,
            "entera": es_unidad_entera(item.unidad),
            # Conteo inicial: los que no tienen precio lo piden aquí.
            "pide_precio": inicial and (item.precio_unitario or 0) <= 0
        })
    return render_template(
        "conteo_inventario.html",
        conteo=conteo,
        inicial=inicial,
        nombre_conteo=nombre_conteo(conteo),
        quincena=nombre_quincena_conteo(conteo),
        articulos=articulos_anadidos(conteo.id) if inicial else [],
        categorias=obtener_categorias_inventario(),
        grupos=grupos,
        progreso=progreso_conteo(conteo.id),
        iniciado_por=nombre_usuario(conteo.usuario_inicio_id)
    )


@app.route("/inventario/conteos/<int:conteo_id>/revisar")
def revisar_conteo_inventario(conteo_id):

    error = redireccion_inventario_no_autorizado()
    if error:
        return error
    conteo = db.session.get(ConteoInventario, conteo_id)
    if conteo is None:
        return redirect(url_for("historial_inventario", vista="conteos"))
    if conteo.estado != "borrador":
        return redirect(url_for("detalle_conteo_inventario", conteo_id=conteo.id))
    return render_template(
        "conteo_revisar.html",
        conteo=conteo,
        nombre_conteo=nombre_conteo(conteo),
        quincena=nombre_quincena_conteo(conteo),
        revision=revision_conteo(conteo)
    )


@app.route("/inventario/conteos/<int:conteo_id>")
def detalle_conteo_inventario(conteo_id):

    error = redireccion_inventario_no_autorizado()
    if error:
        return error
    conteo = db.session.get(ConteoInventario, conteo_id)
    if conteo is None:
        return redirect(url_for("historial_inventario", vista="conteos"))
    if conteo.estado == "borrador":
        return redirect(url_for("contar_inventario", conteo_id=conteo.id))

    diferencias = []
    sin_contar = []
    contados = 0
    for linea, item in lineas_conteo(conteo.id):
        if linea.cantidad_contada is None:
            sin_contar.append(item)
            continue
        contados += 1
        if linea.diferencia:
            diferencias.append({
                "item": item,
                "stock_sistema": linea.stock_sistema,
                "contado": linea.cantidad_contada,
                "diferencia": linea.diferencia,
                "valor": decimal_fondo(
                    Decimal(str(linea.diferencia)) *
                    Decimal(str(linea.precio_unitario or 0))
                )
            })
    diferencias.sort(key=lambda d: (-abs(d["valor"]), -abs(d["diferencia"])))
    return render_template(
        "conteo_detalle.html",
        conteo=conteo,
        nombre_conteo=nombre_conteo(conteo),
        quincena=nombre_quincena_conteo(conteo),
        articulos=articulos_anadidos(conteo.id) if conteo.inicial else [],
        resumen=resumen_periodo_conteo(conteo),
        diferencias=diferencias,
        sin_contar=sin_contar,
        contados=contados,
        aplicado_por=nombre_usuario(conteo.usuario_aplicacion_id)
    )


def compra_anulable(documento, ultimo_conteo=None, consultar=True):
    """(anulable, motivo si no). Solo compras vigentes del periodo abierto
    (posteriores a la aplicación del último conteo)."""

    if documento.estado == "anulada":
        return False, "Esta compra ya está anulada"
    if consultar:
        ultimo_conteo = ultimo_conteo_aplicado()
    if (
        ultimo_conteo is not None
        and documento.fecha <= ultimo_conteo.fecha_aplicacion
    ):
        return False, MENSAJE_PERIODO_CERRADO
    return True, None


def articulo_de_linea(compra):
    """El artículo al que sumó la línea (por id; las antiguas, por nombre)."""

    if compra.inventario_id is not None:
        item = db.session.get(Inventario, compra.inventario_id)
        if item is not None:
            return item
    return Inventario.query.filter(
        func.lower(Inventario.nombre) == (compra.producto or "").lower()
    ).first()


def deshacer_linea_compra(compra):
    """Resta la cantidad comprada y deshace el costo promedio ponderado.

    Precio = (stock × precio − total de la línea) / (stock − cantidad). Si
    el stock resultante es ≤ 0 o el precio sale ≤ 0, se restaura el precio
    que tenía el artículo justo antes de la compra (guardado en la línea).
    Devuelve el detalle para la auditoría y un aviso si el stock no llegaba.
    """

    item = articulo_de_linea(compra)
    if item is None:
        return {
            "producto": compra.producto,
            "aviso": (
                f"«{compra.producto}» ya no existe en el inventario: "
                "no se cambió ningún stock"
            )
        }

    stock = item.stock or 0
    precio = item.precio_unitario or 0
    cantidad = compra.cantidad
    restante = stock - cantidad
    aviso = None
    if restante < -TOLERANCIA_DIFERENCIA:
        aviso = (
            f"{item.nombre}: solo quedaban {formato_cantidad(stock)} "
            f"{item.unidad} de los {formato_cantidad(cantidad)} comprados; "
            "el stock queda en 0"
        )

    precio_nuevo = None
    metodo = "promedio"
    if restante > TOLERANCIA_DIFERENCIA:
        calculado = (stock * precio - compra.precio) / restante
        if calculado > 0:
            precio_nuevo = calculado
    if precio_nuevo is None:
        metodo = "anterior"
        precio_nuevo = (
            compra.precio_unitario_anterior
            if compra.precio_unitario_anterior is not None
            else precio
        )
        if compra.precio_unitario_anterior is None:
            metodo = "sin_cambio"

    detalle = {
        "producto": item.nombre,
        "stock_anterior": stock,
        "stock_nuevo": max(0.0, restante),
        "precio_unitario_anterior": round(precio, 2),
        "precio_unitario_nuevo": round(precio_nuevo, 2),
        "precio_restaurado": metodo
    }
    item.stock = max(0.0, restante)
    item.precio_unitario = precio_nuevo
    if aviso:
        detalle["aviso"] = aviso
    return detalle


def formato_cantidad(valor):
    valor = float(valor or 0)
    if valor == int(valor):
        return f"{int(valor):,}".replace(",", ".")
    return f"{valor:.3f}".rstrip("0").rstrip(".").replace(".", ",")


@app.route("/api/compras/<int:documento_id>/anular", methods=["POST"])
def anular_compra(documento_id):
    """Anula una compra del periodo abierto (solo SuperAdmin).

    No borra nada: el documento queda "anulada" con quién, cuándo y por
    qué; sus comprobantes se conservan. El dinero vuelve al Fondo (las
    compras anuladas dejan de sumar), y el stock y el precio unitario de
    cada artículo se deshacen. Todo en una transacción.
    """

    if "usuario_id" not in session:
        return jsonify({"ok": False, "mensaje": "Sesión no iniciada"}), 401
    if session.get("rol") != "SuperAdmin":
        return jsonify({"ok": False, "mensaje": "No autorizado"}), 403

    documento = db.session.get(CompraDocumento, documento_id)
    if documento is None:
        return jsonify({"ok": False, "mensaje": "La compra no existe"}), 404

    data = obtener_json_dict() or {}
    motivo = data.get("motivo")
    motivo = " ".join(motivo.split()) if isinstance(motivo, str) else ""
    if not (
        MOTIVO_ANULACION_MINIMO <= len(motivo) <= MOTIVO_ANULACION_MAXIMO
    ):
        return jsonify({
            "ok": False,
            "mensaje": (
                "Escribe el motivo de la anulación (entre "
                f"{MOTIVO_ANULACION_MINIMO} y {MOTIVO_ANULACION_MAXIMO} "
                "caracteres)"
            )
        }), 400

    try:
        bloquear_operacion_fondo()
        db.session.refresh(documento)
        anulable, mensaje = compra_anulable(documento)
        if not anulable:
            db.session.rollback()
            return jsonify({"ok": False, "mensaje": mensaje}), 400

        lineas = Compra.query.filter_by(
            compra_documento_id=documento.id
        ).order_by(Compra.id).all()
        detalles = [deshacer_linea_compra(linea) for linea in lineas]
        avisos = [d["aviso"] for d in detalles if d.get("aviso")]

        documento.estado = "anulada"
        documento.fecha_anulacion = ahora_negocio()
        documento.anulada_por_id = session["usuario_id"]
        documento.motivo_anulacion = motivo
        registrar_auditoria(
            "compra",
            documento.id,
            "anular",
            anteriores={"estado": "vigente"},
            nuevos={
                "estado": "anulada",
                "total": float(documento.total),
                "metodo_pago": documento.metodo_pago,
                "lineas": detalles
            },
            motivo=motivo
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo anular la compra")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo anular la compra. Inténtalo de nuevo"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": (
            f"Se devolvieron {formato_dinero(decimal_fondo(documento.total))} "
            f"a {documento.metodo_pago} y se descontó el stock"
        ),
        "avisos": avisos
    })


CONTEOS_POR_PAGINA = 10


def historial_conteos_vista():
    """Historial de inventario, pestaña Conteos: los conteos aplicados."""

    pagina = max(1, request.args.get("pagina", default=1, type=int))
    consulta = ConteoInventario.query.filter_by(estado="aplicado")
    total_registros = consulta.count()
    total_paginas = max(
        1, (total_registros + CONTEOS_POR_PAGINA - 1) // CONTEOS_POR_PAGINA
    )
    pagina = min(pagina, total_paginas)
    conteos = consulta.order_by(
        ConteoInventario.fecha_aplicacion.desc(),
        ConteoInventario.id.desc()
    ).offset(
        (pagina - 1) * CONTEOS_POR_PAGINA
    ).limit(CONTEOS_POR_PAGINA).all()

    return render_template(
        "inventario_historial.html",
        vista="conteos",
        conteos=[
            {"conteo": conteo, "resumen": resumen_periodo_conteo(conteo)}
            for conteo in conteos
        ],
        estado_conteos=estado_conteos_inventario(),
        pagina_actual=pagina,
        total_paginas=total_paginas,
        total_registros=total_registros,
        categoria_actual="",
        movimiento_actual=""
    )


COMPRAS_POR_PAGINA = 10


def configuracion_formulario_compra():
    """Datos del formulario "Nueva compra" (se pasan al JavaScript)."""

    proveedores = [
        proveedor for (proveedor,) in db.session.query(
            CompraDocumento.proveedor
        ).filter(
            CompraDocumento.proveedor.isnot(None)
        ).group_by(
            CompraDocumento.proveedor
        ).order_by(
            func.max(CompraDocumento.fecha).desc()
        ).limit(50)
    ]
    # La fecha no puede ser anterior al último conteo aplicado.
    ultimo = ultimo_conteo_aplicado()
    # Conteo en borrador: artículos ya contados (aviso en el formulario).
    borrador = conteo_en_borrador()
    contados = [
        inventario_id for (inventario_id,) in db.session.query(
            ConteoInventarioLinea.inventario_id
        ).filter(
            ConteoInventarioLinea.conteo_id == borrador.id,
            ConteoInventarioLinea.cantidad_contada.isnot(None)
        )
    ] if borrador else []
    return {
        "fecha_minima": (
            ultimo.fecha_aplicacion.date().isoformat()
            if ultimo and ultimo.fecha_aplicacion else None
        ),
        "contados_en_conteo": contados,
        "obligatorio_desde": COMPROBANTE_OBLIGATORIO_DESDE,
        "maximo_comprobantes": MAXIMO_COMPROBANTES,
        "maximo_pdf": TAMANO_MAXIMO_PDF,
        "maximo_total": TAMANO_MAXIMO_TOTAL,
        "maximo_lineas": MAXIMO_LINEAS_COMPRA,
        "variacion_aviso": VARIACION_PRECIO_AVISO,
        "hoy": hoy_negocio().isoformat(),
        "proveedores": proveedores,
        "productos": [
            {
                "id": item.id,
                "nombre": item.nombre,
                "unidad": item.unidad,
                "categoria": item.categoria,
                "precio_unitario": round(item.precio_unitario or 0, 2)
            }
            for item in Inventario.query.filter(
                Inventario.archivado.isnot(True)
            ).order_by(Inventario.nombre)
        ]
    }


def historial_compras_vista():
    """Historial de inventario, pestaña Compras: una entrada por compra.

    Las compras con documento salen agrupadas; las antiguas (sin documento)
    como compras de una línea sin comprobante.
    """

    pagina = max(1, request.args.get("pagina", default=1, type=int))

    documentos = db.session.query(
        CompraDocumento.id.label("id"),
        CompraDocumento.fecha.label("fecha"),
        literal("documento").label("clase")
    )
    sueltas = db.session.query(
        Compra.id.label("id"),
        Compra.fecha.label("fecha"),
        literal("suelta").label("clase")
    ).filter(Compra.compra_documento_id.is_(None))
    compras = union_all(documentos, sueltas).subquery()

    total_registros = db.session.query(func.count()).select_from(
        compras
    ).scalar()
    total_paginas = max(
        1,
        (total_registros + COMPRAS_POR_PAGINA - 1) // COMPRAS_POR_PAGINA
    )
    pagina = min(pagina, total_paginas)
    filas = db.session.query(compras).order_by(
        compras.c.fecha.desc(),
        compras.c.id.desc()
    ).offset(
        (pagina - 1) * COMPRAS_POR_PAGINA
    ).limit(COMPRAS_POR_PAGINA).all()

    ids_documento = [f.id for f in filas if f.clase == "documento"]
    ids_suelta = [f.id for f in filas if f.clase == "suelta"]
    documentos = {
        d.id: d for d in CompraDocumento.query.filter(
            CompraDocumento.id.in_(ids_documento)
        ).all()
    } if ids_documento else {}
    lineas = defaultdict(list)
    if ids_documento:
        for linea in Compra.query.filter(
            Compra.compra_documento_id.in_(ids_documento)
        ).order_by(Compra.id):
            lineas[linea.compra_documento_id].append(linea)
    comprobantes = dict(db.session.query(
        CompraComprobante.compra_documento_id,
        func.count(CompraComprobante.id)
    ).filter(
        CompraComprobante.compra_documento_id.in_(ids_documento)
    ).group_by(
        CompraComprobante.compra_documento_id
    ).all()) if ids_documento else {}
    sueltas = {
        c.id: c for c in Compra.query.filter(Compra.id.in_(ids_suelta))
    } if ids_suelta else {}
    ultimo_conteo = ultimo_conteo_aplicado()

    ids_usuario = {
        d.usuario_id for d in documentos.values()
    } | {
        d.anulada_por_id for d in documentos.values() if d.anulada_por_id
    } | {
        c.usuario_id for c in sueltas.values() if c.usuario_id
    }
    usuarios = {
        u.id: u.usuario
        for u in Usuario.query.filter(Usuario.id.in_(ids_usuario)).all()
    } if ids_usuario else {}

    def linea_json(compra):
        return {
            "producto": compra.producto,
            "cantidad": compra.cantidad,
            "unidad": compra.unidad,
            "precio": compra.precio,
            "unitario": (
                compra.precio / compra.cantidad if compra.cantidad else 0
            )
        }

    resultado = []
    for fila in filas:
        if fila.clase == "documento":
            documento = documentos[fila.id]
            resultado.append({
                "clave": f"d{documento.id}",
                "documento_id": documento.id,
                "fecha": documento.fecha,
                "proveedor": documento.proveedor,
                "numero_factura": documento.numero_factura,
                "metodo_pago": documento.metodo_pago,
                "total": float(documento.total),
                "observaciones": documento.observaciones,
                "usuario": usuarios.get(documento.usuario_id, "Sin usuario"),
                "lineas": [linea_json(c) for c in lineas[documento.id]],
                "comprobantes": comprobantes.get(documento.id, 0),
                "anulada": documento.estado == "anulada",
                "motivo_anulacion": documento.motivo_anulacion,
                "fecha_anulacion": documento.fecha_anulacion,
                "anulada_por": usuarios.get(documento.anulada_por_id),
                "anulable": compra_anulable(
                    documento, ultimo_conteo, consultar=False
                )
            })
        else:
            compra = sueltas[fila.id]
            resultado.append({
                "clave": f"c{compra.id}",
                "documento_id": None,
                "fecha": compra.fecha,
                "proveedor": None,
                "numero_factura": None,
                "metodo_pago": compra.metodo_pago,
                "total": compra.precio,
                "observaciones": None,
                "usuario": usuarios.get(compra.usuario_id, "Sin usuario"),
                "lineas": [linea_json(compra)],
                "comprobantes": 0,
                "anulada": False,
                "anulable": (False, None)
            })

    return render_template(
        "inventario_historial.html",
        vista="compras",
        compras=resultado,
        motivo_anulacion_minimo=MOTIVO_ANULACION_MINIMO,
        motivo_anulacion_maximo=MOTIVO_ANULACION_MAXIMO,
        pagina_actual=pagina,
        total_paginas=total_paginas,
        total_registros=total_registros,
        categoria_actual="",
        movimiento_actual=""
    )


@app.route("/fondo")
def pantalla_fondo():

    if "usuario_id" not in session:

        return redirect(
            "/login"
        )

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return redirect(
            "/dashboard"
        )

    return render_template(
        "fondo.html"
    )

@app.route("/api/fondo/resumen")
def resumen_fondo():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    try:
        (
            periodo,
            fecha_inicio,
            fecha_fin,
            desde,
            hasta_exclusivo
        ) = obtener_rango_fondo(request.args)
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    saldos_actuales = componentes_fondo()
    if periodo == "historico":
        movimientos_periodo = saldos_actuales
        saldos_al_cierre = saldos_actuales
    else:
        movimientos_periodo = componentes_fondo(
            desde,
            hasta_exclusivo
        )
        saldos_al_cierre = (
            saldos_actuales
            if fecha_fin == hoy_negocio()
            else componentes_fondo(hasta_exclusivo=hasta_exclusivo)
        )

    return jsonify({
        "ok": True,
        "periodo": periodo,
        "desde": fecha_inicio.isoformat() if fecha_inicio else None,
        "hasta": fecha_fin.isoformat() if fecha_fin else None,
        "ventas_historicas": valor_json_fondo(saldos_actuales["ventas"]),
        "ventas_efectivo_historicas": valor_json_fondo(
            saldos_actuales["ventas_efectivo"]
        ),
        "ventas_banco_historicas": valor_json_fondo(
            saldos_actuales["ventas_banco"]
        ),
        "ventas_sin_clasificar_historicas": valor_json_fondo(
            saldos_actuales["ventas_sin_clasificar"]
        ),
        "salidas_historicas": valor_json_fondo(saldos_actuales["salidas"]),
        "entradas_historicas": valor_json_fondo(saldos_actuales["entradas"]),
        "saldo_historico": valor_json_fondo(saldos_actuales["total"]),
        "ventas_periodo": valor_json_fondo(movimientos_periodo["ventas"]),
        "ventas_sin_clasificar_periodo": valor_json_fondo(
            movimientos_periodo["ventas_sin_clasificar"]
        ),
        "salidas_periodo": valor_json_fondo(movimientos_periodo["salidas"]),
        "entradas_periodo": valor_json_fondo(movimientos_periodo["entradas"]),
        "saldo_periodo": valor_json_fondo(
            movimientos_periodo["ventas"] +
            movimientos_periodo["entradas"] -
            movimientos_periodo["salidas"]
        ),
        "efectivo_periodo": valor_json_fondo(saldos_al_cierre["efectivo"]),
        "banco_periodo": valor_json_fondo(saldos_al_cierre["banco"]),
        "saldo_fin_periodo": valor_json_fondo(saldos_al_cierre["total"]),
        "efectivo_actual": valor_json_fondo(saldos_actuales["efectivo"]),
        "banco_actual": valor_json_fondo(saldos_actuales["banco"]),
        "saldo_actual": valor_json_fondo(saldos_actuales["total"]),
        "movimiento_efectivo_periodo": valor_json_fondo(
            movimientos_periodo["efectivo"]
        ),
        "movimiento_banco_periodo": valor_json_fondo(
            movimientos_periodo["banco"]
        )
    })

@app.route(
    "/api/fondo/movimientos",
    methods=["POST"]
)
def registrar_movimiento_fondo():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    data = obtener_json_dict()
    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de la salida no son válidos"
        }), 400

    concepto = str(
        data.get(
            "concepto",
            ""
        )
    ).strip()

    categoria = str(
        data.get(
            "categoria",
            ""
        )
    ).strip()

    origen_fondo = str(data.get("origen_fondo", "")).strip()
    if origen_fondo not in UBICACIONES_FONDO:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona Efectivo o Banco como origen de la salida"
        }), 400

    try:
        valor = parsear_decimal_fondo(
            data.get("valor"),
            "El valor",
            minimo=CENTAVOS
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    if not concepto:

        return jsonify({
            "ok": False,
            "mensaje": "Escribe el concepto de la salida"
        }), 400
    if len(concepto) > 200:
        return jsonify({
            "ok": False,
            "mensaje": "El concepto no puede superar 200 caracteres"
        }), 400

    if categoria not in CATEGORIAS_FONDO:

        return jsonify({
            "ok": False,
            "mensaje": "Selecciona una categoría válida"
        }), 400

    bloquear_operacion_fondo()
    saldo_actual = componentes_fondo()
    saldo_origen = saldo_actual[origen_fondo.lower()]
    if valor > saldo_origen:
        mensaje = (
            "Esta salida supera el efectivo disponible."
            if origen_fondo == "Efectivo"
            else "Esta salida supera el saldo disponible en banco."
        )
        return jsonify({
            "ok": False,
            "mensaje": mensaje
        }), 400

    movimiento = MovimientoFondo(
        concepto=concepto,
        categoria=categoria,
        valor=float(valor),
        origen_fondo=origen_fondo,
        usuario_id=session["usuario_id"]
    )

    db.session.add(movimiento)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo registrar la salida del Fondo")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo registrar la salida. Inténtalo nuevamente."
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Salida registrada correctamente"
    })

@app.route(
    "/api/fondo/entradas",
    methods=["POST"]
)
@roles_required("SuperAdmin", "Administrador")
def registrar_entrada_fondo():

    data = obtener_json_dict()
    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de la entrada no son válidos"
        }), 400

    concepto = str(data.get("concepto", "")).strip()
    categoria = str(data.get("categoria", "")).strip()
    destino_fondo = str(data.get("destino_fondo", "")).strip()

    if destino_fondo not in UBICACIONES_FONDO:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona Efectivo o Banco como destino de la entrada"
        }), 400

    try:
        valor = parsear_decimal_fondo(
            data.get("valor"),
            "El valor",
            minimo=CENTAVOS
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    if not concepto:
        return jsonify({
            "ok": False,
            "mensaje": "Escribe el concepto de la entrada"
        }), 400
    if len(concepto) > 200:
        return jsonify({
            "ok": False,
            "mensaje": "El concepto no puede superar 200 caracteres"
        }), 400

    if categoria not in CATEGORIAS_ENTRADA_FONDO:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona una categoría válida"
        }), 400

    bloquear_operacion_fondo()
    db.session.add(EntradaFondo(
        concepto=concepto,
        categoria=categoria,
        valor=float(valor),
        destino_fondo=destino_fondo,
        usuario_id=session["usuario_id"]
    ))
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo registrar la entrada del Fondo")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo registrar la entrada. Inténtalo nuevamente."
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Entrada registrada correctamente"
    })


@app.route("/api/fondo/movimientos")
def listar_movimientos_fondo():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in [
        "SuperAdmin",
        "Administrador"
    ]:

        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    try:
        (
            periodo,
            fecha_inicio,
            fecha_fin,
            desde,
            hasta_exclusivo
        ) = obtener_rango_fondo(request.args)
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    pagina = max(1, request.args.get("pagina", default=1, type=int))
    categoria = request.args.get("categoria", default="", type=str).strip()
    tipo = request.args.get("tipo", default="", type=str).strip()
    ubicacion = request.args.get(
        "ubicacion",
        default="",
        type=str
    ).strip()
    tipos_validos = (
        "Venta",
        "Entrada manual",
        "Gasto de caja",
        "Salida manual",
        "Compra de inventario",
        "Transferencia interna",
        "Conciliación"
    )
    if tipo and tipo not in tipos_validos:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona un tipo de movimiento válido"
        }), 400
    if ubicacion and ubicacion not in UBICACIONES_FONDO:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona Efectivo o Banco como ubicación"
        }), 400

    fecha_cuenta = func.coalesce(
        Cuenta.fecha_cierre,
        Cuenta.fecha_creacion
    )
    total_detalles_cuenta = db.session.query(
        func.coalesce(
            func.sum(
                DetalleCuenta.precio_unitario *
                DetalleCuenta.cantidad
            ),
            0
        )
    ).filter(
        DetalleCuenta.cuenta_id == Cuenta.id
    ).correlate(
        Cuenta
    ).scalar_subquery()
    pago_efectivo_cuenta = case(
        (
            Cuenta.pago_efectivo.isnot(None),
            Cuenta.pago_efectivo
        ),
        (
            Cuenta.metodo_pago == "Efectivo",
            total_detalles_cuenta
        ),
        else_=0.0
    )
    pago_banco_cuenta = case(
        (
            or_(
                Cuenta.pago_transferencia.isnot(None),
                Cuenta.pago_tarjeta.isnot(None)
            ),
            func.coalesce(Cuenta.pago_transferencia, 0) +
            func.coalesce(Cuenta.pago_tarjeta, 0)
        ),
        (
            Cuenta.metodo_pago.in_(("Transferencia", "Tarjeta")),
            total_detalles_cuenta
        ),
        else_=0.0
    )

    total_lineas_documento = db.session.query(
        func.coalesce(func.sum(Compra.precio), 0.0)
    ).filter(
        Compra.compra_documento_id == CompraDocumento.id
    ).correlate(
        CompraDocumento
    ).scalar_subquery()

    def consulta_movimiento(
        id_columna,
        fecha_columna,
        tipo_columna,
        concepto_columna,
        categoria_columna,
        origen_columna,
        destino_columna,
        usuario_columna,
        caja_columna,
        entrada_columna,
        salida_columna,
        detalle_columna,
        documento_columna=None
    ):
        if documento_columna is None:
            documento_columna = literal(None, type_=db.Integer)
        consulta = db.session.query(
            id_columna.label("id"),
            fecha_columna.label("fecha"),
            tipo_columna.label("tipo"),
            concepto_columna.label("concepto"),
            categoria_columna.label("categoria"),
            origen_columna.label("origen"),
            destino_columna.label("destino"),
            usuario_columna.label("usuario_id"),
            caja_columna.label("caja_id"),
            entrada_columna.label("entrada"),
            salida_columna.label("salida"),
            detalle_columna.label("detalle"),
            documento_columna.label("documento_id")
        )
        if desde is not None:
            consulta = consulta.filter(fecha_columna >= desde)
        if hasta_exclusivo is not None:
            consulta = consulta.filter(fecha_columna < hasta_exclusivo)
        return consulta

    consultas = [
        consulta_movimiento(
            Venta.id,
            Venta.fecha,
            literal("Venta"),
            Venta.producto,
            literal("Ventas"),
            literal("Cliente"),
            case(
                (Venta.metodo_pago == "Efectivo", "Efectivo"),
                else_="Banco"
            ),
            Venta.usuario_id,
            Venta.caja_id,
            Venta.precio,
            literal(0.0),
            literal("")
        ).filter(Venta.metodo_pago.in_(METODOS_VENTA_FONDO)),
        consulta_movimiento(
            Cuenta.id,
            fecha_cuenta,
            literal("Venta"),
            Cuenta.nombre,
            literal("Ventas"),
            literal("Cliente"),
            literal("Efectivo"),
            Cuenta.usuario_id,
            Cuenta.caja_id,
            pago_efectivo_cuenta,
            literal(0.0),
            literal("")
        ).filter(
            Cuenta.estado == "confirmada",
            pago_efectivo_cuenta > 0
        ),
        consulta_movimiento(
            Cuenta.id,
            fecha_cuenta,
            literal("Venta"),
            Cuenta.nombre,
            literal("Ventas"),
            literal("Cliente"),
            literal("Banco"),
            Cuenta.usuario_id,
            Cuenta.caja_id,
            pago_banco_cuenta,
            literal(0.0),
            literal("")
        ).filter(
            Cuenta.estado == "confirmada",
            pago_banco_cuenta > 0
        ),
        consulta_movimiento(
            Gasto.id,
            Gasto.fecha,
            literal("Gasto de caja"),
            Gasto.concepto,
            Gasto.categoria,
            literal("Efectivo"),
            literal("Proveedor"),
            Gasto.usuario_id,
            Gasto.caja_id,
            literal(0.0),
            Gasto.valor,
            literal("")
        ),
        consulta_movimiento(
            MovimientoFondo.id,
            MovimientoFondo.fecha,
            literal("Salida manual"),
            MovimientoFondo.concepto,
            MovimientoFondo.categoria,
            MovimientoFondo.origen_fondo,
            literal("Salida del negocio"),
            MovimientoFondo.usuario_id,
            literal(None, type_=db.Integer),
            literal(0.0),
            MovimientoFondo.valor,
            literal("")
        ),
        consulta_movimiento(
            EntradaFondo.id,
            EntradaFondo.fecha,
            literal("Entrada manual"),
            EntradaFondo.concepto,
            EntradaFondo.categoria,
            literal("Aporte externo"),
            EntradaFondo.destino_fondo,
            EntradaFondo.usuario_id,
            literal(None, type_=db.Integer),
            EntradaFondo.valor,
            literal(0.0),
            literal("")
        ),
        consulta_movimiento(
            Compra.id,
            Compra.fecha,
            literal("Compra de inventario"),
            Compra.producto,
            literal("Inventario"),
            Compra.metodo_pago,
            literal("Proveedor"),
            Compra.usuario_id,
            literal(None, type_=db.Integer),
            literal(0.0),
            case(
                (
                    Compra.metodo_pago.in_(UBICACIONES_FONDO),
                    Compra.precio
                ),
                else_=0.0
            ),
            case(
                (
                    Compra.metodo_pago == "Sin clasificar",
                    "Compra histórica sin método de pago"
                ),
                else_=""
            )
        ).filter(Compra.compra_documento_id.is_(None)),
        # Compras con documento: UNA fila por compra con la suma de sus
        # líneas (los saldos siguen saliendo de las filas Compra).
        consulta_movimiento(
            CompraDocumento.id,
            CompraDocumento.fecha,
            literal("Compra de inventario"),
            func.coalesce(CompraDocumento.proveedor, literal("")),
            literal("Inventario"),
            CompraDocumento.metodo_pago,
            literal("Proveedor"),
            CompraDocumento.usuario_id,
            literal(None, type_=db.Integer),
            literal(0.0),
            total_lineas_documento,
            literal(""),
            CompraDocumento.id
        ),
        consulta_movimiento(
            TransferenciaFondo.id,
            TransferenciaFondo.fecha,
            literal("Transferencia interna"),
            TransferenciaFondo.concepto,
            literal("Transferencia"),
            TransferenciaFondo.origen,
            TransferenciaFondo.destino,
            TransferenciaFondo.usuario_id,
            literal(None, type_=db.Integer),
            TransferenciaFondo.valor,
            TransferenciaFondo.valor,
            literal("No modifica el Fondo total")
        ),
        consulta_movimiento(
            ConciliacionFondo.id,
            ConciliacionFondo.fecha,
            literal("Conciliación"),
            ConciliacionFondo.motivo,
            literal("Conciliación"),
            literal("—"),
            literal("—"),
            ConciliacionFondo.usuario_id,
            literal(None, type_=db.Integer),
            literal(0.0),
            literal(0.0),
            literal("")
        )
    ]

    movimientos_unificados = union_all(*consultas).subquery()
    consulta_final = db.session.query(
        movimientos_unificados
    )
    if categoria:
        consulta_final = consulta_final.filter(
            movimientos_unificados.c.categoria == categoria
        )
    if tipo:
        consulta_final = consulta_final.filter(
            movimientos_unificados.c.tipo == tipo
        )
    if ubicacion:
        consulta_final = consulta_final.filter(
            or_(
                movimientos_unificados.c.origen == ubicacion,
                movimientos_unificados.c.destino == ubicacion
            )
        )

    total_registros = consulta_final.count()
    por_pagina = 10
    total_paginas = max(
        1,
        (total_registros + por_pagina - 1) // por_pagina
    )
    pagina = min(pagina, total_paginas)

    movimientos = consulta_final.with_entities(
        movimientos_unificados.c.id,
        movimientos_unificados.c.fecha,
        movimientos_unificados.c.tipo,
        movimientos_unificados.c.concepto,
        movimientos_unificados.c.categoria,
        movimientos_unificados.c.origen,
        movimientos_unificados.c.destino,
        movimientos_unificados.c.caja_id,
        movimientos_unificados.c.entrada,
        movimientos_unificados.c.salida,
        movimientos_unificados.c.detalle,
        Usuario.usuario,
        movimientos_unificados.c.documento_id
    ).outerjoin(
        Usuario,
        Usuario.id == movimientos_unificados.c.usuario_id
    ).order_by(
        movimientos_unificados.c.fecha.desc(),
        movimientos_unificados.c.tipo,
        movimientos_unificados.c.id.desc(),
        movimientos_unificados.c.concepto,
        movimientos_unificados.c.origen,
        movimientos_unificados.c.destino
    ).offset(
        (pagina - 1) * por_pagina
    ).limit(
        por_pagina
    ).all()

    conciliacion_ids = [
        movimiento[0]
        for movimiento in movimientos
        if movimiento[2] == "Conciliación"
    ]
    conciliaciones = {
        registro.id: registro
        for registro in ConciliacionFondo.query.filter(
            ConciliacionFondo.id.in_(conciliacion_ids)
        ).all()
    } if conciliacion_ids else {}

    documentos = resumen_documentos_compra([
        movimiento.documento_id
        for movimiento in movimientos
        if movimiento.documento_id is not None
    ])

    resultado = []
    for movimiento in movimientos:
        (
            movimiento_id,
            fecha,
            tipo_movimiento,
            concepto_movimiento,
            categoria_movimiento,
            origen_movimiento,
            destino_movimiento,
            caja_id,
            entrada,
            salida,
            detalle_movimiento,
            usuario,
            documento_id
        ) = movimiento
        detalle = detalle_movimiento or ""
        comprobantes = 0
        anulada = False
        motivo_anulacion = None
        if documento_id is not None:
            resumen = documentos[documento_id]
            concepto_movimiento = resumen["concepto"]
            detalle = resumen["detalle"]
            comprobantes = resumen["comprobantes"]
            anulada = resumen["anulada"]
            motivo_anulacion = resumen["motivo_anulacion"]
        if tipo_movimiento == "Conciliación":
            registro = conciliaciones[movimiento_id]
            detalle = (
                "Efectivo: calculado " +
                formato_dinero(decimal_fondo(registro.efectivo_calculado)) +
                ", real " +
                formato_dinero(decimal_fondo(registro.efectivo_real)) +
                ", diferencia " +
                formato_dinero(decimal_fondo(registro.diferencia_efectivo)) +
                ". Banco: calculado " +
                formato_dinero(decimal_fondo(registro.banco_calculado)) +
                ", real " +
                formato_dinero(decimal_fondo(registro.banco_real)) +
                ", diferencia " +
                formato_dinero(decimal_fondo(registro.diferencia_banco))
            )

        resultado.append({
            "id": movimiento_id,
            "fecha": (
                fecha.strftime("%d/%m/%Y %H:%M")
                if fecha
                else "-"
            ),
            "tipo": tipo_movimiento,
            "concepto": concepto_movimiento,
            "categoria": categoria_movimiento,
            "origen": origen_movimiento,
            "destino": destino_movimiento,
            "usuario": usuario or "Usuario no disponible",
            "caja": caja_id,
            "entrada": valor_json_fondo(entrada),
            "salida": valor_json_fondo(salida),
            "detalle": detalle,
            "compra_id": documento_id,
            "comprobantes": comprobantes,
            # Anulada: se muestra tachada; no cuenta en los saldos.
            "anulada": anulada,
            "motivo_anulacion": motivo_anulacion
        })

    return jsonify({
        "ok": True,
        "movimientos": resultado,
        "categorias": tuple(dict.fromkeys(
            CATEGORIAS_ENTRADA_FONDO +
            CATEGORIAS_FONDO +
            CATEGORIAS_GASTO_CAJA +
            ("Ventas", "Inventario", "Transferencia", "Conciliación")
        )),
        "categoria_actual": categoria,
        "tipo_actual": tipo,
        "ubicacion_actual": ubicacion,
        "tipos": tipos_validos,
        "periodo": periodo,
        "desde": fecha_inicio.isoformat() if fecha_inicio else None,
        "hasta": fecha_fin.isoformat() if fecha_fin else None,
        "paginacion": {
            "pagina_actual": pagina,
            "total_registros": total_registros,
            "total_paginas": total_paginas,
            "tiene_anterior": pagina > 1,
            "tiene_siguiente":
                pagina < total_paginas
        }
    })


def texto_productos(cantidad):
    return f"{cantidad} producto" + ("" if cantidad == 1 else "s")


def resumen_documentos_compra(documento_ids):
    """Concepto ("Proveedor · 3 productos"), detalle y n.º de comprobantes
    de cada compra con documento, para el historial del Fondo."""

    if not documento_ids:
        return {}
    documentos = CompraDocumento.query.filter(
        CompraDocumento.id.in_(documento_ids)
    ).all()
    lineas = defaultdict(list)
    for documento_id, producto in db.session.query(
        Compra.compra_documento_id,
        Compra.producto
    ).filter(
        Compra.compra_documento_id.in_(documento_ids)
    ).order_by(Compra.id):
        lineas[documento_id].append(producto)
    comprobantes = dict(db.session.query(
        CompraComprobante.compra_documento_id,
        func.count(CompraComprobante.id)
    ).filter(
        CompraComprobante.compra_documento_id.in_(documento_ids)
    ).group_by(CompraComprobante.compra_documento_id).all())

    resumen = {}
    for documento in documentos:
        productos = lineas[documento.id]
        partes = [documento.proveedor] if documento.proveedor else []
        # Una línea: el nombre del producto; varias: cuántos productos.
        partes.append(
            productos[0] if len(productos) == 1
            else texto_productos(len(productos))
        )
        detalle = []
        if documento.numero_factura:
            detalle.append(f"Factura N.º {documento.numero_factura}")
        if len(productos) > 1:
            detalle.append(", ".join(productos))
        anulada = documento.estado == "anulada"
        if anulada:
            detalle.insert(0, f"Anulada: {documento.motivo_anulacion}")
        resumen[documento.id] = {
            "concepto": " · ".join(partes),
            "detalle": " · ".join(detalle),
            "comprobantes": comprobantes.get(documento.id, 0),
            "anulada": anulada,
            "motivo_anulacion": documento.motivo_anulacion if anulada else None
        }
    return resumen


def formato_dinero(valor):
    signo = "-" if valor < 0 else ""
    entero = f"{abs(valor):,.0f}"
    return f"{signo}${entero.replace(',', '.')}"


@app.route("/api/fondo/transferencias", methods=["POST"])
def registrar_transferencia_fondo():

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401
    if session.get("rol") not in ("SuperAdmin", "Administrador"):
        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    data = obtener_json_dict()
    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de la transferencia no son válidos"
        }), 400

    origen = str(data.get("origen", "")).strip()
    destino = str(data.get("destino", "")).strip()
    concepto = str(data.get("concepto", "")).strip()
    if origen not in UBICACIONES_FONDO or destino not in UBICACIONES_FONDO:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona Efectivo o Banco como origen y destino"
        }), 400
    if origen == destino:
        return jsonify({
            "ok": False,
            "mensaje": "El origen y el destino deben ser diferentes"
        }), 400
    if not concepto:
        return jsonify({
            "ok": False,
            "mensaje": "Escribe el concepto o motivo de la transferencia"
        }), 400
    if len(concepto) > 200:
        return jsonify({
            "ok": False,
            "mensaje": "El concepto no puede superar 200 caracteres"
        }), 400
    try:
        valor = parsear_decimal_fondo(
            data.get("valor"),
            "El valor",
            minimo=CENTAVOS
        )
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    bloquear_operacion_fondo()
    saldos = componentes_fondo()
    if valor > saldos[origen.lower()]:
        mensaje = (
            "La transferencia supera el efectivo disponible."
            if origen == "Efectivo"
            else "La transferencia supera el saldo disponible en banco."
        )
        return jsonify({
            "ok": False,
            "mensaje": mensaje
        }), 400

    db.session.add(TransferenciaFondo(
        origen=origen,
        destino=destino,
        valor=float(valor),
        concepto=concepto,
        usuario_id=session["usuario_id"]
    ))
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo registrar la transferencia del Fondo")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo registrar la transferencia. Inténtalo nuevamente."
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Transferencia registrada correctamente"
    })


@app.route(
    "/api/fondo/conciliaciones",
    methods=["GET", "POST"]
)
def conciliaciones_fondo():

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401
    if session.get("rol") not in ("SuperAdmin", "Administrador"):
        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

    if request.method == "POST":
        data = obtener_json_dict()
        if data is None:
            return jsonify({
                "ok": False,
                "mensaje": "Los datos de conciliación no son válidos"
            }), 400

        motivo = str(data.get("motivo", "")).strip()
        if not motivo:
            return jsonify({
                "ok": False,
                "mensaje": "Escribe el motivo de la conciliación"
            }), 400
        if len(motivo) > 250:
            return jsonify({
                "ok": False,
                "mensaje": "El motivo no puede superar 250 caracteres"
            }), 400
        try:
            efectivo_real = parsear_decimal_fondo(
                data.get("efectivo_real"),
                "El efectivo real",
                minimo=Decimal("0.00")
            )
            banco_real = parsear_decimal_fondo(
                data.get("banco_real"),
                "El saldo real del banco",
                minimo=Decimal("0.00")
            )
        except ValueError as exc:
            return jsonify({
                "ok": False,
                "mensaje": str(exc)
            }), 400

        bloquear_operacion_fondo()
        saldos = componentes_fondo()
        efectivo_calculado = saldos["efectivo"]
        banco_calculado = saldos["banco"]
        registro = ConciliacionFondo(
            efectivo_calculado=float(efectivo_calculado),
            efectivo_real=float(efectivo_real),
            diferencia_efectivo=float(efectivo_real - efectivo_calculado),
            banco_calculado=float(banco_calculado),
            banco_real=float(banco_real),
            diferencia_banco=float(banco_real - banco_calculado),
            motivo=motivo,
            usuario_id=session["usuario_id"]
        )
        db.session.add(registro)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("No se pudo registrar la conciliación del Fondo")
            return jsonify({
                "ok": False,
                "mensaje": "No se pudo registrar la conciliación. Inténtalo nuevamente."
            }), 500

        return jsonify({
            "ok": True,
            "mensaje": "Conciliación registrada; los saldos calculados no fueron modificados",
            "conciliacion": {
                "id": registro.id,
                "efectivo_calculado": valor_json_fondo(registro.efectivo_calculado),
                "efectivo_real": valor_json_fondo(registro.efectivo_real),
                "diferencia_efectivo": valor_json_fondo(
                    registro.diferencia_efectivo
                ),
                "banco_calculado": valor_json_fondo(registro.banco_calculado),
                "banco_real": valor_json_fondo(registro.banco_real),
                "diferencia_banco": valor_json_fondo(registro.diferencia_banco)
            }
        }), 201

    pagina = max(1, request.args.get("pagina", default=1, type=int))
    por_pagina = 10
    consulta = ConciliacionFondo.query
    total_registros = consulta.count()
    total_paginas = max(
        1,
        (total_registros + por_pagina - 1) // por_pagina
    )
    pagina = min(pagina, total_paginas)
    registros = consulta.order_by(
        ConciliacionFondo.fecha.desc(),
        ConciliacionFondo.id.desc()
    ).offset(
        (pagina - 1) * por_pagina
    ).limit(
        por_pagina
    ).all()
    return jsonify({
        "ok": True,
        "conciliaciones": [
            {
                "id": registro.id,
                "fecha": registro.fecha.strftime("%d/%m/%Y %H:%M"),
                "efectivo_calculado": valor_json_fondo(
                    registro.efectivo_calculado
                ),
                "efectivo_real": valor_json_fondo(registro.efectivo_real),
                "diferencia_efectivo": valor_json_fondo(
                    registro.diferencia_efectivo
                ),
                "banco_calculado": valor_json_fondo(registro.banco_calculado),
                "banco_real": valor_json_fondo(registro.banco_real),
                "diferencia_banco": valor_json_fondo(registro.diferencia_banco),
                "motivo": registro.motivo,
                "usuario_id": registro.usuario_id
            }
            for registro in registros
        ],
        "paginacion": {
            "pagina_actual": pagina,
            "total_registros": total_registros,
            "total_paginas": total_paginas,
            "tiene_anterior": pagina > 1,
            "tiene_siguiente": pagina < total_paginas
        }
    })

# ---------- Ticket (comprobante) de una cuenta cobrada ----------

# Datos del encabezado del ticket. Se pueden sobrescribir con variables de
# entorno (TICKET_NOMBRE, TICKET_NIT, TICKET_DIRECCION, TICKET_TELEFONO);
# los campos vacíos no se imprimen.
DATOS_NEGOCIO_TICKET = {
    "nombre": os.environ.get("TICKET_NOMBRE", "Crème Brûlée").strip(),
    "subtitulo": os.environ.get(
        "TICKET_SUBTITULO",
        "Panadería y Pastelería"
    ).strip(),
    "nit": os.environ.get("TICKET_NIT", "").strip(),
    "direccion": os.environ.get("TICKET_DIRECCION", "").strip(),
    "telefono": os.environ.get("TICKET_TELEFONO", "").strip()
}

ANCHOS_TICKET = ("58", "80")
# Logo del ticket: negro sobre blanco. Si falta (otro entorno), se usa el
# logo de la app en gris e invertido (tiene fondo oscuro).
LOGO_TICKET = "img/logo-ticket.png"
LOGO_TICKET_RESERVA = "img/logo.png"
ANCHO_TICKET_POR_DEFECTO = "80"
ETIQUETAS_PAGO_TICKET = (
    ("pago_efectivo", "Efectivo"),
    ("pago_transferencia", "Transferencia"),
    ("pago_tarjeta", "Tarjeta")
)

app.jinja_env.filters["dinero"] = formato_dinero


def hora_es_co(fecha):
    """"9:05 p. m." (hora del negocio, como se guarda)."""

    hora = fecha.hour % 12 or 12
    sufijo = "a. m." if fecha.hour < 12 else "p. m."
    return f"{hora}:{fecha:%M} {sufijo}"


def fecha_hora_es_co(fecha):
    """"26/11/2026 9:05 p. m."."""

    return f"{fecha:%d/%m/%Y} {hora_es_co(fecha)}"


def ancho_ticket_solicitado():
    """58 o 80 mm (?ancho=); cualquier otro valor usa 80."""

    ancho = request.args.get("ancho", "")
    return ancho if ancho in ANCHOS_TICKET else ANCHO_TICKET_POR_DEFECTO


def puede_ver_ticket(cuenta):
    """Administrador, SuperAdmin o el cajero dueño de la caja de la cuenta."""

    if session.get("rol") in ("SuperAdmin", "Administrador"):
        return True
    caja = db.session.get(Caja, cuenta.caja_id) if cuenta.caja_id else None
    return bool(caja and caja.usuario_id == session.get("usuario_id"))


def datos_ticket_cuenta(cuenta):
    """Lo que imprime el ticket, ya calculado (la plantilla solo pinta)."""

    detalles = DetalleCuenta.query.filter_by(
        cuenta_id=cuenta.id
    ).order_by(
        DetalleCuenta.id
    ).all()
    caja = db.session.get(Caja, cuenta.caja_id) if cuenta.caja_id else None
    cajero = db.session.get(
        Usuario,
        caja.usuario_id if caja else cuenta.usuario_id
    )

    pagos = [
        (etiqueta, getattr(cuenta, campo) or 0)
        for campo, etiqueta in ETIQUETAS_PAGO_TICKET
        if (getattr(cuenta, campo) or 0) > 0
    ]
    hubo_efectivo = (cuenta.pago_efectivo or 0) > 0
    fecha = cuenta.fecha_cierre or cuenta.fecha_creacion

    return {
        "numero": cuenta.id,
        "fecha": fecha_hora_es_co(fecha) if fecha else "",
        "cajero": (cajero.nombre or cajero.usuario) if cajero else "",
        "cuenta": cuenta.nombre,
        "lineas": [
            {
                "cantidad": detalle.cantidad,
                "nombre": detalle.producto_nombre,
                "unitario": detalle.precio_unitario,
                "importe": detalle.precio_unitario * detalle.cantidad
            }
            for detalle in detalles
        ],
        "total": sum(
            detalle.precio_unitario * detalle.cantidad
            for detalle in detalles
        ),
        "pagos": pagos,
        "recibido": cuenta.efectivo_recibido if hubo_efectivo else None,
        "cambio": (cuenta.cambio_devuelto or 0) if hubo_efectivo else None,
        "anulada": cuenta.estado == "anulada",
        "motivo_anulacion": cuenta.motivo_anulacion
    }


# Datos de ejemplo del ticket de prueba (no se consulta ninguna cuenta).
TICKET_DE_PRUEBA = {
    "numero": "0000",
    "fecha": "",
    "cajero": "Cajero de prueba",
    "cuenta": "Mesa de prueba",
    "lineas": [
        {"cantidad": 2, "nombre": "Croissant de mantequilla", "unitario": 4500, "importe": 9000},
        {"cantidad": 1, "nombre": "Pandebono relleno de arequipe con queso costeño", "unitario": 5500, "importe": 5500},
        {"cantidad": 1, "nombre": "Café americano", "unitario": 3500, "importe": 3500}
    ],
    "total": 18000,
    "pagos": [("Efectivo", 18000)],
    "recibido": 20000,
    "cambio": 2000,
    "anulada": False,
    "motivo_anulacion": None
}


def logo_ticket():
    """(archivo en static, invertir) del logo que imprime el ticket."""

    if os.path.isfile(os.path.join(app.static_folder, LOGO_TICKET)):
        return {"archivo": LOGO_TICKET, "invertir": False}
    return {"archivo": LOGO_TICKET_RESERVA, "invertir": True}


@app.route("/cuentas/<int:cuenta_id>/ticket")
def ticket_cuenta(cuenta_id):
    """Comprobante para impresora térmica (58 u 80 mm). No es factura."""

    if "usuario_id" not in session:
        return redirect("/login")

    cuenta = db.session.get(Cuenta, cuenta_id)
    if not cuenta or cuenta.estado not in ("confirmada", "anulada"):
        return "Comprobante no encontrado", 404
    if not puede_ver_ticket(cuenta):
        return "No autorizado", 403

    return render_template(
        "ticket.html",
        ticket=datos_ticket_cuenta(cuenta),
        negocio=DATOS_NEGOCIO_TICKET,
        logo=logo_ticket(),
        ancho=ancho_ticket_solicitado(),
        prueba=False
    )


@app.route("/ticket/prueba")
def ticket_prueba():
    """Para ajustar la impresora: datos de ejemplo, marcado como prueba."""

    if "usuario_id" not in session:
        return redirect("/login")

    return render_template(
        "ticket.html",
        ticket={
            **TICKET_DE_PRUEBA,
            "fecha": fecha_hora_es_co(ahora_negocio())
        },
        negocio=DATOS_NEGOCIO_TICKET,
        logo=logo_ticket(),
        ancho=ancho_ticket_solicitado(),
        prueba=True
    )


@app.route("/api/caja/tickets")
def tickets_del_turno():
    """Cuentas cobradas (y anuladas) de la caja abierta del propio usuario."""

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    caja = Caja.query.filter_by(
        usuario_id=session["usuario_id"],
        abierta=True
    ).first()
    if not caja:
        return jsonify({
            "ok": True,
            "caja_abierta": False,
            "cuentas": []
        })

    total = func.sum(DetalleCuenta.precio_unitario * DetalleCuenta.cantidad)
    filas = db.session.query(
        Cuenta,
        total
    ).outerjoin(
        DetalleCuenta,
        DetalleCuenta.cuenta_id == Cuenta.id
    ).filter(
        Cuenta.caja_id == caja.id,
        Cuenta.estado.in_(("confirmada", "anulada"))
    ).group_by(
        Cuenta.id
    ).order_by(
        Cuenta.fecha_cierre.desc(),
        Cuenta.id.desc()
    ).all()

    return jsonify({
        "ok": True,
        "caja_abierta": True,
        "cuentas": [
            {
                "id": cuenta.id,
                "nombre": cuenta.nombre,
                "hora": hora_es_co(cuenta.fecha_cierre) if cuenta.fecha_cierre else "",
                "total": float(suma or 0),
                "metodo_pago": cuenta.metodo_pago or "",
                "anulada": cuenta.estado == "anulada"
            }
            for cuenta, suma in filas
        ]
    })


if __name__ == "__main__":
    app.run(
        debug=os.environ.get(
            "FLASK_DEBUG",
            ""
        ).lower() == "true"
    )
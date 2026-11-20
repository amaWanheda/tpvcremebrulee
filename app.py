import hmac
import os
import secrets
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import wraps
from math import isfinite

from flask import (
    Flask,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import case, func, inspect, literal, or_, text, union_all
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

from migrations.product_image_url import upgrade as migrar_imagen_producto
from models import (
    AjusteInventario,
    Auditoria,
    Caja,
    Compra,
    ConciliacionFondo,
    Consumo,
    Cuenta,
    DetalleCuenta,
    Gasto,
    Inventario,
    MovimientoFondo,
    Producto,
    TransferenciaCuenta,
    TransferenciaFondo,
    Usuario,
    Venta,
    VersionSesionUsuario,
    db,
)
from product_storage import (
    StorageError,
    eliminar_imagen_producto,
    preparar_imagen_producto,
    subir_imagen_producto,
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
    MAX_CONTENT_LENGTH=None,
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


@app.errorhandler(RequestEntityTooLarge)
def request_demasiado_grande(error):
    if request.path.startswith("/api/"):
        return jsonify({
            "ok": False,
            "mensaje": "La solicitud es demasiado grande para procesarla"
        }), 413
    return "La solicitud es demasiado grande", 413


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

UBICACIONES_FONDO = ("Efectivo", "Banco")
METODOS_VENTA_FONDO = ("Efectivo", "Transferencia", "Tarjeta")
CENTAVOS = Decimal("0.01")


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
    registro = Auditoria(
        usuario_id=session["usuario_id"],
        entidad=entidad,
        entidad_id=str(entidad_id),
        accion=accion,
        valores_anteriores=anteriores,
        valores_nuevos=nuevos,
        motivo=motivo
    )
    db.session.add(registro)
    return registro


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

    compras_query = db.session.query(
        Compra.metodo_pago,
        Compra.precio
    )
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
        ventas_efectivo -
        salidas_efectivo -
        transferencias["Efectivo"]["salida"] +
        transferencias["Efectivo"]["entrada"]
    )
    banco = (
        ventas_banco -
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
        fecha_fin = date.today()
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

        if fecha_fin > date.today():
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
            session.get("rol") == "Administrador"
    }


@app.route("/login")
def login():

    return render_template(
        "login.html"
    )

database_url = os.environ.get(
    "DATABASE_URL",
    "sqlite:///tpv.db"
)

if database_url.startswith(
    "postgres://"
):

    database_url = database_url.replace(
        "postgres://",
        "postgresql://",
        1
    )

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

with app.app_context():

    db.create_all()
    migrar_imagen_producto(db.engine)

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

@app.route("/api/venta", methods=["POST"])
def crear_venta():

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
            "mensaje": "Debes abrir tu caja antes de vender"
        }), 400

    data = obtener_json_dict()

    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos de la venta no son válidos"
        }), 400

    nombre_producto = str(data.get("producto", "")).strip()

    if not nombre_producto:
        return jsonify({
            "ok": False,
            "mensaje": "El nombre del producto es obligatorio"
        }), 400

    try:
        precio = parsear_float(data.get("precio"), "El precio", minimo=0)
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    metodo_pago = data.get("metodo_pago", "Efectivo")

    if metodo_pago not in ("Efectivo", "Transferencia", "Tarjeta"):
        return jsonify({
            "ok": False,
            "mensaje": "El método de pago no es válido"
        }), 400

    nueva_venta = Venta(
        producto=nombre_producto,
        precio=precio,
        metodo_pago=metodo_pago,
        usuario_id=session["usuario_id"],
        caja_id=caja.id
    )

    db.session.add(nueva_venta)
    db.session.commit()

    return jsonify({
        "ok": True
    })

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

@app.route("/api/resumen")
def resumen():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    hoy = date.today()

    ventas_usuario = Venta.query.filter_by(
        usuario_id=session["usuario_id"]
    ).all()

    gastos_usuario = Gasto.query.filter_by(
        usuario_id=session["usuario_id"]
    ).all()

    total_ventas = sum(
        venta.precio
        for venta in ventas_usuario
        if venta.fecha.date() == hoy
    )

    total_gastos = sum(
        gasto.valor
        for gasto in gastos_usuario
        if gasto.fecha.date() == hoy
    )

    return jsonify({
        "ventas": total_ventas,
        "gastos": total_gastos,
        "resultado": total_ventas - total_gastos
    })

@app.route("/api/productos")
def listar_productos():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    lista = Producto.query.filter_by(
        activo=True
    ).order_by(
        Producto.categoria,
        Producto.nombre
    ).all()

    return jsonify([
        {
            "id": producto.id,
            "nombre": producto.nombre,
            "precio": producto.precio,
            "categoria": producto.categoria,
            "imagen_url": producto.imagen_url or url_for(
                "static",
                filename="img/productos/default.webp"
            )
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

@app.route("/api/productos", methods=["POST"])
@app.route("/api/superadmin/productos", methods=["POST"])
@roles_required("SuperAdmin", "Administrador")
def crear_producto():

    if request.mimetype != "multipart/form-data":
        return jsonify({
            "ok": False,
            "mensaje": (
                "La imagen es obligatoria y debes enviar el formulario "
                "como multipart/form-data"
            )
        }), 400

    if "imagen_url" in request.form:
        return jsonify({
            "ok": False,
            "mensaje": "La URL de imagen la genera el servidor"
        }), 400
    if set(request.form) - {"nombre", "categoria", "precio"}:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos del producto no son válidos"
        }), 400
    if set(request.files) - {"imagen"}:
        return jsonify({
            "ok": False,
            "mensaje": "Los archivos enviados no son válidos"
        }), 400

    nombre = request.form.get("nombre")
    if not isinstance(nombre, str):
        nombre = ""
    nombre = nombre.strip()

    categoria = normalizar_categoria_producto(
        request.form.get("categoria")
    )

    try:
        precio = parsear_float(
            request.form.get("precio"),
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

    archivo = request.files.get("imagen")
    if not archivo or not archivo.filename:
        return jsonify({
            "ok": False,
            "mensaje": "La imagen es obligatoria"
        }), 400

    try:
        contenido_imagen = preparar_imagen_producto(archivo)
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    try:
        imagen_url = subir_imagen_producto(contenido_imagen)
    except StorageError:
        app.logger.exception("No se pudo subir la imagen del producto")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo subir la imagen a Supabase Storage"
        }), 502

    producto = Producto(
        nombre=nombre,
        precio=precio,
        categoria=categoria,
        imagen_url=imagen_url
    )

    db.session.add(
        producto
    )

    try:
        db.session.flush()
        registrar_auditoria(
            "producto",
            producto.id,
            "crear",
            nuevos=snapshot_modelo(
                producto,
                ("nombre", "categoria", "precio", "activo", "imagen_url")
            )
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo crear el producto")
        try:
            eliminar_imagen_producto(imagen_url)
        except StorageError:
            app.logger.exception(
                "No se pudo limpiar la imagen subida para el producto fallido"
            )
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo crear el producto"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Producto creado correctamente",
        "id": producto.id,
        "imagen_url": imagen_url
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
        ("nombre", "categoria", "precio", "activo", "imagen_url")
    )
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

    if "precio_unitario" in data:
        try:
            item.precio_unitario = parsear_float(
                data["precio_unitario"],
                "El precio unitario",
                minimo=0
            )
        except ValueError as exc:
            return jsonify({
                "ok": False,
                "mensaje": str(exc)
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

@app.route("/api/ventas")
def ventas():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False
        }), 401

    ventas_usuario = Venta.query.filter_by(
        usuario_id=session["usuario_id"]
    ).order_by(
        Venta.fecha.desc()
    ).all()

    return jsonify([
        {
            "producto": venta.producto,
            "precio": venta.precio,
            "fecha": venta.fecha.strftime(
                "%d/%m/%Y %H:%M"
            )
        }

        for venta in ventas_usuario
    ])

@app.route("/api/gastos")
def gastos():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False
        }), 401

    gastos_usuario = Gasto.query.filter_by(
        usuario_id=session["usuario_id"]
    ).order_by(
        Gasto.fecha.desc()
    ).all()

    return jsonify([
        {
            "concepto": gasto.concepto,
            "valor": gasto.valor,
            "fecha": gasto.fecha.strftime(
                "%d/%m/%Y %H:%M"
            )
        }

        for gasto in gastos_usuario
    ])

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

    pagina = request.args.get(
        "pagina",
        default=1,
        type=int
    )

    categorias = obtener_categorias_productos()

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
    producto_actual = None

    if producto_actual_id:
        try:
            producto_actual = db.session.get(
                Producto,
                int(producto_actual_id)
            )
        except ValueError:
            producto_actual = None

    if producto_actual is None:
        producto_actual_id = ""

    por_pagina = 8

    if pagina < 1:
        pagina = max(pagina, 1)

    consulta = Producto.query

    if producto_actual:
        consulta = consulta.filter_by(
            id=producto_actual.id
        )
    elif categoria_actual:
        consulta = consulta.filter_by(
            categoria=categoria_actual
        )

    consulta = consulta.order_by(
        Producto.nombre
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

    pagina = min(pagina, total_paginas)

    productos = consulta.offset(
        (pagina - 1) * por_pagina
    ).limit(
        por_pagina
    ).all()

    return render_template(
        "productos.html",
        productos=productos,
        categorias=categorias,
        categoria_actual=categoria_actual,
        productos_filtro=Producto.query.order_by(
            Producto.nombre
        ).all(),
        producto_actual_id=producto_actual_id,
        pagina_actual=pagina,
        total_paginas=total_paginas,
        total_registros=total_registros,
        productos_con_historial={
            producto.id
            for producto in productos
            if producto_tiene_historial(producto)
        }
    )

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

    es_admin = session.get("rol") == "Administrador"
    if (
        es_admin
        and request.path.startswith("/api/superadmin/productos/")
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Solo SuperAdmin puede editar todos los datos del producto"
        }), 403

    producto = db.session.get(
        Producto,
        producto_id
    )

    if not producto:

        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado"
        }), 404

    if request.mimetype == "multipart/form-data":
        data = request.form.to_dict()
    else:
        data = obtener_json_dict()
    if data is None:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos del producto no son válidos"
        }), 400

    archivo = request.files.get("imagen")
    if archivo and not archivo.filename:
        archivo = None

    if set(request.files) - {"imagen"}:
        return jsonify({
            "ok": False,
            "mensaje": "Los archivos enviados no son válidos"
        }), 400

    if es_admin and (
        set(data) != {"precio"}
        or archivo is not None
        or request.mimetype == "multipart/form-data"
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Los administradores solo pueden editar el precio del producto"
        }), 403

    if "imagen_url" in data:
        return jsonify({
            "ok": False,
            "mensaje": "La URL de imagen la genera el servidor"
        }), 400

    campos_permitidos = {"nombre", "categoria", "precio", "activo"}
    if set(data) - campos_permitidos:
        return jsonify({
            "ok": False,
            "mensaje": "Los datos del producto no son válidos"
        }), 400

    anterior = snapshot_modelo(
        producto,
        ("nombre", "categoria", "precio", "activo", "imagen_url")
    )
    valores_nuevos = dict(anterior)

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
        valores_nuevos["nombre"] = nombre.strip()

    if "precio" in data:
        try:
            valores_nuevos["precio"] = parsear_float(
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
        valores_nuevos["categoria"] = categoria

    if "activo" in data:
        activo = data["activo"]
        if isinstance(activo, str) and activo.lower() in {"true", "false"}:
            activo = activo.lower() == "true"
        if not isinstance(activo, bool):
            return jsonify({
                "ok": False,
                "mensaje": "El estado del producto no es válido"
            }), 400
        valores_nuevos["activo"] = activo

    contenido_imagen = None
    if archivo:
        try:
            contenido_imagen = preparar_imagen_producto(archivo)
        except ValueError as exc:
            return jsonify({
                "ok": False,
                "mensaje": str(exc)
            }), 400

    if anterior == valores_nuevos and contenido_imagen is None:
        return jsonify({
            "ok": False,
            "mensaje": "No hay cambios para guardar"
        }), 400

    imagen_nueva_url = None
    if contenido_imagen is not None:
        try:
            imagen_nueva_url = subir_imagen_producto(contenido_imagen)
        except StorageError:
            app.logger.exception("No se pudo subir la nueva imagen del producto")
            return jsonify({
                "ok": False,
                "mensaje": "No se pudo subir la imagen a Supabase Storage"
            }), 502

    for campo, valor in valores_nuevos.items():
        if campo != "imagen_url":
            setattr(producto, campo, valor)
    if imagen_nueva_url:
        producto.imagen_url = imagen_nueva_url

    nuevos = snapshot_modelo(
        producto,
        ("nombre", "categoria", "precio", "activo", "imagen_url")
    )

    try:
        registro_auditoria = registrar_auditoria(
            "producto",
            producto.id,
            "cambiar_imagen" if imagen_nueva_url else "editar",
            anteriores=anterior,
            nuevos=nuevos
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        if imagen_nueva_url:
            try:
                eliminar_imagen_producto(imagen_nueva_url)
            except StorageError:
                app.logger.exception(
                    "No se pudo limpiar la nueva imagen del producto"
                )
        app.logger.exception("No se pudo actualizar el producto")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo actualizar el producto"
        }), 500

    if (
        imagen_nueva_url
        and anterior["imagen_url"]
        and anterior["imagen_url"] != imagen_nueva_url
        and not Producto.query.filter(
            Producto.imagen_url == anterior["imagen_url"],
            Producto.id != producto.id
        ).first()
    ):
        try:
            eliminar_imagen_producto(anterior["imagen_url"])
        except StorageError:
            app.logger.exception(
                "No se pudo eliminar la imagen anterior del producto; "
                "se restaurará el estado previo"
            )
            db.session.rollback()
            producto = db.session.get(Producto, producto_id)
            for campo, valor in anterior.items():
                setattr(producto, campo, valor)
            registro = db.session.get(Auditoria, registro_auditoria.id)
            if registro:
                db.session.delete(registro)
            try:
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
                app.logger.exception(
                    "No se pudo restaurar el producto tras fallar "
                    "la limpieza de la imagen anterior"
                )
                return jsonify({
                    "ok": False,
                    "mensaje": "No se pudo completar el cambio de imagen"
                }), 500
            try:
                eliminar_imagen_producto(imagen_nueva_url)
            except StorageError:
                app.logger.exception(
                    "No se pudo limpiar la nueva imagen tras revertir el cambio"
                )
            return jsonify({
                "ok": False,
                "mensaje": "No se pudo reemplazar la imagen; se conservó la anterior"
            }), 502

    return jsonify({
        "ok": True,
        "mensaje": "Producto actualizado",
        "producto": {
            "id": producto.id,
            **nuevos,
            "imagen_url": producto.imagen_url or url_for(
                "static",
                filename="img/productos/default.webp"
            )
        }
    })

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

    try:
        apertura = parsear_float(data.get("apertura"), "La apertura", minimo=0)
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    caja = Caja(
        apertura=apertura,
        usuario_id=session["usuario_id"]
    )

    db.session.add(caja)
    db.session.commit()

    return jsonify({
        "ok": True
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

    try:
        cierre_efectivo = parsear_float(
            data.get("cierre_efectivo"),
            "El efectivo contado",
            minimo=0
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
    caja.diferencia = diferencia
    caja.fecha_cierre = datetime.now()
    caja.abierta = False

    db.session.commit()

    return jsonify({
        "ok": True,
        "cierre_efectivo": cierre_efectivo,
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

@app.route("/api/dashboard")
def dashboard_data():

    if "usuario_id" not in session:

        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    hoy = date.today()

    ventas_hoy = [
        venta
        for venta in Venta.query.filter_by(
            usuario_id=session["usuario_id"]
        ).all()
        if venta.fecha.date() == hoy
    ]

    gastos_hoy = [
        gasto
        for gasto in Gasto.query.filter_by(
            usuario_id=session["usuario_id"]
        ).all()
        if gasto.fecha.date() == hoy
    ]

    total_ventas = sum(
        venta.precio
        for venta in ventas_hoy
    )

    total_gastos = sum(
        gasto.valor
        for gasto in gastos_hoy
    )

    numero_ventas = len(
        ventas_hoy
    )

    contador_productos = {}

    for venta in ventas_hoy:

        contador_productos[
            venta.producto
        ] = (
            contador_productos.get(
                venta.producto,
                0
            ) + 1
        )

    producto_top = "-"

    if contador_productos:

        producto_top = max(
            contador_productos,
            key=contador_productos.get
        )

    return jsonify({
        "ventas": total_ventas,
        "gastos": total_gastos,
        "beneficio": (
            total_ventas -
            total_gastos
        ),
        "numero_ventas": numero_ventas,
        "producto_top": producto_top
    })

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
        inventario=inventario,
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
@roles_required("SuperAdmin", "Administrador")
def crear_item_inventario():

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

    data = request.get_json()

    if not isinstance(data, dict):

        return jsonify({
            "ok": False,
            "mensaje": "Los datos del producto no son válidos"
        }), 400

    nombre = data.get("nombre")
    unidad = data.get("unidad")
    if not isinstance(nombre, str) or not isinstance(unidad, str):
        return jsonify({
            "ok": False,
            "mensaje": "El nombre y la unidad deben ser texto"
        }), 400
    nombre = nombre.strip()
    unidad = unidad.strip()

    categoria = normalizar_categoria_inventario(
        data.get("categoria")
    )

    try:
        cantidad = parsear_float(
            data.get("cantidad"),
            "La cantidad",
            minimo=0
        )
        precio_unitario = parsear_float(
            data.get("precio_unitario"),
            "El valor unitario",
            minimo=0
        )
    except ValueError as exc:

        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    if not nombre:

        return jsonify({
            "ok": False,
            "mensaje": "Escribe el nombre del producto"
        }), 400

    if len(nombre) > 100:

        return jsonify({
            "ok": False,
            "mensaje": "El nombre no puede superar 100 caracteres"
        }), 400

    if not unidad:

        return jsonify({
            "ok": False,
            "mensaje": "Escribe la unidad del producto"
        }), 400

    if len(unidad) > 20:

        return jsonify({
            "ok": False,
            "mensaje": "La unidad no puede superar 20 caracteres"
        }), 400

    if categoria is None:

        return jsonify({
            "ok": False,
            "mensaje": "Escribe una categoría de hasta 50 caracteres"
        }), 400

    if not isfinite(cantidad) or cantidad <= 0:

        return jsonify({
            "ok": False,
            "mensaje": "La cantidad debe ser mayor que cero"
        }), 400

    if precio_unitario <= 0:
        return jsonify({
            "ok": False,
            "mensaje": "El valor unitario debe ser mayor que cero"
        }), 400

    existente = Inventario.query.filter(
        func.lower(Inventario.nombre) == nombre.lower()
    ).first()

    if existente:

        return jsonify({
            "ok": False,
            "mensaje": "Ya existe un producto con ese nombre"
        }), 409

    item = Inventario(
        nombre=nombre,
        stock=cantidad,
        categoria=categoria,
        unidad=unidad,
        precio_compra=precio_unitario * cantidad,
        precio_unitario=precio_unitario
    )

    db.session.add(item)
    try:
        db.session.flush()
        if cantidad > 0:
            db.session.add(
                AjusteInventario(
                    inventario_id=item.id,
                    producto=item.nombre,
                    stock_anterior=0,
                    stock_nuevo=cantidad,
                    variacion=cantidad,
                    unidad=item.unidad,
                    motivo="Producto agregado al inventario",
                    usuario_id=session["usuario_id"]
                )
            )
        registrar_auditoria(
            "inventario",
            item.id,
            "crear",
            nuevos=snapshot_modelo(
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
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo crear el artículo de inventario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo crear el artículo de inventario"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": "Producto agregado al inventario",
        "producto": {
            "id": item.id,
            "nombre": item.nombre,
            "cantidad": item.stock,
            "unidad": item.unidad,
            "categoria": item.categoria,
            "precio_unitario": item.precio_unitario,
            "valor_total": item.stock * item.precio_unitario
        }
    })

@app.route(
    "/api/compras",
    methods=["POST"]
)
def registrar_compra():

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
            "mensaje": "Los datos de la compra no son válidos"
        }), 400

    nombre = str(data.get("nombre", "")).strip()
    unidad = str(data.get("unidad", "")).strip()

    if not nombre:
        return jsonify({
            "ok": False,
            "mensaje": "El nombre del producto es obligatorio"
        }), 400

    if not unidad:
        return jsonify({
            "ok": False,
            "mensaje": "La unidad es obligatoria"
        }), 400

    try:
        cantidad = parsear_float(data.get("cantidad"), "La cantidad", minimo=0)
        precio = parsear_float(data.get("precio"), "El precio", minimo=0)
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    if cantidad <= 0 or precio <= 0:
        return jsonify({
            "ok": False,
            "mensaje": "La cantidad y el precio deben ser mayores que cero"
        }), 400

    metodo_pago = str(data.get("metodo_pago", "")).strip()
    if metodo_pago not in UBICACIONES_FONDO:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona si la compra se paga en efectivo o banco"
        }), 400

    categoria = normalizar_categoria_inventario(data.get("categoria")) or "Otros"
    bloquear_operacion_fondo()

    producto_existente = Inventario.query.filter_by(
        nombre=nombre
    ).first()

    if producto_existente:
        stock_anterior = producto_existente.stock
        stock_nuevo = stock_anterior + cantidad
        producto_existente.stock += cantidad
        producto_existente.precio_unitario = (
            (
                stock_anterior * producto_existente.precio_unitario +
                precio
            ) / stock_nuevo
            if stock_nuevo > 0
            else 0
        )
        producto_existente.precio_compra = precio
        producto_existente.unidad = unidad
        producto_existente.categoria = normalizar_categoria_inventario(
            producto_existente.categoria
        ) or categoria
        unidad_final = producto_existente.unidad
    else:
        producto_existente = Inventario(
            nombre=nombre,
            stock=cantidad,
            categoria=categoria,
            unidad=unidad,
            precio_compra=precio,
            precio_unitario=precio / cantidad
        )
        db.session.add(producto_existente)
        unidad_final = unidad

    compra = Compra(
        producto=nombre,
        cantidad=cantidad,
        unidad=unidad_final,
        precio=precio,
        metodo_pago=metodo_pago,
        usuario_id=session["usuario_id"]
    )

    db.session.add(compra)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise

    return jsonify({
        "ok": True
    })

@app.route("/api/compras")
def listar_compras():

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

    compras = Compra.query.order_by(
        Compra.fecha.desc()
    ).all()

    return jsonify([
        {
            "fecha": compra.fecha.strftime(
                "%d/%m/%Y %H:%M"
            ),

            "producto": compra.producto,

            "cantidad": compra.cantidad,

            "unidad": compra.unidad,
            "precio": compra.precio,
            "metodo_pago": compra.metodo_pago
        }

        for compra in compras
    ])

@app.route(
    "/api/consumos",
    methods=["POST"]
)
def registrar_consumo():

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
            "mensaje": "Los datos del consumo no son válidos"
        }), 400

    producto = str(data.get("producto", "")).strip()
    motivo = str(data.get("motivo", "")).strip()

    if not producto:
        return jsonify({
            "ok": False,
            "mensaje": "El producto es obligatorio"
        }), 400

    if not motivo:
        return jsonify({
            "ok": False,
            "mensaje": "El motivo es obligatorio"
        }), 400

    try:
        cantidad = parsear_float(data.get("cantidad"), "La cantidad", minimo=0)
    except ValueError as exc:
        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    item = Inventario.query.filter_by(
        nombre=producto
    ).first()

    if not item:
        return jsonify({
            "ok": False,
            "mensaje": "Producto no encontrado en inventario"
        }), 404

    if cantidad > item.stock:
        return jsonify({
            "ok": False,
            "mensaje": "La cantidad consumida supera el stock disponible"
        }), 400

    item.stock -= cantidad

    consumo = Consumo(
        producto=item.nombre,
        cantidad=cantidad,
        unidad=item.unidad,
        motivo=motivo
    )

    db.session.add(consumo)
    db.session.commit()

    return jsonify({
        "ok": True
    })

@app.route("/api/consumos")
def listar_consumos():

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

    consumos = Consumo.query.order_by(
        Consumo.fecha.desc()
    ).all()

    return jsonify([
        {
            "fecha": consumo.fecha.strftime(
                "%d/%m/%Y %H:%M"
            ),

            "producto": consumo.producto,

            "cantidad": consumo.cantidad,

            "unidad": consumo.unidad,

            "motivo": consumo.motivo
        }

        for consumo in consumos
    ])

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

    password = data.get("password")

    if not isinstance(password, str) or len(password) < 6:
        return jsonify({
            "ok": False,
            "mensaje": "La contraseña debe tener al menos 6 caracteres"
        }), 400

    password_hash = generate_password_hash(password)

    usuario = Usuario(
        nombre=nombre.strip(),
        usuario="juanrod.02",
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


@app.route("/logout")
def logout():

    session.clear()

    return redirect(
        "/login"
    )

@app.route("/api/usuarios")
@roles_required("SuperAdmin", "Administrador")
def listar_usuarios():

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

    if "usuario_id" not in session:
        return jsonify({
            "ok": False,
            "mensaje": "Sesión no iniciada"
        }), 401

    if session.get("rol") not in ["SuperAdmin", "Administrador"]:
        return jsonify({
            "ok": False,
            "mensaje": "No autorizado"
        }), 403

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

    if (
        usuario.rol == "SuperAdmin"
        and usuario.activo
        and not activo
        and Usuario.query.filter_by(
            rol="SuperAdmin",
            activo=True
        ).count() <= 1
    ):
        return jsonify({
            "ok": False,
            "mensaje": "No se puede desactivar al último SuperAdmin activo"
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
        ("movimientos de fondo", MovimientoFondo)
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

    if (
        usuario.rol == "SuperAdmin"
        and usuario.activo
        and Usuario.query.filter_by(
            rol="SuperAdmin",
            activo=True
        ).count() <= 1
    ):
        return jsonify({
            "ok": False,
            "mensaje": "No se puede eliminar al último SuperAdmin activo"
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
        and anterior["activo"]
        and (
            usuario.rol != "SuperAdmin"
            or not usuario.activo
        )
        and Usuario.query.filter_by(
            rol="SuperAdmin",
            activo=True
        ).count() <= 1
    ):
        db.session.rollback()
        return jsonify({
            "ok": False,
            "mensaje": "No se puede desactivar ni cambiar el rol del último SuperAdmin activo"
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

    por_pagina = 5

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

    cajas = consulta.order_by(
        Caja.fecha.desc()
    ).offset(
        (pagina - 1) * por_pagina
    ).limit(
        por_pagina
    ).all()

    resultado = []

    for caja in cajas:

        usuario = db.session.get(
            Usuario,
            caja.usuario_id
        )

        ventas_por_metodo = resumen_ventas_caja(caja.id)

        gastos = Gasto.query.filter_by(
            caja_id=caja.id
        ).all()

        total_gastos = sum(
            gasto.valor
            for gasto in gastos
        )

        esperada = (
            caja.apertura +
            ventas_por_metodo["Efectivo"] -
            total_gastos
        )

        resultado.append({
            "id": caja.id,

            "usuario_id": caja.usuario_id,

            "usuario": (
                usuario.usuario
                if usuario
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

            "ventas": ventas_por_metodo["total"],

            "ventas_efectivo":
                ventas_por_metodo["Efectivo"],

            "ventas_transferencia":
                ventas_por_metodo["Transferencia"],

            "ventas_tarjeta":
                ventas_por_metodo["Tarjeta"],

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

            "diferencia": caja.diferencia,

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

    por_pagina = 3

    if pagina_cuentas < 1:

        pagina_cuentas = 1

    consulta_cuentas = Cuenta.query.filter_by(
        caja_id=caja.id,
        estado="confirmada"
    )

    total_cuentas = consulta_cuentas.count()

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

            "productos": productos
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

            "numero_cuentas":
                total_cuentas,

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

    hoy = date.today()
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

    cuentas = Cuenta.query.filter_by(
        usuario_id=session["usuario_id"],
        estado="abierta"
    ).order_by(
        Cuenta.fecha_creacion
    ).all()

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
                    detalle.cantidad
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
    transferencia.fecha_respuesta = datetime.now()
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

    if detalle:

        detalle.cantidad += 1

    else:

        detalle = DetalleCuenta(
            cuenta_id=cuenta.id,
            producto_id=producto.id,
            producto_nombre=producto.nombre,
            precio_unitario=producto.precio,
            cantidad=1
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

        db.session.delete(detalle)

    cuenta.estado = "cancelada"
    cuenta.fecha_cierre = datetime.now()

    db.session.commit()

    return jsonify({
        "ok": True,
        "mensaje": "Cuenta cancelada"
    })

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

    campos_pago = {
        "Efectivo": "pago_efectivo",
        "Transferencia": "pago_transferencia",
        "Tarjeta": "pago_tarjeta"
    }
    importes_pago = {}

    try:
        for metodo, campo in campos_pago.items():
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

    metodos_usados = [
        metodo
        for metodo, campo in campos_pago.items()
        if importes_pago[campo] > 0
    ]
    metodo_pago = (
        metodos_usados[0]
        if len(metodos_usados) == 1
        else "Mixto"
    )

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
                    caja.id
            )

            db.session.add(venta)

    cuenta.estado = "confirmada"
    cuenta.fecha_cierre = datetime.now()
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

@app.route(
    "/api/inventario/compras",
    methods=["POST"]
)
def registrar_compra_inventario():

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
            "mensaje": "Los datos de la compra no son válidos"
        }), 400

    metodo_pago = str(data.get("metodo_pago", "")).strip()
    if metodo_pago not in UBICACIONES_FONDO:
        return jsonify({
            "ok": False,
            "mensaje": "Selecciona si la compra se paga en efectivo o banco"
        }), 400

    tipo_producto = str(
        data.get(
            "tipo_producto",
            ""
        )
    ).strip()

    try:

        cantidad = parsear_float(
            data.get("cantidad", 0),
            "La cantidad",
            minimo=0
        )
        precio_decimal = parsear_decimal_fondo(
            data.get("precio", 0),
            "El precio",
            minimo=Decimal("0.00")
        )
        precio = float(precio_decimal)

    except ValueError as exc:

        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    if cantidad <= 0:

        return jsonify({
            "ok": False,
            "mensaje":
                "La cantidad debe ser mayor que cero"
        }), 400

    if precio <= 0:

        return jsonify({
            "ok": False,
            "mensaje":
                "El precio debe ser mayor que cero"
        }), 400

    bloquear_operacion_fondo()

    if tipo_producto == "existente":

        try:

            inventario_id = int(
                data.get(
                    "inventario_id"
                )
            )

        except (TypeError, ValueError):

            return jsonify({
                "ok": False,
                "mensaje":
                    "Selecciona un producto del inventario"
            }), 400

        item = db.session.get(
            Inventario,
            inventario_id
        )

        if not item:

            return jsonify({
                "ok": False,
                "mensaje":
                    "El producto no existe en el inventario"
            }), 404

        stock_anterior = item.stock
        stock_nuevo = stock_anterior + cantidad
        item.stock = stock_nuevo
        item.precio_unitario = (
            (
                stock_anterior * item.precio_unitario +
                precio
            ) / stock_nuevo
            if stock_nuevo > 0
            else 0
        )

        nombre_producto = item.nombre
        unidad = item.unidad

    elif tipo_producto == "nuevo":

        nombre_producto = str(
            data.get(
                "nombre",
                ""
            )
        ).strip()

        unidad = str(
            data.get(
                "unidad",
                ""
            )
        ).strip()

        categoria = normalizar_categoria_inventario(
            data.get("categoria", "Otros")
        )

        if not nombre_producto:

            return jsonify({
                "ok": False,
                "mensaje":
                    "Escribe el nombre del producto"
            }), 400

        if not unidad:

            return jsonify({
                "ok": False,
                "mensaje":
                    "Selecciona una unidad"
            }), 400

        if categoria is None:

            return jsonify({
                "ok": False,
                "mensaje":
                    "Escribe una categoría de hasta 50 caracteres"
            }), 400

        producto_existente = (
            Inventario.query.filter(
                db.func.lower(
                    Inventario.nombre
                ) == nombre_producto.lower()
            ).first()
        )

        if producto_existente:

            return jsonify({
                "ok": False,
                "mensaje": (
                    "Ese producto ya existe. "
                    "Selecciónalo como producto existente."
                )
            }), 400

        item = Inventario(
            nombre=nombre_producto,
            stock=cantidad,
            categoria=categoria,
            unidad=unidad,
            precio_compra=precio,
            precio_unitario=precio / cantidad
        )

        db.session.add(
            item
        )

    else:

        return jsonify({
            "ok": False,
            "mensaje":
                "Selecciona si el producto es existente o nuevo"
        }), 400

    compra = Compra(
        producto=nombre_producto,
        cantidad=cantidad,
        unidad=unidad,
        precio=precio,
        metodo_pago=metodo_pago,
        usuario_id=session["usuario_id"]
    )

    db.session.add(
        compra
    )

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise

    return jsonify({
        "ok": True,
        "mensaje": "Compra registrada correctamente"
    })

@app.route(
    "/api/inventario/<int:inventario_id>/ajuste",
    methods=["POST"]
)
def ajustar_inventario(
    inventario_id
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

    item = db.session.get(
        Inventario,
        inventario_id
    )

    if not item:

        return jsonify({
            "ok": False,
            "mensaje":
                "Producto de inventario no encontrado"
        }), 404

    data = request.get_json() or {}

    motivo = str(
        data.get(
            "motivo",
            ""
        )
    ).strip()

    categoria = normalizar_categoria_inventario(
        data.get(
            "categoria",
            item.categoria or "Otros"
        )
    )

    if categoria is None:

        return jsonify({
            "ok": False,
            "mensaje":
                "Escribe una categoría de hasta 50 caracteres"
        }), 400

    try:
        stock_nuevo = parsear_float(
            data.get("stock_nuevo"),
            "El nuevo stock",
            minimo=0
        )
        precio_unitario_nuevo = parsear_float(
            data.get("precio_unitario"),
            "El valor unitario",
            minimo=0
        )
    except ValueError as exc:

        return jsonify({
            "ok": False,
            "mensaje": str(exc)
        }), 400

    stock_anterior = item.stock
    precio_unitario_anterior = item.precio_unitario
    anteriores = snapshot_modelo(
        item,
        ("nombre", "categoria", "unidad", "stock", "precio_unitario")
    )

    variacion = (
        stock_nuevo -
        stock_anterior
    )

    precio_cambio = (
        round(precio_unitario_nuevo, 2) !=
        round(precio_unitario_anterior, 2)
    )

    categoria_cambio = (
        categoria != (item.categoria or "Otros")
    )

    if (
        session.get("rol") == "Administrador"
        and categoria_cambio
    ):
        return jsonify({
            "ok": False,
            "mensaje": "Los administradores solo pueden ajustar existencias y el precio unitario"
        }), 403

    if variacion == 0 and not categoria_cambio and not precio_cambio:

        return jsonify({
            "ok": False,
            "mensaje":
                "No hay cambios para guardar"
        }), 400

    if variacion != 0 or precio_cambio:

        if not motivo:

            return jsonify({
                "ok": False,
                "mensaje":
                    "Debes indicar el motivo del ajuste de stock o precio"
            }), 400

        ajuste = AjusteInventario(
            inventario_id=item.id,
            producto=item.nombre,
            stock_anterior=stock_anterior,
            stock_nuevo=stock_nuevo,
            precio_unitario_anterior=precio_unitario_anterior,
            precio_unitario_nuevo=precio_unitario_nuevo,
            variacion=variacion,
            unidad=item.unidad,
            motivo=motivo,
            usuario_id=session["usuario_id"]
        )

        db.session.add(ajuste)
        item.stock = stock_nuevo

    item.categoria = categoria
    item.precio_unitario = precio_unitario_nuevo
    registrar_auditoria(
        "inventario",
        item.id,
        "ajustar",
        anteriores=anteriores,
        nuevos=snapshot_modelo(
            item,
            ("nombre", "categoria", "unidad", "stock", "precio_unitario")
        ),
        motivo=motivo or None
    )

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("No se pudo guardar el ajuste de inventario")
        return jsonify({
            "ok": False,
            "mensaje": "No se pudo guardar el ajuste de inventario"
        }), 500

    return jsonify({
        "ok": True,
        "mensaje": (
            "Inventario actualizado correctamente"
            if variacion != 0 or precio_cambio
            else "Categoría actualizada correctamente"
        )
    })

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

    pagina = request.args.get(
        "pagina",
        default=1,
        type=int
    )

    por_pagina = 10

    categoria_inventario = func.coalesce(
        Inventario.categoria,
        literal("Otros")
    )

    compras = db.session.query(
        Compra.id.label("id"),
        Compra.fecha.label("fecha"),
        Compra.producto.label("producto"),
        Compra.cantidad.label("variacion"),
        Compra.unidad.label("unidad"),
        literal("Entrada").label("tipo"),
        literal("aumento").label("movimiento"),
        literal("Compra registrada").label("motivo"),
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
        movimientos=resultado,
        categorias=categorias,
        categoria_actual=categoria_actual,
        movimiento_actual=movimiento_actual,
        pagina_actual=pagina,
        total_paginas=total_paginas,
        total_registros=total_registros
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
            if fecha_fin == date.today()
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
        "saldo_historico": valor_json_fondo(saldos_actuales["total"]),
        "ventas_periodo": valor_json_fondo(movimientos_periodo["ventas"]),
        "ventas_sin_clasificar_periodo": valor_json_fondo(
            movimientos_periodo["ventas_sin_clasificar"]
        ),
        "salidas_periodo": valor_json_fondo(movimientos_periodo["salidas"]),
        "saldo_periodo": valor_json_fondo(
            movimientos_periodo["ventas"] -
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
        detalle_columna
    ):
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
            detalle_columna.label("detalle")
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
        Usuario.usuario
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
            usuario
        ) = movimiento
        detalle = detalle_movimiento or ""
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
            "detalle": detalle
        })

    return jsonify({
        "ok": True,
        "movimientos": resultado,
        "categorias": tuple(dict.fromkeys(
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

if __name__ == "__main__":
    app.run(
        debug=os.environ.get(
            "FLASK_DEBUG",
            ""
        ).lower() == "true"
    )
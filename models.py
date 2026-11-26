from flask_sqlalchemy import SQLAlchemy
from hora_negocio import ahora_negocio
from sqlalchemy import JSON

db = SQLAlchemy()

# Keep monetary columns Float for this additive release. A separate migration
# to Numeric(14, 2) should cover Venta.precio, Gasto.valor, Caja's opening and
# closing amounts, Cuenta's payment/change amounts, Compra.precio,
# MovimientoFondo.valor, TransferenciaFondo.valor, and ConciliacionFondo amounts.

class Producto(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    nombre = db.Column(
        db.String(100),
        nullable=False
    )

    precio = db.Column(
        db.Float,
        nullable=False
    )

    categoria = db.Column(
        db.String(50),
        nullable=False,
        default="Otros"
    )

    activo = db.Column(
        db.Boolean,
        default=True
    )

    # URL pública en Supabase Storage, generada siempre por el backend.
    imagen_url = db.Column(
        db.String(500),
        nullable=True
    )

    # Disponibilidad para la venta (ver migrations/
    # 2026_11_25_disponibilidad_productos.sql). Ilimitado por defecto; con
    # cantidad, las unidades se reservan al añadirlas a una cuenta.
    # No tiene relación con el Inventario de bodega.
    ilimitado = db.Column(
        db.Boolean,
        nullable=False,
        default=True,
        server_default=db.true()
    )

    cantidad_disponible = db.Column(
        db.Integer,
        db.CheckConstraint(
            "cantidad_disponible >= 0",
            name="ck_producto_cantidad_disponible_no_negativa"
        ),
        nullable=False,
        default=0,
        server_default="0"
    )

    # Si es TRUE, lo no vendido no pasa al día siguiente: la cantidad
    # empieza cada día en 0 (ver asegurar_disponibilidad_del_dia en app.py).
    reinicio_diario = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        server_default=db.false()
    )

    # Día (hora local del negocio) al que corresponde cantidad_disponible.
    fecha_disponibilidad = db.Column(
        db.Date,
        nullable=True
    )


class MovimientoDisponibilidad(db.Model):
    """Cambios manuales de la disponibilidad y reinicios diarios.

    Las reservas y devoluciones por cuentas no se registran aquí: ya
    constan en las propias cuentas.
    """

    __tablename__ = "movimiento_disponibilidad"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    producto_id = db.Column(
        db.Integer,
        db.ForeignKey("producto.id"),
        nullable=False,
        index=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    # Nulo en los reinicios diarios automáticos.
    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=True
    )

    # "fijar", "reponer", "cambio_modo" o "reinicio_diario".
    tipo = db.Column(
        db.String(20),
        nullable=False
    )

    cantidad_anterior = db.Column(
        db.Integer,
        nullable=False
    )

    cantidad_nueva = db.Column(
        db.Integer,
        nullable=False
    )

    motivo = db.Column(
        db.String(250),
        nullable=True
    )


class AvisoDisponibilidad(db.Model):
    """Aviso a administración de que un producto se agotó o quedan pocas.

    Como máximo uno SIN RESOLVER por producto (índice único parcial): si
    llega otro, se actualiza el abierto (veces_avisado, último aviso).
    """

    __tablename__ = "aviso_disponibilidad"
    __table_args__ = (
        db.Index(
            "ux_aviso_disponibilidad_abierto",
            "producto_id",
            unique=True,
            sqlite_where=db.text("resuelto = 0"),
            postgresql_where=db.text("resuelto = FALSE")
        ),
    )

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    producto_id = db.Column(
        db.Integer,
        db.ForeignKey("producto.id"),
        nullable=False,
        index=True
    )

    # "agotado" o "pocas_unidades".
    motivo = db.Column(
        db.String(20),
        nullable=False
    )

    # "automatico" (una venta lo dejó en 0) o "cajero" (aviso manual).
    origen = db.Column(
        db.String(20),
        nullable=False
    )

    cantidad_al_avisar = db.Column(
        db.Integer,
        nullable=False
    )

    creado_por_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=True
    )

    fecha_creacion = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    veces_avisado = db.Column(
        db.Integer,
        nullable=False,
        default=1,
        server_default="1"
    )

    # Nulo si el último aviso fue automático.
    ultimo_aviso_por_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=True
    )

    fecha_ultimo_aviso = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    resuelto = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        server_default=db.false()
    )

    resuelto_por_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=True
    )

    fecha_resolucion = db.Column(
        db.DateTime,
        nullable=True
    )

    # "repuesto", "descartado" o "automatico".
    resolucion = db.Column(
        db.String(20),
        nullable=True
    )

class Venta(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    producto = db.Column(
        db.String(100),
        nullable=False
    )

    precio = db.Column(
        db.Float,
        nullable=False
    )

    metodo_pago = db.Column(
        db.String(20),
        nullable=False,
        default="Efectivo"
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )

    caja_id = db.Column(
        db.Integer,
        db.ForeignKey("caja.id"),
        nullable=False
    )

    # Cuenta cobrada que generó la venta (metodo_pago "Cuenta").
    # NULL en ventas directas antiguas y en las que no se pudieron
    # asociar de forma inequívoca al migrar.
    cuenta_id = db.Column(
        db.Integer,
        db.ForeignKey("cuenta.id"),
        nullable=True,
        index=True
    )

class Gasto(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    concepto = db.Column(
        db.String(200),
        nullable=False
    )

    categoria = db.Column(
        db.String(50),
        nullable=False,
        default="Otros"
    )

    valor = db.Column(
        db.Float,
        nullable=False
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )

    caja_id = db.Column(
        db.Integer,
        db.ForeignKey("caja.id"),
        nullable=False
    )

class Caja(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio
    )

    fecha_cierre = db.Column(
    db.DateTime,
    nullable=True
)

    apertura = db.Column(
        db.Float,
        nullable=False
    )

    cierre_real = db.Column(
        db.Float,
        nullable=True
    )

    cierre_efectivo = db.Column(
        db.Float,
        nullable=True
    )

    cierre_transferencia = db.Column(
        db.Float,
        nullable=True
    )

    cierre_tarjeta = db.Column(
        db.Float,
        nullable=True
    )

    # Conteos del efectivo por denominaciones: {"100000": 2, "500": 3, ...}.
    # NULL en las cajas anteriores al conteo por denominaciones.
    apertura_desglose_efectivo = db.Column(
        JSON,
        nullable=True
    )

    cierre_desglose_efectivo = db.Column(
        JSON,
        nullable=True
    )

    diferencia = db.Column(
        db.Float,
        nullable=True
    )

    abierta = db.Column(
        db.Boolean,
        default=True
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )

class Inventario(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    nombre = db.Column(
        db.String(100),
        nullable=False
    )

    stock = db.Column(
        db.Float,
        default=0
    )

    categoria = db.Column(
        db.String(50),
        nullable=False,
        default="Otros"
    )

    unidad = db.Column(
        db.String(20),
        default="und"
    )

    precio_compra = db.Column(
        db.Float,
        default=0
    )

    precio_unitario = db.Column(
        db.Float,
        nullable=False,
        default=0
    )

    activo = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    archivado = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

class Compra(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    producto = db.Column(
        db.String(100),
        nullable=False
    )

    cantidad = db.Column(
        db.Float,
        nullable=False
    )

    unidad = db.Column(
        db.String(20),
        nullable=False
    )

    precio = db.Column(
        db.Float,
        nullable=False
    )

    metodo_pago = db.Column(
        db.String(20),
        nullable=False,
        default="Sin clasificar",
        server_default="Sin clasificar"
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=True
    )

    # Compra con varias líneas y comprobante. Cada línea sigue siendo una
    # fila Compra (stock, Fondo e informes no cambian); las compras antiguas
    # quedan con NULL y se muestran como compras de una línea.
    compra_documento_id = db.Column(
        db.Integer,
        db.ForeignKey("compra_documento.id"),
        nullable=True,
        index=True
    )

    # Artículo al que sumó la línea y su precio unitario justo antes de
    # esta compra (para deshacer el costo promedio si se anula). Vacíos en
    # las compras anteriores a estas columnas.
    inventario_id = db.Column(
        db.Integer,
        db.ForeignKey("inventario.id"),
        nullable=True
    )
    precio_unitario_anterior = db.Column(db.Float, nullable=True)


class CompraDocumento(db.Model):
    """Cabecera de una compra de inventario (una factura del proveedor)."""

    __tablename__ = "compra_documento"

    id = db.Column(db.Integer, primary_key=True)

    # Fecha de la compra (hora del negocio). Las líneas Compra llevan la
    # misma fecha para que el Fondo y los informes por periodo cuadren.
    fecha = db.Column(db.DateTime, default=ahora_negocio, nullable=False)

    proveedor = db.Column(db.String(120), nullable=True)
    numero_factura = db.Column(db.String(60), nullable=True)
    metodo_pago = db.Column(db.String(20), nullable=False)
    total = db.Column(db.Numeric(14, 2), nullable=False)
    observaciones = db.Column(db.Text, nullable=True)

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )

    fecha_registro = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    # "vigente" o "anulada". Una compra anulada no se borra: deja de contar
    # en el Fondo, el stock y los informes, y conserva sus comprobantes.
    estado = db.Column(
        db.String(20),
        nullable=False,
        default="vigente",
        server_default="vigente"
    )
    fecha_anulacion = db.Column(db.DateTime, nullable=True)
    anulada_por_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=True
    )
    motivo_anulacion = db.Column(db.String(250), nullable=True)


class CompraComprobante(db.Model):
    """Foto o PDF de la factura de una compra (archivo en Storage)."""

    __tablename__ = "compra_comprobante"

    id = db.Column(db.Integer, primary_key=True)

    compra_documento_id = db.Column(
        db.Integer,
        db.ForeignKey("compra_documento.id"),
        nullable=False,
        index=True
    )

    # Ruta dentro del bucket: facturas/{año}/{mes}/{uuid}.{ext}
    ruta = db.Column(db.String(255), nullable=False)
    # URL con la que se abre (pública del bucket, o local en desarrollo).
    url = db.Column(db.String(500), nullable=False)
    tipo_mime = db.Column(db.String(50), nullable=False)
    tamano_bytes = db.Column(db.Integer, nullable=False)
    nombre_original = db.Column(db.String(255), nullable=True)

    fecha_subida = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )


class AjusteInventario(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    inventario_id = db.Column(
        db.Integer,
        db.ForeignKey("inventario.id"),
        nullable=False
    )

    producto = db.Column(
        db.String(100),
        nullable=False
    )

    stock_anterior = db.Column(
        db.Float,
        nullable=False
    )

    stock_nuevo = db.Column(
        db.Float,
        nullable=False
    )

    precio_unitario_anterior = db.Column(
        db.Float,
        nullable=True
    )

    precio_unitario_nuevo = db.Column(
        db.Float,
        nullable=True
    )

    variacion = db.Column(
        db.Float,
        nullable=False
    )

    unidad = db.Column(
        db.String(20),
        nullable=False
    )

    # Comentario libre del ajuste (antes era el único "motivo"). Puede ir
    # vacío al bajar el stock.
    motivo = db.Column(
        db.String(250),
        nullable=False
    )

    # Motivo controlado: conteo_fisico, merma_vencimiento, dano,
    # consumo_interno, correccion_error o carga_inicial. Los ajustes
    # anteriores a esta columna quedan como "anterior".
    tipo_motivo = db.Column(
        db.String(30),
        nullable=False,
        default="anterior",
        server_default="anterior"
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )

class ConteoInventario(db.Model):
    """Conteo físico del inventario (cada ~15 días).

    Mientras está en "borrador" se van guardando las cantidades contadas;
    al aplicarlo se crean los ajustes "conteo_fisico" y se guardan los
    totales del periodo desde el conteo aplicado anterior.
    """

    __tablename__ = "conteo_inventario"
    __table_args__ = (
        # Como máximo un conteo en borrador a la vez.
        db.Index(
            "ux_conteo_inventario_borrador",
            "estado",
            unique=True,
            sqlite_where=db.text("estado = 'borrador'"),
            postgresql_where=db.text("estado = 'borrador'")
        ),
        # No hay dos conteos aplicados de la misma quincena.
        db.Index(
            "ux_conteo_inventario_quincena_aplicada",
            "anio",
            "mes",
            "quincena",
            unique=True,
            sqlite_where=db.text("estado = 'aplicado'"),
            postgresql_where=db.text("estado = 'aplicado'")
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    estado = db.Column(db.String(20), nullable=False, default="borrador")
    # Quincena a la que pertenece (calendario fijo: corte el 15 y el
    # último día del mes). Vacía en los conteos anteriores al calendario.
    anio = db.Column(db.Integer, nullable=True)
    mes = db.Column(db.Integer, nullable=True)
    quincena = db.Column(db.Integer, nullable=True)  # 1 | 2
    fecha_inicio = db.Column(db.DateTime, nullable=False, default=ahora_negocio)
    fecha_aplicacion = db.Column(db.DateTime, nullable=True)
    usuario_inicio_id = db.Column(
        db.Integer, db.ForeignKey("usuario.id"), nullable=False
    )
    usuario_aplicacion_id = db.Column(
        db.Integer, db.ForeignKey("usuario.id"), nullable=True
    )
    periodo_desde = db.Column(db.DateTime, nullable=True)
    periodo_hasta = db.Column(db.DateTime, nullable=True)
    comentario = db.Column(db.String(500), nullable=True)
    # Conteo inicial (el primero que se aplica): carga lo que ya había en
    # bodega, con precios y artículos nuevos.
    inicial = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        server_default=db.text("false")
    )

    # Totales del periodo, guardados al aplicar. En el primer conteo
    # valor_inicial, consumo y porcentaje_consumo quedan vacíos.
    valor_inicial = db.Column(db.Numeric(14, 2), nullable=True)
    compras_periodo = db.Column(db.Numeric(14, 2), nullable=True)
    ajustes_periodo = db.Column(db.Numeric(14, 2), nullable=True)
    valor_final = db.Column(db.Numeric(14, 2), nullable=True)
    consumo = db.Column(db.Numeric(14, 2), nullable=True)
    ventas_periodo = db.Column(db.Numeric(14, 2), nullable=True)
    porcentaje_consumo = db.Column(db.Numeric(7, 2), nullable=True)


class ConteoInventarioLinea(db.Model):

    __tablename__ = "conteo_inventario_linea"
    __table_args__ = (
        db.UniqueConstraint(
            "conteo_id",
            "inventario_id",
            name="uq_conteo_inventario_linea_producto"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    conteo_id = db.Column(
        db.Integer,
        db.ForeignKey("conteo_inventario.id"),
        nullable=False,
        index=True
    )
    inventario_id = db.Column(
        db.Integer, db.ForeignKey("inventario.id"), nullable=False
    )
    # Vacía mientras no se ha contado.
    cantidad_contada = db.Column(db.Float, nullable=True)
    # Cuándo y quién la contó (para avisar de compras posteriores).
    fecha_conteo = db.Column(db.DateTime, nullable=True)
    usuario_conteo_id = db.Column(
        db.Integer, db.ForeignKey("usuario.id"), nullable=True
    )
    # Solo en el conteo inicial: precio por unidad de los artículos que no
    # tenían precio (obligatorio si se contó más de 0).
    precio_unitario_contado = db.Column(db.Float, nullable=True)
    # Al aplicar.
    stock_sistema = db.Column(db.Float, nullable=True)
    precio_unitario = db.Column(db.Float, nullable=True)
    diferencia = db.Column(db.Float, nullable=True)


class ConteoInventarioArticulo(db.Model):
    """Artículo que ya estaba en bodega y se añade en el conteo inicial.

    El artículo de inventario se crea al aplicar el conteo.
    """

    __tablename__ = "conteo_inventario_articulo"

    id = db.Column(db.Integer, primary_key=True)
    conteo_id = db.Column(
        db.Integer,
        db.ForeignKey("conteo_inventario.id"),
        nullable=False,
        index=True
    )
    nombre = db.Column(db.String(100), nullable=False)
    categoria = db.Column(db.String(50), nullable=False)
    unidad = db.Column(db.String(20), nullable=False)
    cantidad = db.Column(db.Float, nullable=False)
    precio_unitario = db.Column(db.Float, nullable=False)
    usuario_id = db.Column(
        db.Integer, db.ForeignKey("usuario.id"), nullable=False
    )
    fecha = db.Column(db.DateTime, nullable=False, default=ahora_negocio)
    # Artículo creado al aplicar.
    inventario_id = db.Column(
        db.Integer, db.ForeignKey("inventario.id"), nullable=True
    )


class Consumo(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio
    )

    producto = db.Column(
        db.String(100),
        nullable=False
    )

    cantidad = db.Column(
        db.Float,
        nullable=False
    )

    unidad = db.Column(
        db.String(20),
        nullable=False
    )

    motivo = db.Column(
        db.String(200),
        nullable=False
    )

class Usuario(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    nombre = db.Column(
        db.String(100),
        nullable=False,
        default="",
        server_default=""
    )

    usuario = db.Column(
        db.String(100),
        unique=True,
        nullable=False
    )

    password_hash = db.Column(
        db.String(255),
        nullable=False
    )

    rol = db.Column(
        db.String(50),
        nullable=False
    )

    activo = db.Column(
        db.Boolean,
        default=True
    )

    archivado = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )


class Auditoria(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    usuario_id = db.Column(
        db.Integer,
        nullable=False
    )

    fecha = db.Column(
        db.DateTime,
        nullable=False,
        default=ahora_negocio
    )

    entidad = db.Column(
        db.String(80),
        nullable=False
    )

    entidad_id = db.Column(
        db.String(80),
        nullable=False
    )

    accion = db.Column(
        db.String(40),
        nullable=False
    )

    valores_anteriores = db.Column(
        JSON,
        nullable=True
    )

    valores_nuevos = db.Column(
        JSON,
        nullable=True
    )

    motivo = db.Column(
        db.String(250),
        nullable=True
    )


# Listado de la Auditoría (más recientes primero). También lo crea
# migrations/2026_05_03_superadmin_crud.sql y el arranque de la app.
db.Index(
    "ix_auditoria_fecha_id",
    Auditoria.fecha.desc(),
    Auditoria.id.desc()
)


class VersionSesionUsuario(db.Model):

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        primary_key=True
    )

    token = db.Column(
        db.String(64),
        nullable=False
    )

class Cuenta(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    nombre = db.Column(
        db.String(100),
        nullable=False
    )

    estado = db.Column(
        db.String(20),
        nullable=False,
        default="abierta"
    )

    fecha_creacion = db.Column(
        db.DateTime,
        default=ahora_negocio
    )

    fecha_cierre = db.Column(
        db.DateTime,
        nullable=True
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )

    caja_id = db.Column(
    db.Integer,
    db.ForeignKey("caja.id"),
    nullable=True
    )

    metodo_pago = db.Column(
        db.String(20),
        nullable=True
    )

    pago_efectivo = db.Column(
        db.Float,
        nullable=True
    )

    pago_transferencia = db.Column(
        db.Float,
        nullable=True
    )

    pago_tarjeta = db.Column(
        db.Float,
        nullable=True
    )

    efectivo_recibido = db.Column(
        db.Float,
        nullable=True
    )

    cambio_devuelto = db.Column(
        db.Float,
        nullable=True
    )

    # Anulación de un cobro confirmado (estado "anulada").
    fecha_anulacion = db.Column(
        db.DateTime,
        nullable=True
    )

    anulada_por_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=True
    )

    motivo_anulacion = db.Column(
        db.String(250),
        nullable=True
    )


class TransferenciaCuenta(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    cuenta_id = db.Column(
        db.Integer,
        db.ForeignKey("cuenta.id"),
        nullable=False
    )

    remitente_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )

    destinatario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )

    estado = db.Column(
        db.String(20),
        nullable=False,
        default="pendiente"
    )

    fecha_solicitud = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    fecha_respuesta = db.Column(
        db.DateTime,
        nullable=True
    )


class DetalleCuenta(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    cuenta_id = db.Column(
        db.Integer,
        db.ForeignKey("cuenta.id"),
        nullable=False
    )

    producto_id = db.Column(
        db.Integer,
        db.ForeignKey("producto.id"),
        nullable=False
    )

    producto_nombre = db.Column(
        db.String(100),
        nullable=False
    )

    precio_unitario = db.Column(
        db.Float,
        nullable=False
    )

    cantidad = db.Column(
        db.Integer,
        nullable=False,
        default=1
    )

    # Día (hora del negocio) de la última reserva de unidades de la línea.
    # Con reinicio diario, lo reservado antes de hoy no se devuelve al
    # quitarlo. NULL (líneas antiguas) cuenta como de hoy.
    fecha_reserva = db.Column(
        db.Date,
        nullable=True
    )

class MovimientoFondo(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    concepto = db.Column(
        db.String(200),
        nullable=False
    )

    categoria = db.Column(
        db.String(50),
        nullable=False
    )

    valor = db.Column(
        db.Float,
        nullable=False
    )

    origen_fondo = db.Column(
        db.String(20),
        nullable=False,
        default="Efectivo",
        server_default="Efectivo"
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )


class EntradaFondo(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    concepto = db.Column(
        db.String(200),
        nullable=False
    )

    categoria = db.Column(
        db.String(50),
        nullable=False
    )

    valor = db.Column(
        db.Float,
        nullable=False
    )

    destino_fondo = db.Column(
        db.String(20),
        nullable=False
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )


class TransferenciaFondo(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    origen = db.Column(
        db.String(20),
        nullable=False
    )

    destino = db.Column(
        db.String(20),
        nullable=False
    )

    valor = db.Column(
        db.Float,
        nullable=False
    )

    concepto = db.Column(
        db.String(200),
        nullable=False
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )


class ConciliacionFondo(db.Model):

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    fecha = db.Column(
        db.DateTime,
        default=ahora_negocio,
        nullable=False
    )

    efectivo_calculado = db.Column(
        db.Float,
        nullable=False
    )

    efectivo_real = db.Column(
        db.Float,
        nullable=False
    )

    diferencia_efectivo = db.Column(
        db.Float,
        nullable=False
    )

    banco_calculado = db.Column(
        db.Float,
        nullable=False
    )

    banco_real = db.Column(
        db.Float,
        nullable=False
    )

    diferencia_banco = db.Column(
        db.Float,
        nullable=False
    )

    motivo = db.Column(
        db.String(250),
        nullable=False
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey("usuario.id"),
        nullable=False
    )
-- Compras de inventario con varias líneas y comprobante (foto o PDF).
-- compra_documento es la cabecera (proveedor, factura, método de pago y
-- total); cada línea sigue siendo una fila de compra, que ahora apunta a su
-- documento. Las compras antiguas quedan con compra_documento_id NULL.
-- Los archivos van al bucket "facturas" de Supabase Storage; aquí solo se
-- guarda su ruta y su URL.
-- Idempotente: se puede ejecutar varias veces. La app también crea las
-- tablas y la columna sola al arrancar si faltan.

CREATE TABLE IF NOT EXISTS compra_documento (
    id SERIAL PRIMARY KEY,
    -- Hora local del negocio, como el resto de fechas (la app la rellena).
    fecha TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'America/Bogota'),
    proveedor VARCHAR(120),
    numero_factura VARCHAR(60),
    metodo_pago VARCHAR(20) NOT NULL,       -- 'Efectivo' | 'Banco'
    total NUMERIC(14, 2) NOT NULL,
    observaciones TEXT,
    usuario_id INTEGER NOT NULL REFERENCES usuario(id),
    fecha_registro TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'America/Bogota')
);

CREATE TABLE IF NOT EXISTS compra_comprobante (
    id SERIAL PRIMARY KEY,
    compra_documento_id INTEGER NOT NULL REFERENCES compra_documento(id),
    ruta VARCHAR(255) NOT NULL,             -- facturas/{año}/{mes}/{uuid}.{ext}
    url VARCHAR(500) NOT NULL,
    tipo_mime VARCHAR(50) NOT NULL,
    tamano_bytes INTEGER NOT NULL,
    nombre_original VARCHAR(255),
    fecha_subida TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'America/Bogota')
);

CREATE INDEX IF NOT EXISTS ix_compra_comprobante_compra_documento_id
    ON compra_comprobante (compra_documento_id);

ALTER TABLE compra
    ADD COLUMN IF NOT EXISTS compra_documento_id INTEGER
    REFERENCES compra_documento(id);

CREATE INDEX IF NOT EXISTS ix_compra_compra_documento_id
    ON compra (compra_documento_id);

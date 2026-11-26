-- Inventario simplificado: el stock entra solo por compras y se corrige con
-- el conteo quincenal. Compras anulables (SuperAdmin) y conteo inicial con
-- precios y artículos añadidos.
-- Idempotente: se puede ejecutar varias veces. La app también crea la tabla
-- y las columnas sola al arrancar si faltan.

-- Anulación de compras: el documento no se borra.
ALTER TABLE compra_documento
    ADD COLUMN IF NOT EXISTS estado VARCHAR(20) NOT NULL DEFAULT 'vigente';  -- vigente | anulada
ALTER TABLE compra_documento
    ADD COLUMN IF NOT EXISTS fecha_anulacion TIMESTAMP;
ALTER TABLE compra_documento
    ADD COLUMN IF NOT EXISTS anulada_por_id INTEGER REFERENCES usuario(id);
ALTER TABLE compra_documento
    ADD COLUMN IF NOT EXISTS motivo_anulacion VARCHAR(250);

-- Cada línea de compra recuerda su artículo y el precio unitario que tenía
-- antes de la compra (para deshacer el costo promedio al anular).
ALTER TABLE compra
    ADD COLUMN IF NOT EXISTS inventario_id INTEGER REFERENCES inventario(id);
ALTER TABLE compra
    ADD COLUMN IF NOT EXISTS precio_unitario_anterior DOUBLE PRECISION;

-- Conteo inicial.
ALTER TABLE conteo_inventario
    ADD COLUMN IF NOT EXISTS inicial BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE conteo_inventario_linea
    ADD COLUMN IF NOT EXISTS precio_unitario_contado DOUBLE PRECISION;

CREATE TABLE IF NOT EXISTS conteo_inventario_articulo (
    id SERIAL PRIMARY KEY,
    conteo_id INTEGER NOT NULL REFERENCES conteo_inventario(id),
    nombre VARCHAR(100) NOT NULL,
    categoria VARCHAR(50) NOT NULL,
    unidad VARCHAR(20) NOT NULL,
    cantidad DOUBLE PRECISION NOT NULL,
    precio_unitario DOUBLE PRECISION NOT NULL,
    usuario_id INTEGER NOT NULL REFERENCES usuario(id),
    fecha TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'America/Bogota'),
    inventario_id INTEGER REFERENCES inventario(id)   -- al aplicar
);

CREATE INDEX IF NOT EXISTS ix_conteo_inventario_articulo_conteo_id
    ON conteo_inventario_articulo (conteo_id);

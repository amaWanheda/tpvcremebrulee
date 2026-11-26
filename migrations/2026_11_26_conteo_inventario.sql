-- Inventario, parte 2: conteo periódico y motivos controlados de ajuste.
-- Idempotente: se puede ejecutar varias veces. La app también crea las
-- tablas y la columna sola al arrancar si faltan.

-- Motivo controlado de cada ajuste. Los ajustes antiguos quedan como
-- 'anterior' ("Otro (anterior)"); su texto libre pasa a ser el comentario.
ALTER TABLE ajuste_inventario
    ADD COLUMN IF NOT EXISTS tipo_motivo VARCHAR(30) NOT NULL DEFAULT 'anterior';

CREATE TABLE IF NOT EXISTS conteo_inventario (
    id SERIAL PRIMARY KEY,
    estado VARCHAR(20) NOT NULL DEFAULT 'borrador',   -- borrador | aplicado | cancelado
    -- Hora local del negocio, como el resto de fechas (la app la rellena).
    fecha_inicio TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'America/Bogota'),
    fecha_aplicacion TIMESTAMP,
    usuario_inicio_id INTEGER NOT NULL REFERENCES usuario(id),
    usuario_aplicacion_id INTEGER REFERENCES usuario(id),
    periodo_desde TIMESTAMP,
    periodo_hasta TIMESTAMP,
    comentario VARCHAR(500),
    -- Totales del periodo, guardados al aplicar (vacíos en el primer conteo
    -- los que dependen del valor inicial).
    valor_inicial NUMERIC(14, 2),
    compras_periodo NUMERIC(14, 2),
    ajustes_periodo NUMERIC(14, 2),
    valor_final NUMERIC(14, 2),
    consumo NUMERIC(14, 2),
    ventas_periodo NUMERIC(14, 2),
    porcentaje_consumo NUMERIC(7, 2)
);

-- Como máximo un conteo en borrador a la vez.
CREATE UNIQUE INDEX IF NOT EXISTS ux_conteo_inventario_borrador
    ON conteo_inventario (estado)
    WHERE estado = 'borrador';

CREATE TABLE IF NOT EXISTS conteo_inventario_linea (
    id SERIAL PRIMARY KEY,
    conteo_id INTEGER NOT NULL REFERENCES conteo_inventario(id),
    inventario_id INTEGER NOT NULL REFERENCES inventario(id),
    cantidad_contada DOUBLE PRECISION,       -- vacía mientras no se cuenta
    fecha_conteo TIMESTAMP,
    usuario_conteo_id INTEGER REFERENCES usuario(id),
    stock_sistema DOUBLE PRECISION,          -- al aplicar
    precio_unitario DOUBLE PRECISION,        -- al aplicar
    diferencia DOUBLE PRECISION,             -- al aplicar
    CONSTRAINT uq_conteo_inventario_linea_producto UNIQUE (conteo_id, inventario_id)
);

CREATE INDEX IF NOT EXISTS ix_conteo_inventario_linea_conteo_id
    ON conteo_inventario_linea (conteo_id);

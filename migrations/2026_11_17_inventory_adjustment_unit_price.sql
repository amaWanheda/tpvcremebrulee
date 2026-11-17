ALTER TABLE ajuste_inventario
    ADD COLUMN IF NOT EXISTS precio_unitario_anterior DOUBLE PRECISION;

ALTER TABLE ajuste_inventario
    ADD COLUMN IF NOT EXISTS precio_unitario_nuevo DOUBLE PRECISION;

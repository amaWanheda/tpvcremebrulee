-- Conteo de inventario con calendario quincenal fijo: cortes el día 15 y el
-- último día del mes. Cada conteo pertenece a una quincena (anio, mes, 1|2).
-- Idempotente: se puede ejecutar varias veces. La app también crea las
-- columnas y el índice sola al arrancar si faltan.
-- Los conteos aplicados antes de este cambio quedan sin quincena: la app la
-- deduce de su fecha de aplicación (el corte más cercano).

ALTER TABLE conteo_inventario
    ADD COLUMN IF NOT EXISTS anio INTEGER;
ALTER TABLE conteo_inventario
    ADD COLUMN IF NOT EXISTS mes INTEGER;
ALTER TABLE conteo_inventario
    ADD COLUMN IF NOT EXISTS quincena INTEGER;  -- 1 | 2

-- No puede haber dos conteos aplicados de la misma quincena (índice parcial:
-- los borradores y cancelados no cuentan; las filas sin quincena tampoco,
-- porque NULL no se repite en un índice único).
CREATE UNIQUE INDEX IF NOT EXISTS ux_conteo_inventario_quincena_aplicada
    ON conteo_inventario (anio, mes, quincena)
    WHERE estado = 'aplicado';

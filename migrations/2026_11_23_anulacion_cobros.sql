-- Anulación de cobros confirmados (PostgreSQL / Supabase).
-- Idempotente: se puede ejecutar varias veces.
-- La app también añade las columnas sola al arrancar y, si crea
-- venta.cuenta_id, ejecuta el mismo relleno en Python
-- (rellenar_cuenta_id_ventas en app.py).

-- 1. Datos de la anulación en la cuenta (estado pasa a 'anulada').
ALTER TABLE cuenta
    ADD COLUMN IF NOT EXISTS fecha_anulacion TIMESTAMP;
ALTER TABLE cuenta
    ADD COLUMN IF NOT EXISTS anulada_por_id INTEGER REFERENCES usuario(id);
ALTER TABLE cuenta
    ADD COLUMN IF NOT EXISTS motivo_anulacion VARCHAR(250);

-- 2. Cuenta que generó cada venta (las nuevas lo guardan al confirmar).
ALTER TABLE venta
    ADD COLUMN IF NOT EXISTS cuenta_id INTEGER REFERENCES cuenta(id);
CREATE INDEX IF NOT EXISTS ix_venta_cuenta_id ON venta (cuenta_id);

-- 3. Relleno best-effort de ventas antiguas. Solo se asocia una venta
--    cuando la coincidencia es inequívoca:
--    a) venta con metodo_pago 'Cuenta', sin cuenta_id y de la misma caja;
--    b) fecha de la venta entre 2 s antes y 10 s después de
--       cuenta.fecha_cierre (confirmar_cuenta crea las ventas en el mismo
--       instante en que cierra la cuenta);
--    c) ninguna de esas ventas cae también en la ventana de otra cuenta;
--    d) los productos, precios y unidades de las ventas coinciden
--       exactamente con los detalles de la cuenta (ni sobra ni falta nada).
--    Si algo no encaja, la venta se queda con cuenta_id NULL.
WITH cuentas_objetivo AS (
    SELECT c.id, c.caja_id, c.fecha_cierre
    FROM cuenta c
    WHERE c.estado IN ('confirmada', 'anulada')
      AND c.fecha_cierre IS NOT NULL
      AND c.caja_id IS NOT NULL
),
candidatas AS (
    SELECT co.id AS cuenta_id, v.id AS venta_id, v.producto, v.precio
    FROM cuentas_objetivo co
    JOIN venta v
      ON v.caja_id = co.caja_id
     AND v.metodo_pago = 'Cuenta'
     AND v.cuenta_id IS NULL
     AND v.fecha BETWEEN co.fecha_cierre - INTERVAL '2 seconds'
                     AND co.fecha_cierre + INTERVAL '10 seconds'
),
ventas_compartidas AS (
    SELECT venta_id
    FROM candidatas
    GROUP BY venta_id
    HAVING COUNT(*) > 1
),
esperado AS (
    SELECT d.cuenta_id, d.producto_nombre AS producto,
           d.precio_unitario AS precio, SUM(d.cantidad)::bigint AS unidades
    FROM detalle_cuenta d
    JOIN cuentas_objetivo co ON co.id = d.cuenta_id
    GROUP BY d.cuenta_id, d.producto_nombre, d.precio_unitario
),
encontrado AS (
    SELECT cuenta_id, producto, precio, COUNT(*)::bigint AS unidades
    FROM candidatas
    GROUP BY cuenta_id, producto, precio
),
cuentas_inequivocas AS (
    SELECT co.id
    FROM cuentas_objetivo co
    WHERE EXISTS (SELECT 1 FROM candidatas c WHERE c.cuenta_id = co.id)
      AND NOT EXISTS (
          SELECT 1
          FROM candidatas c
          JOIN ventas_compartidas vc ON vc.venta_id = c.venta_id
          WHERE c.cuenta_id = co.id
      )
      AND NOT EXISTS (
          SELECT producto, precio, unidades FROM esperado WHERE cuenta_id = co.id
          EXCEPT
          SELECT producto, precio, unidades FROM encontrado WHERE cuenta_id = co.id
      )
      AND NOT EXISTS (
          SELECT producto, precio, unidades FROM encontrado WHERE cuenta_id = co.id
          EXCEPT
          SELECT producto, precio, unidades FROM esperado WHERE cuenta_id = co.id
      )
)
UPDATE venta v
SET cuenta_id = c.cuenta_id
FROM candidatas c
JOIN cuentas_inequivocas ci ON ci.id = c.cuenta_id
WHERE v.id = c.venta_id
  AND v.cuenta_id IS NULL;

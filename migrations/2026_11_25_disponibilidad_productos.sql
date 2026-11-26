-- Disponibilidad de productos de la carta (parte 1).
-- Cada producto es "ilimitado" (por defecto: todo lo existente sigue igual)
-- o tiene una cantidad disponible que se reserva al añadirlo a una cuenta.
-- No tiene relación con el Inventario de bodega.
-- Idempotente: se puede ejecutar varias veces. La app también añade las
-- columnas y crea la tabla sola al arrancar si faltan.

ALTER TABLE producto
    ADD COLUMN IF NOT EXISTS ilimitado BOOLEAN NOT NULL DEFAULT TRUE;

ALTER TABLE producto
    ADD COLUMN IF NOT EXISTS cantidad_disponible INTEGER NOT NULL DEFAULT 0;

ALTER TABLE producto
    ADD COLUMN IF NOT EXISTS reinicio_diario BOOLEAN NOT NULL DEFAULT FALSE;

-- Día (hora local del negocio, America/Bogota) de la cantidad actual.
ALTER TABLE producto
    ADD COLUMN IF NOT EXISTS fecha_disponibilidad DATE;

DO $$
BEGIN
    IF NOT EXISTS (
        -- Solo en la tabla producto del esquema actual (puede haber otros
        -- esquemas en la misma base con una restricción del mismo nombre).
        SELECT 1
        FROM pg_constraint c
        JOIN pg_namespace n ON n.oid = c.connamespace
        WHERE c.conname = 'ck_producto_cantidad_disponible_no_negativa'
          AND n.nspname = current_schema()
          AND c.conrelid = 'producto'::regclass
    ) THEN
        ALTER TABLE producto
            ADD CONSTRAINT ck_producto_cantidad_disponible_no_negativa
            CHECK (cantidad_disponible >= 0);
    END IF;
END $$;

-- Cambios manuales (fijar, reponer, cambio de modo) y reinicios diarios.
-- Las reservas y devoluciones por cuentas no se registran aquí.
CREATE TABLE IF NOT EXISTS movimiento_disponibilidad (
    id SERIAL PRIMARY KEY,
    producto_id INTEGER NOT NULL REFERENCES producto(id),
    -- Hora local del negocio, como el resto de fechas (la app la rellena
    -- siempre; el valor por defecto es solo para inserciones manuales).
    fecha TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'America/Bogota'),
    usuario_id INTEGER REFERENCES usuario(id),
    tipo VARCHAR(20) NOT NULL,
    cantidad_anterior INTEGER NOT NULL,
    cantidad_nueva INTEGER NOT NULL,
    motivo VARCHAR(250)
);

CREATE INDEX IF NOT EXISTS ix_movimiento_disponibilidad_producto_id
    ON movimiento_disponibilidad (producto_id);

-- Día (hora del negocio) de la última reserva de unidades de cada línea.
-- Con reinicio diario, lo reservado antes de hoy no se devuelve al quitarlo
-- de la cuenta. NULL (líneas anteriores a esta migración) cuenta como hoy.
ALTER TABLE detalle_cuenta
    ADD COLUMN IF NOT EXISTS fecha_reserva DATE;

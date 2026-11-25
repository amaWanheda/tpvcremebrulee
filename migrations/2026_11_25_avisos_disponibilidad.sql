-- Disponibilidad de productos (parte 2): avisos a administración.
-- Un aviso se crea solo cuando una venta deja un producto en 0, o a mano
-- desde la caja si está agotado o quedan pocas unidades. Como máximo hay
-- uno sin resolver por producto (índice único parcial).
-- Idempotente: se puede ejecutar varias veces. La app también crea la tabla
-- sola al arrancar (db.create_all) si falta.

CREATE TABLE IF NOT EXISTS aviso_disponibilidad (
    id SERIAL PRIMARY KEY,
    producto_id INTEGER NOT NULL REFERENCES producto(id),
    motivo VARCHAR(20) NOT NULL,            -- 'agotado' | 'pocas_unidades'
    origen VARCHAR(20) NOT NULL,            -- 'automatico' | 'cajero'
    cantidad_al_avisar INTEGER NOT NULL,
    creado_por_id INTEGER REFERENCES usuario(id),
    -- Hora local del negocio, como el resto de fechas (la app la rellena).
    fecha_creacion TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'America/Bogota'),
    veces_avisado INTEGER NOT NULL DEFAULT 1,
    ultimo_aviso_por_id INTEGER REFERENCES usuario(id),
    fecha_ultimo_aviso TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'America/Bogota'),
    resuelto BOOLEAN NOT NULL DEFAULT FALSE,
    resuelto_por_id INTEGER REFERENCES usuario(id),
    fecha_resolucion TIMESTAMP,
    resolucion VARCHAR(20)                  -- 'repuesto' | 'descartado' | 'automatico'
);

CREATE INDEX IF NOT EXISTS ix_aviso_disponibilidad_producto_id
    ON aviso_disponibilidad (producto_id);

-- Como máximo un aviso sin resolver por producto.
CREATE UNIQUE INDEX IF NOT EXISTS ux_aviso_disponibilidad_abierto
    ON aviso_disponibilidad (producto_id)
    WHERE resuelto = FALSE;

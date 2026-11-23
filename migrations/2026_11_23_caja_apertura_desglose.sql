-- Conteo del efectivo por denominaciones al abrir la caja.
-- Ejemplo: {"20000": 2, "1000": 10}. Las cajas antiguas quedan con NULL.
-- La app también la añade sola al arrancar si falta (PostgreSQL y SQLite).
ALTER TABLE caja
    ADD COLUMN IF NOT EXISTS apertura_desglose_efectivo JSON;

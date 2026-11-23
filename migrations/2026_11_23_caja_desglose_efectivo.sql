-- Conteo del efectivo por denominaciones al cerrar la caja.
-- Ejemplo: {"100000": 2, "500": 3}. Las cajas antiguas quedan con NULL.
-- La app también la añade sola al arrancar si falta (PostgreSQL y SQLite).
ALTER TABLE caja
    ADD COLUMN IF NOT EXISTS cierre_desglose_efectivo JSON;

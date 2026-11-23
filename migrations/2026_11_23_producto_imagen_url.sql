-- Imagen de producto (URL pública de Supabase Storage).
-- La app también la añade sola al arrancar si falta (PostgreSQL y SQLite).
ALTER TABLE producto
    ADD COLUMN IF NOT EXISTS imagen_url VARCHAR(500);

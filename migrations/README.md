# Migraciones SQL (PostgreSQL)

- Se aplican **en orden de fecha** (el nombre del archivo) y todas son
  **idempotentes**: se pueden ejecutar varias veces.
- **No crean el esquema base.** Las tablas principales (`usuario`,
  `inventario`, `producto`, `caja`, `cuenta`…) las crea la app al arrancar
  con `preparar_base_de_datos()` (`db.create_all()` más las columnas e
  índices que falten). Por eso, sobre una base totalmente vacía, la primera
  migración (`2026_05_03_superadmin_crud.sql`, `ALTER TABLE inventario`)
  falla: es lo esperado. Con una base nueva basta con arrancar la app; las
  migraciones sirven para poner al día una base que ya existía.
- Las comprobaciones en el catálogo (`pg_constraint`, `pg_indexes`,
  `information_schema`…) deben filtrar por `current_schema()`, no solo por
  nombre.
- `tests/test_postgresql_esquema.py` (con `TEST_DATABASE_URL`) comprueba que
  se aplican dos veces sin error y que el esquema resultante coincide con
  los modelos.

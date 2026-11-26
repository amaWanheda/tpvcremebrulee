"""Esquema en PostgreSQL: el arranque de la app y las migraciones SQL son
idempotentes y dejan el mismo esquema que declaran los modelos.

Solo con TEST_DATABASE_URL (PostgreSQL); con SQLite se saltan. Trabajan en
el esquema temporal de los tests (ver conftest.py).
"""

import os
import re
from pathlib import Path

import pytest
from sqlalchemy import inspect, text

# No se importa tests.conftest: se ejecutaría otra vez como otro módulo.
USA_POSTGRESQL = bool((os.environ.get("TEST_DATABASE_URL") or "").strip())

pytestmark = pytest.mark.skipif(not USA_POSTGRESQL, reason="solo con TEST_DATABASE_URL (PostgreSQL)")

MIGRACIONES = sorted((Path(__file__).resolve().parent.parent / "migrations").glob("*.sql"))

# Tipos equivalentes en PostgreSQL.
SINONIMOS_TIPO = {
    "FLOAT": "DOUBLE PRECISION",
    "TIMESTAMP": "TIMESTAMP WITHOUT TIME ZONE",
    "SERIAL": "INTEGER",
}


def tipo_normalizado(tipo, dialecto):
    texto = tipo.compile(dialect=dialecto).upper().replace(", ", ",")
    return SINONIMOS_TIPO.get(texto, texto)


def esquema_actual(db):
    """Esquema de la base (tablas, columnas, índices, restricciones)."""
    inspector = inspect(db.engine)
    dialecto = db.engine.dialect
    resultado = {}
    for tabla in inspector.get_table_names():
        resultado[tabla] = {
            "columnas": {
                c["name"]: (tipo_normalizado(c["type"], dialecto), c["nullable"])
                for c in inspector.get_columns(tabla)
            },
            "indices": {
                i["name"]: (tuple(i["column_names"]), bool(i["unique"]),
                            " ".join(str(i.get("dialect_options", {}).get("postgresql_where") or "").split()) or None)
                for i in inspector.get_indexes(tabla)
                # Los índices que respaldan una restricción UNIQUE se comparan
                # como restricciones, no como índices.
                if not i.get("duplicates_constraint")
            },
            "unicas": {tuple(u["column_names"]) for u in inspector.get_unique_constraints(tabla)},
            "foraneas": {(tuple(f["constrained_columns"]), f["referred_table"])
                         for f in inspector.get_foreign_keys(tabla)},
            "checks": {c["name"] for c in inspector.get_check_constraints(tabla)},
        }
    return resultado


def esquema_modelos(db):
    """Lo que declaran los modelos, en el mismo formato."""
    from sqlalchemy import CheckConstraint, UniqueConstraint

    dialecto = db.engine.dialect
    resultado = {}
    for tabla in db.metadata.sorted_tables:
        indices = {}
        for indice in tabla.indexes:
            donde = indice.dialect_options["postgresql"].get("where")
            indices[indice.name] = (
                tuple(c.name for c in indice.columns), bool(indice.unique),
                " ".join(str(donde.compile(dialect=dialecto)).split()) if donde is not None else None,
            )
        resultado[tabla.name] = {
            "columnas": {
                c.name: (tipo_normalizado(c.type, dialecto), bool(c.nullable))
                for c in tabla.columns
            },
            "indices": indices,
            "unicas": {tuple(c.name for c in r.columns) for r in tabla.constraints
                       if isinstance(r, UniqueConstraint)} | {
                (c.name,) for c in tabla.columns if c.unique},
            "foraneas": {(tuple(f.parent.name for f in r.elements), r.referred_table.name)
                         for r in tabla.foreign_key_constraints},
            "checks": {r.name for r in tabla.constraints
                       if isinstance(r, CheckConstraint) and r.name},
        }
    return resultado


def _where(texto):
    # PostgreSQL devuelve "((estado)::text = 'borrador'::text)".
    if texto is None:
        return None
    return re.sub(r"[()\s]|::\w+", "", texto).lower()


# Diferencias conocidas y aceptadas entre la base migrada y los modelos.
DIFERENCIAS_PERMITIDAS = {
    # Columna heredada: 2026_05_03_superadmin_crud.sql la añadió para un
    # "stock mínimo" que se descartó. Ya no se usa y no está en los modelos
    # (tiene DEFAULT 0, así que no molesta a las inserciones de la app).
    "inventario.stock_minimo: está en la base y no en los modelos",
}


def diferencias(db):
    return [d for d in _diferencias(db) if d not in DIFERENCIAS_PERMITIDAS]


def _diferencias(db):
    real, modelos = esquema_actual(db), esquema_modelos(db)
    salida = []
    for tabla in sorted(set(real) - set(modelos)):
        salida.append(f"tabla {tabla}: está en la base y no en los modelos")
    for tabla in sorted(set(modelos) - set(real)):
        salida.append(f"tabla {tabla}: falta en la base")
    for tabla in sorted(set(real) & set(modelos)):
        r, m = real[tabla], modelos[tabla]
        for columna in sorted(set(r["columnas"]) | set(m["columnas"])):
            vr, vm = r["columnas"].get(columna), m["columnas"].get(columna)
            if vr is None:
                salida.append(f"{tabla}.{columna}: falta en la base")
            elif vm is None:
                salida.append(f"{tabla}.{columna}: está en la base y no en los modelos")
            elif vr[0] != vm[0]:
                salida.append(f"{tabla}.{columna}: tipo {vr[0]} en la base, {vm[0]} en el modelo")
            elif vr[1] != vm[1]:
                salida.append(f"{tabla}.{columna}: {'admite' if vr[1] else 'no admite'} NULL en la base "
                              f"y {'sí' if vm[1] else 'no'} en el modelo")
        for nombre in sorted(set(r["indices"]) | set(m["indices"])):
            ir, im = r["indices"].get(nombre), m["indices"].get(nombre)
            if ir is None:
                salida.append(f"{tabla}: falta el índice {nombre}")
            elif im is None:
                salida.append(f"{tabla}: índice {nombre} {ir[:2]} en la base y no en los modelos")
            elif ir[:2] != im[:2] or _where(ir[2]) != _where(im[2]):
                salida.append(f"{tabla}: índice {nombre} distinto (base {ir}, modelo {im})")
        if r["unicas"] != m["unicas"]:
            salida.append(f"{tabla}: restricciones UNIQUE base {sorted(r['unicas'])} / modelo {sorted(m['unicas'])}")
        if r["foraneas"] != m["foraneas"]:
            salida.append(f"{tabla}: claves foráneas base {sorted(r['foraneas'])} / modelo {sorted(m['foraneas'])}")
        if not m["checks"] <= r["checks"]:
            salida.append(f"{tabla}: faltan CHECK {sorted(m['checks'] - r['checks'])}")
    return salida


def vaciar_esquema(db):
    """Borra todas las tablas del esquema temporal (solo de ese esquema)."""
    esquema = db.session.execute(text("SELECT current_schema()")).scalar()
    assert esquema.startswith("pytest_"), esquema
    for tabla in inspect(db.engine).get_table_names():
        db.session.execute(text(f'DROP TABLE IF EXISTS "{esquema}"."{tabla}" CASCADE'))
    db.session.commit()


def restaurar(db):
    vaciar_esquema(db)
    db.create_all()


def sin_comentarios(sql):
    return re.sub(r"--[^\n]*", "", sql)


def objetos_de_migraciones():
    """Tablas, columnas e índices que crean las migraciones."""
    tablas, columnas, indices = [], [], []
    for archivo in MIGRACIONES:
        sql = sin_comentarios(archivo.read_text(encoding="utf-8"))
        tablas += re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w+)", sql, re.I)
        indices += re.findall(r"CREATE (?:UNIQUE )?INDEX IF NOT EXISTS\s+(\w+)", sql, re.I)
        for tabla, cuerpo in re.findall(r"ALTER TABLE\s+(\w+)(.*?);", sql, re.I | re.S):
            for columna in re.findall(r"ADD COLUMN(?: IF NOT EXISTS)?\s+(\w+)", cuerpo, re.I):
                columnas.append((tabla, columna))
    return tablas, columnas, indices


def ejecutar_migraciones(db):
    errores = []
    for archivo in MIGRACIONES:
        try:
            with db.engine.begin() as conexion:
                conexion.exec_driver_sql(archivo.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 — se informa de cuál falla
            errores.append(f"{archivo.name}: {str(exc).splitlines()[0]}")
    return errores


def test_las_migraciones_no_crean_nada_fuera_de_las_tablas_conocidas():
    # Sin red de seguridad no tiene sentido seguir: todas las migraciones
    # deben poder ejecutarse sin calificar esquemas (van al search_path).
    for archivo in MIGRACIONES:
        sql = sin_comentarios(archivo.read_text(encoding="utf-8"))
        assert not re.search(r"\bpublic\.", sql, re.I), archivo.name
        assert not re.search(r"\bDROP\s+(TABLE|SCHEMA)\b", sql, re.I), archivo.name


def test_arranque_de_la_app_en_base_vacia_y_otra_vez_encima():
    from app import db, preparar_base_de_datos

    try:
        vaciar_esquema(db)
        preparar_base_de_datos()      # base vacía
        primera = esquema_actual(db)
        preparar_base_de_datos()      # otra vez encima: no cambia nada
        assert esquema_actual(db) == primera
        assert diferencias(db) == []
    finally:
        db.session.rollback()
        restaurar(db)


def test_migraciones_en_orden_dos_veces_y_coinciden_con_los_modelos():
    """Base previa = esquema de los modelos sin lo que añaden las migraciones;
    se aplican todas en orden de fecha, dos veces, y se compara."""
    from app import db

    tablas, columnas, indices = objetos_de_migraciones()
    try:
        vaciar_esquema(db)
        db.create_all()
        for indice in indices:
            db.session.execute(text(f'DROP INDEX IF EXISTS "{indice}"'))
        for tabla, columna in columnas:
            if tabla not in tablas:
                db.session.execute(text(f'ALTER TABLE "{tabla}" DROP COLUMN IF EXISTS "{columna}" CASCADE'))
        for tabla in reversed(tablas):
            db.session.execute(text(f'DROP TABLE IF EXISTS "{tabla}" CASCADE'))
        db.session.commit()

        primera = ejecutar_migraciones(db)
        segunda = ejecutar_migraciones(db)

        assert primera == [], "Fallan sobre la base previa:\n" + "\n".join(primera)
        assert segunda == [], "No son idempotentes (fallan la 2.ª vez):\n" + "\n".join(segunda)
        problemas = diferencias(db)
        assert problemas == [], "Esquema tras las migraciones ≠ modelos:\n" + "\n".join(problemas)
    finally:
        db.session.rollback()
        restaurar(db)


def test_migraciones_sobre_una_base_totalmente_vacia():
    """Informativo: las migraciones parten de las tablas base que crea la
    app (usuario, inventario, producto, caja…); sobre una base vacía la
    primera que toca una de esas tablas falla. Se comprueba que el fallo es
    ese y no otro."""
    from app import db

    try:
        vaciar_esquema(db)
        errores = ejecutar_migraciones(db)
        for error in errores:
            assert "does not exist" in error or "no existe" in error, error
    finally:
        db.session.rollback()
        restaurar(db)

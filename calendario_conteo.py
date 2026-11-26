"""Calendario quincenal fijo del conteo de inventario.

Dos cortes al mes: el día 15 (1.ª quincena) y el último día del mes
(2.ª quincena). Cada conteo pertenece a una quincena (anio, mes, 1|2).
Funciones puras: las fechas de "hoy" las pone quien llama (hoy_negocio()).
"""

import calendar
from datetime import date, timedelta

MESES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
    "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)

# El conteo se puede iniciar desde 1 día antes del corte.
DIAS_ANTES_DEL_CORTE = 1
# Más de estos días después del corte: "Conteo atrasado".
DIAS_DE_GRACIA = 3


def ultimo_dia_del_mes(anio, mes):
    return calendar.monthrange(anio, mes)[1]


def fecha_corte(anio, mes, quincena):
    """Día 15 o último día del mes."""

    if quincena == 1:
        return date(anio, mes, 15)
    return date(anio, mes, ultimo_dia_del_mes(anio, mes))


def quincena_de(dia):
    """Quincena en curso ese día: del 1 al 15 la 1.ª; después, la 2.ª."""

    return (dia.year, dia.month, 1 if dia.day <= 15 else 2)


def quincena_mas_cercana(dia):
    """Quincena cuyo corte está más cerca de ese día (para los conteos
    aplicados antes de guardar la quincena)."""

    anterior = quincena_anterior(*quincena_de(dia))
    candidatas = (anterior, quincena_de(dia), siguiente_quincena(*quincena_de(dia)))
    return min(
        candidatas,
        key=lambda q: (abs((fecha_corte(*q) - dia).days), fecha_corte(*q))
    )


def siguiente_quincena(anio, mes, quincena):
    if quincena == 1:
        return (anio, mes, 2)
    if mes == 12:
        return (anio + 1, 1, 1)
    return (anio, mes + 1, 1)


def quincena_anterior(anio, mes, quincena):
    if quincena == 2:
        return (anio, mes, 1)
    if mes == 1:
        return (anio - 1, 12, 2)
    return (anio, mes - 1, 2)


def apertura(anio, mes, quincena):
    """Primer día en que se puede iniciar el conteo de esa quincena."""

    return fecha_corte(anio, mes, quincena) - timedelta(days=DIAS_ANTES_DEL_CORTE)


def nombre_quincena(anio, mes, quincena, con_anio=True):
    """"1.ª quincena de noviembre 2026" (sin el año si con_anio=False)."""

    texto = f"{quincena}.ª quincena de {MESES[mes - 1]}"
    return f"{texto} {anio}" if con_anio else texto


def texto_dias(dias):
    """"en 4 días", "mañana", "hoy"."""

    if dias == 0:
        return "hoy"
    if dias == 1:
        return "mañana"
    return f"en {dias} días"

"""Hora local del negocio: única fuente de "ahora" y "hoy" de toda la app.

Las fechas se guardan como datetime sin zona en hora de Colombia
(America/Bogota). No depende de la hora del servidor (en Vercel es UTC) ni
de la variable de entorno TZ: el instante se toma siempre en UTC y se
convierte a la zona del negocio.
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ZONA_HORARIA_NEGOCIO = ZoneInfo("America/Bogota")


def _ahora_utc():
    """Instante actual en UTC. Los tests lo sustituyen para fijar el reloj."""

    return datetime.now(timezone.utc)


def ahora_negocio():
    """Fecha y hora local del negocio, sin zona (como se guardan)."""

    return _ahora_utc().astimezone(ZONA_HORARIA_NEGOCIO).replace(tzinfo=None)


def hoy_negocio():
    """Día de hoy en la zona horaria del negocio."""

    return ahora_negocio().date()

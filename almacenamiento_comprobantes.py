"""Comprobantes de compras (foto o PDF de la factura) en Supabase Storage.

Van al bucket "facturas" (SUPABASE_BUCKET_FACTURAS), que es público como el
de productos: se guarda y se devuelve la URL pública. La ruta lleva un uuid
(facturas/{año}/{mes}/{uuid}.{ext}) para que no se pueda adivinar.

La conexión, la URL y la service role key son las de almacenamiento_imagenes;
la clave solo la usa el backend.

Sin Supabase configurado (desarrollo local), los archivos se guardan en una
carpeta local ignorada por git (instance/comprobantes). En Vercel nunca: allí,
si falta la configuración, es un error.
"""

import json
import logging
import os
import re
import uuid
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, UnidentifiedImageError

from almacenamiento_imagenes import (
    ErrorAlmacenamiento,
    configuracion_storage,
    solicitud_storage,
    supabase_configurado,
    url_publica,
)
from hora_negocio import hoy_negocio

logger = logging.getLogger(__name__)

MAXIMO_COMPROBANTES = 3
# Vercel acepta como máximo 4,5 MB por petición: el navegador comprime las
# fotos (lado mayor 2000 px) y el total de archivos no pasa de 4 MB.
TAMANO_MAXIMO_PDF = 3 * 1024 * 1024
TAMANO_MAXIMO_FOTO = 3 * 1024 * 1024
TAMANO_MAXIMO_TOTAL = 4 * 1024 * 1024
# Cuerpo completo de la petición (archivos + campos del formulario).
TAMANO_MAXIMO_PETICION = 4 * 1024 * 1024 + 512 * 1024
PIXELES_MAXIMOS = 40_000_000

CARPETA_FACTURAS = "facturas"
PREFIJO_URL_LOCAL = "/compras/comprobantes/local/"

# Formato real (por contenido) → (tipo MIME, extensión).
FORMATOS_IMAGEN = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "WEBP": ("image/webp", "webp"),
    # Solo si Pillow tiene soporte HEIF (pillow-heif); si no, el navegador
    # convierte la foto a JPEG antes de enviarla.
    "HEIF": ("image/heic", "heic"),
}

RUTA_VALIDA = re.compile(
    r"^" + CARPETA_FACTURAS +
    r"/\d{4}/\d{2}/[0-9a-f]{32}\.(jpg|png|webp|heic|pdf)$"
)


class ComprobanteNoValido(ValueError):
    """El archivo no es un comprobante aceptable (error del usuario)."""


@dataclass
class ComprobanteValidado:
    contenido: bytes
    tipo_mime: str
    extension: str
    nombre_original: str

    @property
    def tamano(self):
        return len(self.contenido)


def _tamano_legible(bytes_):
    return f"{bytes_ / (1024 * 1024):.0f} MB"


def validar_comprobante(archivo):
    """Valida un FileStorage por su contenido (no por la extensión)."""

    nombre = (getattr(archivo, "filename", "") or "").strip()[:255]
    limite = max(TAMANO_MAXIMO_PDF, TAMANO_MAXIMO_FOTO)
    contenido = archivo.stream.read(limite + 1)
    if not contenido:
        raise ComprobanteNoValido(f"El archivo «{nombre}» está vacío")

    if contenido.startswith(b"%PDF-"):
        if len(contenido) > TAMANO_MAXIMO_PDF:
            raise ComprobanteNoValido(
                f"El PDF «{nombre}» supera "
                f"{_tamano_legible(TAMANO_MAXIMO_PDF)}"
            )
        return ComprobanteValidado(
            contenido, "application/pdf", "pdf", nombre
        )

    if len(contenido) > TAMANO_MAXIMO_FOTO:
        raise ComprobanteNoValido(
            f"La foto «{nombre}» supera "
            f"{_tamano_legible(TAMANO_MAXIMO_FOTO)}"
        )
    try:
        with Image.open(BytesIO(contenido)) as imagen:
            formato = imagen.format
            ancho, alto = imagen.size
            if formato not in FORMATOS_IMAGEN:
                raise ComprobanteNoValido(
                    f"«{nombre}» no es un formato admitido. "
                    "Usa una foto (JPG, PNG o WEBP) o un PDF"
                )
            if ancho * alto > PIXELES_MAXIMOS:
                raise ComprobanteNoValido(
                    f"La foto «{nombre}» tiene demasiada resolución"
                )
            imagen.verify()
    except ComprobanteNoValido:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError
    ) as exc:
        raise ComprobanteNoValido(
            f"«{nombre}» no es una foto ni un PDF válido"
        ) from exc

    tipo_mime, extension = FORMATOS_IMAGEN[formato]
    return ComprobanteValidado(contenido, tipo_mime, extension, nombre)


def validar_comprobantes(archivos):
    """Valida la lista completa: cantidad, cada archivo y el total."""

    archivos = [
        archivo for archivo in archivos
        if archivo is not None and getattr(archivo, "filename", "")
    ]
    if len(archivos) > MAXIMO_COMPROBANTES:
        raise ComprobanteNoValido(
            f"Puedes adjuntar como máximo {MAXIMO_COMPROBANTES} comprobantes"
        )
    validados = [validar_comprobante(archivo) for archivo in archivos]
    if sum(v.tamano for v in validados) > TAMANO_MAXIMO_TOTAL:
        raise ComprobanteNoValido(
            "Los comprobantes juntos superan "
            f"{_tamano_legible(TAMANO_MAXIMO_TOTAL)}. "
            "Quita alguno o usa fotos más ligeras"
        )
    return validados


def _configuracion_facturas():
    return configuracion_storage("SUPABASE_BUCKET_FACTURAS", "facturas")


def usa_almacen_local():
    """Sin Supabase y fuera de Vercel: carpeta local (solo desarrollo)."""

    if supabase_configurado():
        return False
    if os.environ.get("VERCEL"):
        raise ErrorAlmacenamiento(
            "El almacenamiento de comprobantes no está configurado"
        )
    return True


def nueva_ruta(extension):
    hoy = hoy_negocio()
    return (
        f"{CARPETA_FACTURAS}/{hoy.year:04d}/{hoy.month:02d}/"
        f"{uuid.uuid4().hex}.{extension}"
    )


def subir_comprobante(validado, carpeta_local):
    """Sube el archivo y devuelve (ruta, url pública)."""

    ruta = nueva_ruta(validado.extension)
    if usa_almacen_local():
        destino = os.path.join(carpeta_local, *ruta.split("/"))
        try:
            os.makedirs(os.path.dirname(destino), exist_ok=True)
            with open(destino, "wb") as salida:
                salida.write(validado.contenido)
        except OSError as exc:
            raise ErrorAlmacenamiento(
                "No se pudo guardar el comprobante"
            ) from exc
        return ruta, PREFIJO_URL_LOCAL + ruta

    configuracion = _configuracion_facturas()
    base, clave, bucket = configuracion
    solicitud_storage(
        "POST",
        f"{base}/storage/v1/object/{bucket}/{ruta}",
        clave,
        datos=validado.contenido,
        tipo=validado.tipo_mime,
        que="el comprobante"
    )
    return ruta, url_publica(ruta, configuracion)


def eliminar_comprobantes(comprobantes, carpeta_local):
    """Borra [(ruta, url), ...]. No lanza excepciones.

    Devuelve True si se borraron todos. Solo borra rutas con el formato
    propio (facturas/{año}/{mes}/{uuid}.{ext}).
    """

    locales = []
    remotas = []
    for ruta, url in comprobantes:
        if not RUTA_VALIDA.match(ruta or ""):
            continue
        if (url or "").startswith(PREFIJO_URL_LOCAL):
            locales.append(ruta)
        else:
            remotas.append(ruta)

    correcto = True
    for ruta in locales:
        try:
            os.remove(os.path.join(carpeta_local, *ruta.split("/")))
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("No se pudo borrar el comprobante local %s", ruta)
            correcto = False

    if remotas:
        try:
            base, clave, bucket = _configuracion_facturas()
            solicitud_storage(
                "DELETE",
                f"{base}/storage/v1/object/{bucket}",
                clave,
                datos=json.dumps({"prefixes": remotas}).encode("utf-8"),
                tipo="application/json",
                que="el comprobante"
            )
        except ErrorAlmacenamiento:
            logger.warning(
                "No se pudieron borrar %d comprobante(s) del bucket",
                len(remotas)
            )
            correcto = False
    return correcto

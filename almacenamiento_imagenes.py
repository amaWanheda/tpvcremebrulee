"""Imágenes de productos: validación, optimización y Supabase Storage.

Solo el backend usa SUPABASE_SERVICE_ROLE_KEY; nunca se envía al navegador
ni se escribe en los logs. configuracion_storage, solicitud_storage y
url_publica son comunes a todos los buckets (también los usa
almacenamiento_comprobantes para las facturas de compras).
"""

import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

TAMANO_MAXIMO_IMAGEN = 2 * 1024 * 1024
FORMATOS_PERMITIDOS = {"JPEG", "PNG", "WEBP"}
DIMENSIONES_SALIDA = (800, 600)
CALIDAD_WEBP = 82
# Evita "bombas" de descompresión: 2 MB comprimidos pueden ser gigapíxeles.
PIXELES_MAXIMOS = 40_000_000
CARPETA_PRODUCTOS = "productos"
TIEMPO_ESPERA_SEGUNDOS = 20

_RUTA_VALIDA = re.compile(
    r"^" + CARPETA_PRODUCTOS + r"/[0-9a-f]{32}\.webp$"
)


class ImagenNoValida(ValueError):
    """El archivo enviado no es una imagen aceptable (error del usuario)."""


class ErrorAlmacenamiento(RuntimeError):
    """Supabase Storage no está configurado o la operación falló."""


def supabase_configurado():
    """True si hay URL y service role key de Supabase."""

    return bool(
        os.environ.get("SUPABASE_URL", "").strip()
        and os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    )


def configuracion_storage(
    variable_bucket="SUPABASE_BUCKET_PRODUCTOS",
    bucket_defecto="productos"
):
    """(url base, service role key, bucket). El bucket sale de la variable
    de entorno indicada; la URL y la clave son las mismas para todos."""

    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    clave = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    bucket = os.environ.get(
        variable_bucket,
        bucket_defecto
    ).strip() or bucket_defecto

    if not url or not clave:
        raise ErrorAlmacenamiento(
            "El almacenamiento de archivos no está configurado"
        )
    return url, clave, bucket


def procesar_imagen_producto(archivo):
    """Valida el archivo subido y devuelve los bytes WEBP optimizados.

    `archivo` es un FileStorage de Werkzeug (o None).
    """

    if archivo is None or not getattr(archivo, "filename", ""):
        raise ImagenNoValida("La imagen del producto es obligatoria")

    contenido = archivo.stream.read(TAMANO_MAXIMO_IMAGEN + 1)
    if not contenido:
        raise ImagenNoValida("La imagen está vacía")
    if len(contenido) > TAMANO_MAXIMO_IMAGEN:
        raise ImagenNoValida("La imagen no puede superar 2 MB")

    try:
        # verify() detecta archivos truncados o corruptos, pero deja la
        # imagen inutilizable: por eso se abre una segunda vez.
        with Image.open(BytesIO(contenido)) as comprobacion:
            formato = comprobacion.format
            ancho, alto = comprobacion.size
            if formato not in FORMATOS_PERMITIDOS:
                raise ImagenNoValida(
                    "Formato no permitido. Usa JPG, PNG o WEBP"
                )
            if ancho * alto > PIXELES_MAXIMOS:
                raise ImagenNoValida("La imagen tiene demasiada resolución")
            comprobacion.verify()

        with Image.open(BytesIO(contenido)) as imagen:
            imagen.load()
            imagen = ImageOps.exif_transpose(imagen)

            if imagen.mode in ("RGBA", "LA") or (
                imagen.mode == "P" and "transparency" in imagen.info
            ):
                imagen = imagen.convert("RGBA")
                fondo = Image.new("RGB", imagen.size, (255, 255, 255))
                fondo.paste(imagen, mask=imagen.getchannel("A"))
                imagen = fondo
            else:
                imagen = imagen.convert("RGB")

            imagen = ImageOps.fit(
                imagen,
                DIMENSIONES_SALIDA,
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5)
            )

            salida = BytesIO()
            imagen.save(
                salida,
                format="WEBP",
                quality=CALIDAD_WEBP,
                method=6
            )
    except ImagenNoValida:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError
    ) as exc:
        raise ImagenNoValida(
            "El archivo no es una imagen válida o está dañado"
        ) from exc

    return salida.getvalue()


def solicitud_storage(
    metodo,
    url,
    clave,
    datos=None,
    tipo=None,
    que="la imagen"
):

    cabeceras = {
        "Authorization": f"Bearer {clave}",
        "apikey": clave
    }
    if tipo:
        cabeceras["Content-Type"] = tipo
    solicitud = urllib.request.Request(
        url,
        data=datos,
        headers=cabeceras,
        method=metodo
    )
    try:
        with urllib.request.urlopen(
            solicitud,
            timeout=TIEMPO_ESPERA_SEGUNDOS
        ) as respuesta:
            return respuesta.status
    except urllib.error.HTTPError as exc:
        # No se registra la URL completa con cabeceras ni la clave.
        logger.error(
            "Supabase Storage respondió %s en %s",
            exc.code,
            metodo
        )
        raise ErrorAlmacenamiento(
            f"No se pudo guardar {que} en el almacenamiento"
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.error("No se pudo contactar con Supabase Storage: %s", exc)
        raise ErrorAlmacenamiento(
            "No se pudo conectar con el almacenamiento de archivos"
        ) from exc


def url_publica(ruta, configuracion=None):

    base, _clave, bucket = configuracion or configuracion_storage()
    return (
        f"{base}/storage/v1/object/public/{bucket}/"
        f"{urllib.parse.quote(ruta)}"
    )


def subir_imagen_producto(contenido_webp):
    """Sube la imagen y devuelve la URL pública generada por el backend."""

    base, clave, bucket = configuracion_storage()
    ruta = f"{CARPETA_PRODUCTOS}/{uuid.uuid4().hex}.webp"
    solicitud_storage(
        "POST",
        f"{base}/storage/v1/object/{bucket}/{ruta}",
        clave,
        datos=contenido_webp,
        tipo="image/webp"
    )
    return url_publica(ruta)


def ruta_desde_url(imagen_url):
    """Devuelve la ruta en el bucket si la URL es una imagen nuestra.

    Cualquier otra URL devuelve None y nunca se borra.
    """

    if not imagen_url:
        return None
    try:
        base, _clave, bucket = configuracion_storage()
    except ErrorAlmacenamiento:
        return None

    prefijo = f"{base}/storage/v1/object/public/{bucket}/"
    if not imagen_url.startswith(prefijo):
        return None
    ruta = urllib.parse.unquote(imagen_url[len(prefijo):])
    return ruta if _RUTA_VALIDA.match(ruta) else None


def eliminar_imagen_producto(imagen_url):
    """Elimina una imagen del bucket. No lanza excepciones.

    Devuelve True si se eliminó; False si no era nuestra o falló.
    """

    ruta = ruta_desde_url(imagen_url)
    if ruta is None:
        return False
    try:
        base, clave, bucket = configuracion_storage()
        solicitud_storage(
            "DELETE",
            f"{base}/storage/v1/object/{bucket}",
            clave,
            datos=json.dumps({"prefixes": [ruta]}).encode("utf-8"),
            tipo="application/json"
        )
    except ErrorAlmacenamiento:
        logger.warning("No se pudo eliminar la imagen antigua %s", ruta)
        return False
    return True

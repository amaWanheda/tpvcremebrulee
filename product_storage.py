import io
import json
import os
import re
import uuid
import warnings
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from PIL import Image, ImageOps, UnidentifiedImageError


PRODUCT_IMAGE_SIZE = (800, 600)
PRODUCT_IMAGE_BUCKET = "productos"
ALLOWED_IMAGE_FORMATS = {
    "JPEG": {".jpg", ".jpeg"},
    "PNG": {".png"},
    "WEBP": {".webp"},
}
_UUID_WEBP_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.webp$"
)


class StorageError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def preparar_imagen_producto(archivo):
    extension = os.path.splitext(archivo.filename or "")[1].lower()
    if extension not in {
        extension
        for extensiones in ALLOWED_IMAGE_FORMATS.values()
        for extension in extensiones
    }:
        raise ValueError("El formato debe ser JPG, JPEG, PNG o WEBP")

    contenido = archivo.stream.read()
    if not contenido:
        raise ValueError("Selecciona una imagen válida")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter(
                "error",
                Image.DecompressionBombWarning
            )
            imagen = Image.open(io.BytesIO(contenido))
            formato = imagen.format
            if (
                formato not in ALLOWED_IMAGE_FORMATS
                or extension not in ALLOWED_IMAGE_FORMATS[formato]
            ):
                raise ValueError(
                    "El contenido no coincide con un formato de imagen permitido"
                )
            imagen.verify()

            imagen = Image.open(io.BytesIO(contenido))
            if (
                imagen.width <= 0
                or imagen.height <= 0
                or imagen.width * imagen.height > 40_000_000
            ):
                raise ValueError("La resolución de la imagen es demasiado grande")
            imagen = ImageOps.exif_transpose(imagen)
            modo = "RGBA" if "A" in imagen.getbands() else "RGB"
            imagen = ImageOps.fit(
                imagen.convert(modo),
                PRODUCT_IMAGE_SIZE,
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5)
            )
            salida = io.BytesIO()
            imagen.save(
                salida,
                format="WEBP",
                quality=83,
                method=6,
                optimize=True
            )
            return salida.getvalue()
    except ValueError:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        EOFError
    ) as exc:
        raise ValueError("El archivo está dañado o no es una imagen válida") from exc


def _configuracion_supabase():
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    clave = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    try:
        partes = urlsplit(url)
    except ValueError as exc:
        raise StorageError("SUPABASE_URL no es válida") from exc
    if (
        partes.scheme not in {"https", "http"}
        or not partes.netloc
        or partes.username
        or partes.password
        or partes.query
        or partes.fragment
        or not clave
    ):
        raise StorageError(
            "Configura SUPABASE_URL y SUPABASE_SERVICE_ROLE_KEY en el servidor"
        )
    return url, clave


def _solicitud_storage(metodo, ruta, contenido=None, tipo_contenido=None):
    base_url, clave = _configuracion_supabase()
    encabezados = {
        "apikey": clave,
        "Authorization": "Bearer " + clave,
    }
    if tipo_contenido:
        encabezados["Content-Type"] = tipo_contenido
    solicitud = Request(
        base_url + "/storage/v1" + ruta,
        data=contenido,
        headers=encabezados,
        method=metodo
    )
    try:
        with urlopen(solicitud, timeout=30) as respuesta:
            return respuesta.status, respuesta.read()
    except HTTPError as exc:
        exc.read()
        raise StorageError(
            "Supabase Storage respondió con un error",
            status=exc.code
        ) from exc
    except URLError as exc:
        raise StorageError(
            "No se pudo conectar con Supabase Storage"
        ) from exc


def _json_storage(metodo, ruta, datos):
    contenido = (
        json.dumps(datos).encode("utf-8")
        if datos is not None
        else None
    )
    _, respuesta = _solicitud_storage(
        metodo,
        ruta,
        contenido,
        "application/json"
    )
    if not respuesta:
        return {}
    try:
        return json.loads(respuesta)
    except json.JSONDecodeError as exc:
        raise StorageError(
            "Supabase Storage devolvió una respuesta no válida"
        ) from exc


def _asegurar_bucket_publico():
    ruta = "/bucket/" + PRODUCT_IMAGE_BUCKET
    try:
        bucket = _json_storage("GET", ruta, None)
    except StorageError as exc:
        if exc.status != 404:
            raise
        try:
            bucket = _json_storage(
                "POST",
                "/bucket",
                {
                    "id": PRODUCT_IMAGE_BUCKET,
                    "name": PRODUCT_IMAGE_BUCKET,
                    "public": True,
                    "allowed_mime_types": ["image/webp"],
                }
            )
        except StorageError as create_error:
            if create_error.status != 409:
                raise
            bucket = _json_storage("GET", ruta, None)

    if (
        bucket.get("public") is not True
        or bucket.get("file_size_limit") is not None
    ):
        _json_storage(
            "PUT",
            ruta,
            {
                "public": True,
                "file_size_limit": None,
            }
        )


def subir_imagen_producto(contenido):
    _asegurar_bucket_publico()
    nombre = str(uuid.uuid4()) + ".webp"
    _solicitud_storage(
        "POST",
        "/object/{}/{}".format(
            PRODUCT_IMAGE_BUCKET,
            quote(nombre, safe="")
        ),
        contenido,
        "image/webp"
    )
    base_url, _ = _configuracion_supabase()
    return (
        base_url +
        "/storage/v1/object/public/" +
        PRODUCT_IMAGE_BUCKET +
        "/" +
        nombre
    )


def _nombre_imagen_storage(imagen_url):
    if not isinstance(imagen_url, str) or not imagen_url:
        return None

    base_url, _ = _configuracion_supabase()
    base = urlsplit(base_url)
    imagen = urlsplit(imagen_url)
    prefijo = "/storage/v1/object/public/{}/".format(
        PRODUCT_IMAGE_BUCKET
    )
    if (
        imagen.scheme != base.scheme
        or imagen.netloc != base.netloc
        or imagen.query
        or imagen.fragment
        or not imagen.path.startswith(prefijo)
    ):
        return None

    nombre = imagen.path[len(prefijo):]
    return nombre if _UUID_WEBP_PATTERN.fullmatch(nombre) else None


def eliminar_imagen_producto(imagen_url):
    nombre = _nombre_imagen_storage(imagen_url)
    if not nombre:
        return False

    _json_storage(
        "DELETE",
        "/object/" + PRODUCT_IMAGE_BUCKET,
        {"prefixes": [nombre]}
    )
    return True

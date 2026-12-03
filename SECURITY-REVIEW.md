# Revisión de seguridad

## Alcance

Revisión estática de autenticación, permisos, almacenamiento de archivos y
rutas sensibles. No se modificó código ni se ejecutaron pruebas. Las
estimaciones de severidad consideran los requisitos de roles descritos para la
aplicación y las condiciones necesarias para reproducir cada hallazgo.

## Hallazgos

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟠 HIGH | [app.py](./app.py) | 7566, 7654, 7758, 7915 | Las rutas para añadir, cambiar y eliminar productos de una cuenta, y para confirmarla, validan sesión y propiedad, pero no restringen el rol. Una cuenta abierta que siga perteneciendo a un usuario cuyo rol cambió a Consulta podría permitirle modificarla y confirmar una venta. | 9/10 |
| 2 | 🟡 MEDIUM | [almacenamiento_comprobantes.py](./almacenamiento_comprobantes.py), [almacenamiento_imagenes.py](./almacenamiento_imagenes.py) | 1-4, 185-202; 192-200 | Los comprobantes de compra se guardan en un bucket público y se sirven mediante URL pública. La autorización del endpoint que entrega la URL no protege el objeto una vez que su URL se filtra o comparte. | 9/10 |
| 3 | 🟡 MEDIUM | [app.py](./app.py) | 3886-3931 | Los endpoints de activar y desactivar productos permiten SuperAdmin y Administrador, aunque la política documentada para Administrador limita la edición posterior a cambiar el precio. | 10/10 |
| 4 | 🟡 MEDIUM | [app.py](./app.py) | 4720, 4747-4808, 4991 | El inicio de sesión no muestra limitación de intentos ni bloqueo progresivo y la política de contraseñas acepta seis caracteres. Esto aumenta el riesgo de adivinación de credenciales. | 8/10 |

## Recomendaciones

1. Definir explícitamente el alcance del rol Consulta y comprobar el rol en
   cada operación de cuenta, además de comprobar propietario y estado.
2. Guardar facturas en un bucket privado y entregar enlaces firmados de corta
   duración solo después de autorizar al usuario.
3. Restringir los endpoints de estado del producto al rol permitido por la
   política vigente.
4. Añadir limitación de intentos de inicio de sesión y una política de
   contraseñas acorde al riesgo de acceso al punto de venta.
5. Evaluar protección CSRF explícita y validación de origen en operaciones que
   cambian estado. Actualmente la cookie usa `SameSite=Lax`, que reduce parte
   del riesgo, pero no sustituye una política CSRF documentada.

## Controles observados

- `SECRET_KEY` es obligatoria y la aplicación rechaza valores de menos de 32
  caracteres.
- Las cookies de sesión usan `HttpOnly`, `SameSite=Lax` y `Secure` por defecto.
- Las contraseñas se guardan con `generate_password_hash`.
- El token de configuración inicial se valida en el servidor con
  `hmac.compare_digest` y el alta se deshabilita después del primer usuario.
- Las rutas con `roles_required` vuelven a consultar el usuario y la versión
  de sesión; el rol y la actividad de la cuenta se validan en servidor.
- Las imágenes se verifican por contenido con Pillow, se procesan y se suben
  con nombres UUID. La clave de servicio de Supabase se usa desde Flask.

## Límites

Esta revisión no ejercitó rutas en ejecución, configuración real de Supabase,
políticas del proveedor, despliegue, proxy HTTPS ni datos de producción.

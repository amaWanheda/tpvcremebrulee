# Configuración segura

Antes de iniciar la aplicación, configura `SECRET_KEY` con un valor aleatorio
de al menos 32 caracteres. No lo guardes en el repositorio. Cambiarlo invalida
las sesiones existentes.

Para crear el primer usuario, configura también `SETUP_TOKEN` con un valor
aleatorio de al menos 32 caracteres y escríbelo en la pantalla de configuración
inicial. Sin ese token, el endpoint de alta queda deshabilitado. Retíralo del
entorno después de crear el primer administrador.

La cookie de sesión se marca `Secure`, `HttpOnly` y `SameSite=Lax`. Sirve la
aplicación mediante HTTPS; usa `SESSION_COOKIE_SECURE=false` solo para pruebas
locales por HTTP y nunca expongas ese modo a una red pública.

`FLASK_DEBUG` está desactivado por defecto. No lo habilites en producción y usa
un servidor WSGI detrás de un proxy HTTPS para desplegar la aplicación.

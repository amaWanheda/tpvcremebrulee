// Botones "Iniciar conteo" ([data-iniciar-conteo]) de Inventario e
// Historial. Si ya hay un conteo en curso, lleva a ese.
(() => {
    "use strict";

    document.querySelectorAll("[data-iniciar-conteo]").forEach(boton => {
        boton.addEventListener("click", async () => {
            const confirmado = await window.confirmarAccion(
                "Se creará un conteo con todos los productos del inventario. " +
                "Podrás contar en varios ratos; el stock no cambia hasta que lo apliques.",
                {titulo: "Iniciar conteo de inventario", textoConfirmar: "Iniciar conteo"}
            );
            if (!confirmado) {
                return;
            }
            boton.disabled = true;
            try {
                const respuesta = await fetch("/api/inventario/conteos", {method: "POST"});
                const datos = await respuesta.json().catch(() => ({}));
                if (respuesta.ok && datos.ok) {
                    window.location.assign(datos.url);
                    return;
                }
                if (respuesta.status === 409 && datos.conteo_id) {
                    window.location.assign(`/inventario/conteos/${datos.conteo_id}/contar`);
                    return;
                }
                await window.mostrarAviso({
                    tipo: "error",
                    titulo: "No se pudo iniciar el conteo",
                    mensaje: datos.mensaje || "Inténtalo de nuevo."
                });
            } catch (error) {
                await window.mostrarAviso({
                    tipo: "error",
                    titulo: "Sin conexión",
                    mensaje: "No se pudo conectar con el servidor."
                });
            } finally {
                boton.disabled = false;
            }
        });
    });
})();

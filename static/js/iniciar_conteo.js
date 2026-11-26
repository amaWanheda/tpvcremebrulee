// Botones "Iniciar conteo" ([data-iniciar-conteo]) de Inventario e
// Historial. Si ya hay un conteo en curso, lleva a ese. Con [data-forzar]
// (SuperAdmin, antes de la fecha) pide un comentario en #modalConteoForzado.
(() => {
    "use strict";

    async function iniciar(cuerpo) {
        const respuesta = await fetch("/api/inventario/conteos", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(cuerpo || {})
        });
        const datos = await respuesta.json().catch(() => ({}));
        if (respuesta.ok && datos.ok) {
            window.location.assign(datos.url);
            return {ok: true};
        }
        if (respuesta.status === 409 && datos.conteo_id) {
            window.location.assign(`/inventario/conteos/${datos.conteo_id}/contar`);
            return {ok: true};
        }
        return {ok: false, mensaje: datos.mensaje || "Inténtalo de nuevo."};
    }

    async function avisarSinConexion() {
        await window.mostrarAviso({
            tipo: "error",
            titulo: "Sin conexión",
            mensaje: "No se pudo conectar con el servidor."
        });
    }

    document.querySelectorAll("[data-iniciar-conteo]:not([data-forzar])").forEach(boton => {
        boton.addEventListener("click", async () => {
            const quincena = boton.dataset.quincena;
            const confirmado = await window.confirmarAccion(
                (quincena ? `Conteo de la ${quincena}. ` : "") +
                "Se creará un conteo con todos los productos del inventario. " +
                "Podrás contar en varios ratos; el stock no cambia hasta que lo apliques.",
                {
                    titulo: boton.hasAttribute("data-inicial") ? "Iniciar conteo inicial" : "Iniciar conteo de inventario",
                    textoConfirmar: "Iniciar conteo"
                }
            );
            if (!confirmado) {
                return;
            }
            boton.disabled = true;
            try {
                const resultado = await iniciar();
                if (!resultado.ok) {
                    await window.mostrarAviso({
                        tipo: "error",
                        titulo: "No se pudo iniciar el conteo",
                        mensaje: resultado.mensaje
                    });
                }
            } catch (error) {
                await avisarSinConexion();
            } finally {
                boton.disabled = false;
            }
        });
    });

    // ---------- SuperAdmin: adelantar el conteo ----------

    const modal = document.getElementById("modalConteoForzado");
    if (!modal) {
        return;
    }
    const instancia = bootstrap.Modal.getOrCreateInstance(modal);
    const comentario = document.getElementById("conteoForzadoComentario");
    const confirmar = document.getElementById("confirmarConteoForzado");
    const error = document.getElementById("errorConteoForzado");
    const MINIMO = Number(comentario.dataset.minimo);
    const MAXIMO = Number(comentario.dataset.maximo);

    function actualizarContador() {
        const largo = comentario.value.trim().length;
        document.getElementById("conteoForzadoContador").textContent =
            largo < MINIMO
                ? `Obligatorio: mínimo ${MINIMO} caracteres (llevas ${largo}). Queda en la Auditoría.`
                : `${largo} de ${MAXIMO} caracteres. Queda en la Auditoría.`;
        confirmar.disabled = largo < MINIMO || largo > MAXIMO;
    }

    document.querySelectorAll("[data-iniciar-conteo][data-forzar]").forEach(boton => {
        boton.addEventListener("click", () => {
            modal.querySelector("[data-conteo-forzado-quincena]").textContent = boton.dataset.quincena;
            modal.querySelector("[data-conteo-forzado-apertura]").textContent = boton.dataset.apertura;
            comentario.value = "";
            error.hidden = true;
            actualizarContador();
            instancia.show();
        });
    });
    modal.addEventListener("shown.bs.modal", () => comentario.focus());
    comentario.addEventListener("input", actualizarContador);

    document.getElementById("formularioConteoForzado").addEventListener("submit", async evento => {
        evento.preventDefault();
        if (confirmar.disabled) {
            return;
        }
        confirmar.disabled = true;
        confirmar.textContent = "Iniciando…";
        try {
            const resultado = await iniciar({forzar: true, comentario: comentario.value});
            if (!resultado.ok) {
                error.textContent = resultado.mensaje;
                error.hidden = false;
                error.focus();
            }
        } catch (fallo) {
            error.textContent = "No se pudo conectar con el servidor.";
            error.hidden = false;
        } finally {
            confirmar.textContent = "Iniciar conteo";
            actualizarContador();
        }
    });
})();

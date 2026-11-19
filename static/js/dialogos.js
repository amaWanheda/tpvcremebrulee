(() => {
    const capaDialogo = document.getElementById("cbConfirmacionDialog");
    const panelDialogo = capaDialogo.querySelector(
        ".cb-confirmation-dialog"
    );
    const tituloDialogo = document.getElementById("cbConfirmacionTitulo");
    const iconoDialogo = document.getElementById("cbConfirmacionIcono");
    const mensajeDialogo = document.getElementById("cbConfirmacionMensaje");
    const botonAceptar = document.getElementById("cbConfirmacionAceptar");
    const botonCancelar = document.getElementById("cbConfirmacionCancelar");
    const botonCerrar = document.getElementById("cbConfirmacionCerrar");
    const tipos = {
        exito: {
            titulo: "Operación completada",
            icono: "✓"
        },
        error: {
            titulo: "Se produjo un error",
            icono: "×"
        },
        advertencia: {
            titulo: "Atención",
            icono: "!"
        },
        informacion: {
            titulo: "Información",
            icono: "i"
        }
    };
    const colaDialogos = [];
    let dialogoActivo = false;

    function normalizarOpciones(opciones) {
        if (typeof opciones === "string") {
            return {
                tipo: "informacion",
                mensaje: opciones
            };
        }
        return opciones && typeof opciones === "object" ? opciones : {};
    }

    function tipoValido(tipo) {
        return Object.prototype.hasOwnProperty.call(tipos, tipo)
            ? tipo
            : "informacion";
    }

    function suspenderModalAbierto() {
        const elemento = document.querySelector(".modal.show, .offcanvas.show");
        if (!elemento) {
            return Promise.resolve(null);
        }

        const esOffcanvas = elemento.classList.contains("offcanvas");
        const tipoEvento = esOffcanvas
            ? "hidden.bs.offcanvas"
            : "hidden.bs.modal";
        const instancia = esOffcanvas
            ? bootstrap.Offcanvas.getInstance(elemento)
            : bootstrap.Modal.getInstance(elemento);
        if (!instancia) {
            return Promise.resolve(null);
        }

        return new Promise(resolve => {
            elemento.addEventListener(
                tipoEvento,
                () => resolve({elemento, esOffcanvas}),
                {once: true}
            );
            instancia.hide();
        });
    }

    function restaurarModal(modal) {
        if (!modal || !modal.elemento.isConnected) {
            return Promise.resolve();
        }

        const tipoEvento = modal.esOffcanvas
            ? "shown.bs.offcanvas"
            : "shown.bs.modal";
        const instancia = modal.esOffcanvas
            ? bootstrap.Offcanvas.getOrCreateInstance(modal.elemento)
            : bootstrap.Modal.getOrCreateInstance(modal.elemento);

        return new Promise(resolve => {
            modal.elemento.addEventListener(tipoEvento, resolve, {once: true});
            instancia.show();
        });
    }

    function encolarDialogo(configuracion) {
        return new Promise(resolve => {
            colaDialogos.push({configuracion, resolve});
            procesarCola();
        });
    }

    async function procesarCola() {
        if (dialogoActivo) {
            return;
        }

        dialogoActivo = true;
        while (colaDialogos.length > 0) {
            const solicitud = colaDialogos.shift();
            await mostrarDialogo(solicitud.configuracion, solicitud.resolve);
        }
        dialogoActivo = false;
    }

    async function mostrarDialogo(configuracion, resolver) {
        const elementoActivo = document.activeElement;
        const modalSuspendido = await suspenderModalAbierto();
        const overflowAnterior = document.body.style.overflow;
        const tipo = tipoValido(configuracion.tipo);
        const estiloTipo = tipos[tipo];
        const esConfirmacion = configuracion.modo === "confirmacion";

        capaDialogo.dataset.tipo = tipo;
        tituloDialogo.textContent =
            configuracion.titulo || estiloTipo.titulo;
        iconoDialogo.textContent = estiloTipo.icono;
        mensajeDialogo.textContent = String(configuracion.mensaje ?? "");
        botonAceptar.textContent =
            configuracion.textoBoton ||
            configuracion.textoConfirmar ||
            (esConfirmacion ? "Confirmar" : "Aceptar");
        botonCancelar.hidden = !esConfirmacion;
        botonAceptar.classList.toggle(
            "btn-danger",
            configuracion.destructiva === true
        );
        botonAceptar.classList.toggle(
            "btn-primary",
            configuracion.destructiva !== true
        );
        document.body.style.overflow = "hidden";
        capaDialogo.hidden = false;
        capaDialogo.setAttribute("aria-hidden", "false");

        await new Promise(resolve => {
            let cerrando = false;
            const clickFondo = evento => {
                if (evento.target === capaDialogo) {
                    finalizar(false);
                }
            };
            const tecla = evento => {
                if (evento.key === "Escape") {
                    evento.preventDefault();
                    finalizar(false);
                    return;
                }
                if (evento.key !== "Tab") {
                    return;
                }

                const controles = esConfirmacion
                    ? [botonCerrar, botonCancelar, botonAceptar]
                    : [botonCerrar, botonAceptar];
                const primero = controles[0];
                const ultimo = controles[controles.length - 1];
                if (
                    !panelDialogo.contains(document.activeElement) ||
                    (evento.shiftKey && document.activeElement === primero)
                ) {
                    evento.preventDefault();
                    ultimo.focus();
                } else if (
                    !evento.shiftKey &&
                    document.activeElement === ultimo
                ) {
                    evento.preventDefault();
                    primero.focus();
                }
            };
            const limpiar = () => {
                botonAceptar.removeEventListener("click", alAceptar);
                botonCancelar.removeEventListener("click", alCancelar);
                botonCerrar.removeEventListener("click", alCancelar);
                capaDialogo.removeEventListener("click", clickFondo);
                document.removeEventListener("keydown", tecla);
            };

            const finalizar = async aceptado => {
                if (cerrando) {
                    return;
                }
                cerrando = true;
                limpiar();
                capaDialogo.hidden = true;
                capaDialogo.setAttribute("aria-hidden", "true");
                document.body.style.overflow = overflowAnterior;
                await restaurarModal(modalSuspendido);
                if (elementoActivo && elementoActivo.isConnected) {
                    elementoActivo.focus();
                }
                resolver(esConfirmacion ? aceptado : undefined);
                resolve();
            };
            const alAceptar = () => finalizar(true);
            const alCancelar = () => finalizar(false);
            botonAceptar.addEventListener("click", alAceptar);
            botonCancelar.addEventListener("click", alCancelar);
            botonCerrar.addEventListener("click", alCancelar);
            capaDialogo.addEventListener("click", clickFondo);
            document.addEventListener("keydown", tecla);

            window.requestAnimationFrame(() => botonAceptar.focus());
        });
    }

    window.mostrarAviso = opciones => {
        const normalizadas = normalizarOpciones(opciones);
        return encolarDialogo({
            ...normalizadas,
            modo: "aviso",
            tipo: tipoValido(normalizadas.tipo)
        });
    };

    window.confirmarAccion = (mensaje, opciones = {}) =>
        encolarDialogo({
            ...opciones,
            mensaje,
            modo: "confirmacion",
            tipo: tipoValido(opciones.tipo || "informacion")
        });

    document.addEventListener("click", async evento => {
        const enlace = evento.target.closest("[data-confirm-navigation]");
        if (!enlace) {
            return;
        }

        evento.preventDefault();
        if (await window.confirmarAccion(enlace.dataset.confirmNavigation)) {
            window.location.assign(enlace.href);
        }
    });
})();

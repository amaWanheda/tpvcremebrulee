// Impresión del ticket (comprobante) de una cuenta cobrada.
//
// imprimirTicket(cuentaId) carga /cuentas/<id>/ticket en un iframe oculto y
// llama a su print(): el cajero no sale de la caja. Al terminar o cancelar
// se elimina el iframe. Si el navegador bloquea algo, abre el ticket en una
// pestaña nueva. Nunca se imprime solo: siempre lo pide el usuario.
//
// El ancho del papel (58 u 80 mm) se recuerda en este PC (localStorage).

const CLAVE_ANCHO_TICKET = "tpv.anchoTicket";
const ANCHOS_TICKET = ["58", "80"];

function leerAnchoTicket() {
    try {
        const ancho = localStorage.getItem(CLAVE_ANCHO_TICKET);
        return ANCHOS_TICKET.includes(ancho) ? ancho : "80";
    } catch (error) {
        return "80";
    }
}

function guardarAnchoTicket(ancho) {
    try {
        localStorage.setItem(
            CLAVE_ANCHO_TICKET,
            ANCHOS_TICKET.includes(String(ancho)) ? String(ancho) : "80"
        );
    } catch (error) {
        // Sin almacenamiento (modo privado, bloqueado): se usa 80 mm.
    }
}

// cuentaId "prueba" = ticket de prueba con datos de ejemplo.
function urlTicket(cuentaId) {
    const base = cuentaId === "prueba"
        ? "/ticket/prueba"
        : `/cuentas/${encodeURIComponent(cuentaId)}/ticket`;
    return `${base}?ancho=${leerAnchoTicket()}`;
}

function abrirTicketEnPestana(url) {
    const ventana = window.open(url, "_blank", "noopener");
    if (!ventana && typeof mostrarAviso === "function") {
        mostrarAviso({
            tipo: "advertencia",
            titulo: "No se pudo imprimir",
            mensaje: "El navegador bloqueó la impresión. Permite las ventanas " +
                "emergentes para esta página e inténtalo de nuevo.",
            textoBoton: "Entendido"
        });
    }
}

function imprimirTicket(cuentaId) {
    const url = urlTicket(cuentaId);
    document.querySelectorAll("iframe.ticket-impresion").forEach((anterior) => anterior.remove());

    const iframe = document.createElement("iframe");
    iframe.className = "ticket-impresion";
    iframe.title = "Ticket para imprimir";
    iframe.setAttribute("aria-hidden", "true");
    iframe.tabIndex = -1;
    // Fuera de la vista pero con tamaño real (algunos navegadores no
    // imprimen un iframe de 0×0 o con display: none).
    Object.assign(iframe.style, {
        position: "fixed",
        right: "0",
        bottom: "0",
        width: "1px",
        height: "1px",
        border: "0",
        opacity: "0",
        pointerEvents: "none"
    });

    let terminado = false;
    let temporizador = null;
    const limpiar = () => {
        if (terminado) {
            return;
        }
        terminado = true;
        window.clearTimeout(temporizador);
        iframe.remove();
    };

    iframe.addEventListener("load", () => {
        try {
            const ventana = iframe.contentWindow;
            const documento = iframe.contentDocument;
            // Sesión caducada, 403/404...: no se imprime una página de error.
            if (!documento || !documento.querySelector("[data-ticket]")) {
                limpiar();
                if (typeof mostrarAviso === "function") {
                    mostrarAviso({
                        tipo: "error",
                        titulo: "No se pudo imprimir",
                        mensaje: "No se pudo cargar el ticket de esta cuenta.",
                        textoBoton: "Entendido"
                    });
                }
                return;
            }
            // Al cerrar el diálogo (imprimir o cancelar) se quita el iframe.
            ventana.addEventListener("afterprint", () => window.setTimeout(limpiar, 0));
            // Por si el navegador no avisa del final de la impresión.
            temporizador = window.setTimeout(limpiar, 120000);
            ventana.focus();
            ventana.print();
        } catch (error) {
            console.error("No se pudo imprimir en la página:", error);
            limpiar();
            abrirTicketEnPestana(url);
        }
    }, { once: true });

    iframe.src = url;
    document.body.appendChild(iframe);
}

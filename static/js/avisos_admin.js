// Avisos de disponibilidad para Administrador y SuperAdmin (base.html).
//
// - Contador de la campana (barra superior) y de "Disponibilidad" (barra
//   lateral): GET /api/disponibilidad/avisos/resumen cada 30 s y al volver
//   a la pestaña. Se oculta si es 0.
// - Panel lateral con los avisos abiertos y sus acciones (+1/+5/+10,
//   "Reponer…", "Descartar").
// - DisponibilidadAdmin: llamadas de reponer / fijar / descartar que usa
//   también la página /disponibilidad (una sola implementación).
//
// Tras cualquier cambio se lanza el evento "disponibilidad:cambio" en
// document para que la página se refresque.

const DisponibilidadAdmin = (() => {
    const INTERVALO_CONTADOR_MS = 30000;
    const MAXIMO_REPOSICION = 999;

    async function pedir(url, opciones = {}) {
        try {
            const response = await fetch(url, {
                ...opciones,
                headers: { "Content-Type": "application/json" }
            });
            const datos = await response.json().catch(() => ({}));
            if (!response.ok || datos.ok === false) {
                return {
                    ok: false,
                    mensaje: datos.mensaje || "No se pudo completar la acción",
                    datos
                };
            }
            return { ok: true, datos };
        } catch (error) {
            console.error("Error de disponibilidad:", error);
            return { ok: false, mensaje: "No se pudo conectar con el servidor." };
        }
    }

    function avisarCambio(detalle) {
        document.dispatchEvent(
            new CustomEvent("disponibilidad:cambio", { detail: detalle })
        );
        // El panel ya refleja el cambio: no se vuelve a pintar (no se
        // pierde el foco ni el mensaje).
        actualizarContador({ recargarPanel: false });
    }

    async function reponer(productoId, cantidad, motivo = null) {
        const resultado = await pedir(
            `/api/productos/${productoId}/disponibilidad/reponer`,
            {
                method: "POST",
                body: JSON.stringify(motivo ? { cantidad, motivo } : { cantidad })
            }
        );
        if (resultado.ok) {
            avisarCambio(resultado.datos);
        }
        return resultado;
    }

    // Sobrescribe la cantidad (PATCH de la parte 1): quien llama pide
    // confirmación antes.
    async function fijar(productoId, cantidad) {
        const resultado = await pedir(
            `/api/productos/${productoId}/disponibilidad`,
            {
                method: "PATCH",
                body: JSON.stringify({ cantidad_disponible: cantidad })
            }
        );
        if (resultado.ok) {
            avisarCambio(resultado.datos);
        }
        return resultado;
    }

    async function descartar(avisoId, motivo = null) {
        const resultado = await pedir(
            `/api/disponibilidad/avisos/${avisoId}/descartar`,
            {
                method: "POST",
                body: JSON.stringify(motivo ? { motivo } : {})
            }
        );
        if (resultado.ok) {
            avisarCambio({ aviso_id: avisoId });
        }
        return resultado;
    }

    // Entero entre 1 y 999 (o null si no es válido).
    function leerCantidadReposicion(texto) {
        const limpio = String(texto ?? "").trim();
        if (!/^\d+$/.test(limpio)) {
            return null;
        }
        const cantidad = Number(limpio);
        return cantidad >= 1 && cantidad <= MAXIMO_REPOSICION ? cantidad : null;
    }

    // "14:32" si es de hoy (día del negocio); si no, "24 nov 14:32".
    function horaAviso(iso) {
        const [fecha, hora = ""] = String(iso || "").split("T");
        const horaCorta = hora.slice(0, 5);
        if (fecha === hoyNegocioIso()) {
            return horaCorta;
        }
        const [anio, mes, dia] = fecha.split("-").map(Number);
        const diaMes = new Date(anio, mes - 1, dia).toLocaleDateString("es-CO", {
            day: "numeric",
            month: "short"
        }).replace(/\./g, "").replace(/ de /g, " ");
        return `${diaMes} ${horaCorta}`;
    }

    // ---------- Contador ----------

    let abiertos = null;

    async function actualizarContador({ recargarPanel = true } = {}) {
        try {
            const response = await fetch("/api/disponibilidad/avisos/resumen");
            const datos = await response.json();
            if (!response.ok || !datos.ok) {
                return;
            }
            const cambio = abiertos !== null && abiertos !== datos.abiertos;
            abiertos = datos.abiertos;
            pintarContador();
            if (cambio && recargarPanel && panelAbierto()) {
                cargarPanel({ conservarSiSeEscribe: true });
            }
        } catch (error) {
            // Sin red: se reintenta en el siguiente ciclo.
        }
    }

    function pintarContador() {
        document.querySelectorAll("[data-avisos-contador]").forEach((contador) => {
            contador.textContent = String(abiertos || 0);
            contador.classList.toggle("d-none", !abiertos);
        });
        const etiqueta = abiertos
            ? `Avisos de disponibilidad: ${abiertos} sin resolver`
            : "Avisos de disponibilidad: ninguno";
        document.querySelectorAll("[data-avisos-campana]").forEach((boton) => {
            boton.setAttribute("aria-label", etiqueta);
            boton.title = etiqueta;
        });
    }

    // ---------- Panel lateral ----------

    const panel = document.getElementById("panelAvisosDisponibilidad");
    const lista = document.getElementById("listaPanelAvisos");
    const estado = document.getElementById("estadoPanelAvisos");

    function panelAbierto() {
        return panel.classList.contains("show");
    }

    function escribiendoEnPanel() {
        const activo = document.activeElement;
        return Boolean(
            activo && lista.contains(activo) &&
            activo.tagName === "INPUT" && activo.value.trim() !== ""
        );
    }

    async function cargarPanel({ conservarSiSeEscribe = false } = {}) {
        if (conservarSiSeEscribe && escribiendoEnPanel()) {
            return;
        }
        if (!lista.children.length) {
            estado.textContent = "Cargando avisos...";
        }
        const resultado = await pedir("/api/disponibilidad/avisos");
        if (!resultado.ok) {
            estado.textContent = resultado.mensaje;
            return;
        }
        const avisos = resultado.datos.avisos;
        sincronizarLista(avisos);
        // Ver repararPanelLateral en base.html (Chrome dejaba el contenido
        // nuevo de un panel recién abierto sin pintar).
        repararPanelLateral(panel);
        if (!avisos.length) {
            estado.textContent = "No hay avisos sin resolver.";
        } else if (estado.textContent === "Cargando avisos...") {
            estado.textContent = "";
        }
        abiertos = avisos.length;
        pintarContador();
    }

    // Actualiza la lista en su sitio (por id de aviso): los avisos que
    // siguen conservan su elemento, así un refresco no quita el foco, lo
    // escrito ni una confirmación de "Descartar" abierta.
    function sincronizarLista(avisos) {
        const existentes = new Map(
            [...lista.children].map((elemento) => [elemento.dataset.avisoId, elemento])
        );
        const vigentes = avisos.map((aviso) => {
            const elemento = existentes.get(String(aviso.id));
            existentes.delete(String(aviso.id));
            if (!elemento) {
                return crearAviso(aviso);
            }
            pintarProductoAviso(elemento, aviso.producto);
            elemento.querySelector(".aviso-item-meta").textContent = textoQuien(aviso);
            return elemento;
        });
        existentes.forEach((elemento) => elemento.remove());
        vigentes.forEach((elemento, indice) => {
            if (lista.children[indice] !== elemento) {
                lista.insertBefore(elemento, lista.children[indice] || null);
            }
        });
    }

    function boton(texto, clase, etiqueta) {
        const elemento = document.createElement("button");
        elemento.type = "button";
        elemento.className = `btn btn-sm ${clase}`;
        elemento.textContent = texto;
        if (etiqueta) {
            elemento.setAttribute("aria-label", etiqueta);
        }
        return elemento;
    }

    function textoQuien(aviso) {
        const quien = aviso.avisado_por || "Automático";
        const extra = aviso.veces_avisado > 1
            ? ` · +${aviso.veces_avisado - 1} ${aviso.veces_avisado - 1 === 1 ? "aviso" : "avisos"}`
            : "";
        return `${quien} · ${horaAviso(aviso.fecha_ultimo_aviso)}${extra}`;
    }

    function crearAviso(aviso) {
        const producto = aviso.producto;
        const tarjeta = document.createElement("article");
        tarjeta.className = "aviso-item";
        tarjeta.dataset.avisoId = aviso.id;
        tarjeta.dataset.productoId = producto.id;

        const cabecera = document.createElement("div");
        cabecera.className = "aviso-item-cabecera";
        const nombre = document.createElement("strong");
        nombre.className = "aviso-item-nombre";
        nombre.textContent = producto.nombre;
        const etiqueta = document.createElement("span");
        etiqueta.className = "aviso-item-etiqueta";
        cabecera.append(nombre, etiqueta);

        const quien = document.createElement("p");
        quien.className = "aviso-item-meta";
        quien.textContent = textoQuien(aviso);

        const acciones = document.createElement("div");
        acciones.className = "aviso-item-acciones";
        [1, 5, 10].forEach((cantidad) => {
            const rapido = boton(
                `+${cantidad}`,
                "btn-outline-primary",
                `Reponer ${cantidad} de ${producto.nombre}`
            );
            rapido.addEventListener("click", () => reponerDesdePanel(tarjeta, cantidad, rapido));
            acciones.appendChild(rapido);
        });

        const formulario = document.createElement("form");
        formulario.className = "aviso-item-reponer";
        formulario.noValidate = true;
        const campo = document.createElement("input");
        campo.type = "number";
        campo.inputMode = "numeric";
        campo.min = "1";
        campo.max = String(MAXIMO_REPOSICION);
        campo.step = "1";
        campo.className = "form-control form-control-sm";
        campo.placeholder = "Reponer…";
        campo.setAttribute("aria-label", `Unidades a reponer de ${producto.nombre}`);
        const enviar = boton("Reponer", "btn-primary");
        enviar.type = "submit";
        formulario.append(campo, enviar);
        formulario.addEventListener("submit", (evento) => {
            evento.preventDefault();
            const cantidad = leerCantidadReposicion(campo.value);
            if (cantidad === null) {
                mostrarError(tarjeta, `Escribe un número entero entre 1 y ${MAXIMO_REPOSICION}`);
                campo.focus();
                return;
            }
            reponerDesdePanel(tarjeta, cantidad, enviar);
        });

        const abrirDescarte = boton("Descartar", "btn-link text-danger aviso-item-descartar-btn");
        acciones.append(formulario, abrirDescarte);

        // Confirmación en línea (el diálogo general cerraría el panel).
        const descarte = document.createElement("div");
        descarte.className = "aviso-item-descarte";
        descarte.hidden = true;
        const pregunta = document.createElement("p");
        pregunta.className = "mb-2 small";
        pregunta.textContent = "¿Descartar el aviso? Úsalo si hoy no se hará más.";
        const motivo = document.createElement("input");
        motivo.type = "text";
        motivo.maxLength = 250;
        motivo.className = "form-control form-control-sm mb-2";
        motivo.placeholder = "Motivo (opcional)";
        motivo.setAttribute("aria-label", `Motivo para descartar el aviso de ${producto.nombre}`);
        const confirmar = boton("Descartar aviso", "btn-danger");
        const cancelar = boton("Cancelar", "btn-outline-secondary");
        const botonesDescarte = document.createElement("div");
        botonesDescarte.className = "d-flex gap-2";
        botonesDescarte.append(cancelar, confirmar);
        descarte.append(pregunta, motivo, botonesDescarte);

        abrirDescarte.addEventListener("click", () => {
            descarte.hidden = false;
            abrirDescarte.setAttribute("aria-expanded", "true");
            motivo.focus();
        });
        cancelar.addEventListener("click", () => {
            descarte.hidden = true;
            abrirDescarte.setAttribute("aria-expanded", "false");
            abrirDescarte.focus();
        });
        confirmar.addEventListener("click", async () => {
            confirmar.disabled = true;
            const resultado = await descartar(aviso.id, motivo.value.trim() || null);
            confirmar.disabled = false;
            if (!resultado.ok) {
                mostrarError(tarjeta, resultado.mensaje);
                return;
            }
            quitarAviso(tarjeta, `Aviso de ${producto.nombre} descartado.`);
        });

        const error = document.createElement("p");
        error.className = "aviso-item-error";
        error.setAttribute("role", "alert");
        error.hidden = true;

        tarjeta.append(cabecera, quien, acciones, descarte, error);
        pintarProductoAviso(tarjeta, producto);
        return tarjeta;
    }

    function pintarProductoAviso(tarjeta, producto) {
        const etiqueta = tarjeta.querySelector(".aviso-item-etiqueta");
        etiqueta.replaceChildren(crearEtiquetaDisponibilidad(producto) || "");
    }

    function mostrarError(tarjeta, mensaje) {
        const error = tarjeta.querySelector(".aviso-item-error");
        error.textContent = mensaje || "";
        error.hidden = !mensaje;
    }

    function quitarAviso(tarjeta, mensaje) {
        const siguiente = tarjeta.nextElementSibling || tarjeta.previousElementSibling;
        tarjeta.remove();
        estado.textContent = lista.children.length
            ? mensaje
            : `${mensaje} No hay más avisos sin resolver.`;
        // El foco no se pierde al quitar el aviso.
        (siguiente?.querySelector("button") || panel.querySelector(".btn-close")).focus();
    }

    async function reponerDesdePanel(tarjeta, cantidad, botonPulsado) {
        mostrarError(tarjeta, "");
        botonPulsado.disabled = true;
        const resultado = await reponer(Number(tarjeta.dataset.productoId), cantidad);
        botonPulsado.disabled = false;
        if (!resultado.ok) {
            mostrarError(tarjeta, resultado.mensaje);
            return;
        }
        const nombre = tarjeta.querySelector(".aviso-item-nombre").textContent;
        if (!resultado.datos.aviso_abierto) {
            quitarAviso(tarjeta, `${resultado.datos.mensaje}. Aviso resuelto.`);
            return;
        }
        // Sigue quedando poco: el aviso sigue abierto con la cantidad nueva.
        pintarProductoAviso(tarjeta, resultado.datos.producto);
        tarjeta.querySelector(".aviso-item-reponer input").value = "";
        estado.textContent = `${resultado.datos.mensaje}. ${nombre} sigue con pocas unidades.`;
    }

    // ---------- Inicio ----------

    if (panel) {
        panel.addEventListener("show.bs.offcanvas", () => cargarPanel());
    }
    actualizarContador();
    window.setInterval(() => {
        if (document.visibilityState === "visible") {
            actualizarContador();
        }
    }, INTERVALO_CONTADOR_MS);
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") {
            actualizarContador();
        }
    });

    return {
        reponer,
        fijar,
        descartar,
        leerCantidadReposicion,
        horaAviso,
        actualizarContador,
        MAXIMO_REPOSICION
    };
})();

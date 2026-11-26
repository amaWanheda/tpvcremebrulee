// Pantalla de conteo de inventario (pensada para el móvil en la bodega).
// Cada cantidad se guarda al salir del campo; otros dispositivos ven los
// cambios al volver a la pestaña o cada 20 s. Conteo ciego por defecto.
(() => {
    "use strict";

    const CONTEO = window.CONTEO_INVENTARIO;
    if (!CONTEO) {
        return;
    }

    const CLAVE_MOSTRAR_STOCK = "tpv.conteoMostrarStock";
    const INTERVALO_SINCRONIZAR = 20000;
    const $ = id => document.getElementById(id);
    const items = [...document.querySelectorAll(".conteo-item")];
    const porLinea = new Map(items.map(item => [Number(item.dataset.linea), item]));
    const estado = new Map();   // linea → {guardado, pendiente, guardando}
    let saliendo = false;

    function normalizar(texto) {
        return String(texto || "")
            .normalize("NFD")
            .replace(/[̀-ͯ]/g, "")
            .toLowerCase()
            .trim();
    }

    function campo(item) {
        return item.querySelector(".conteo-cantidad");
    }

    function valorCampo(item) {
        const texto = campo(item).value.trim().replace(",", ".");
        return texto === "" ? null : Number(texto);
    }

    function mostrarEstado(item, texto, clase = "") {
        const indicador = item.querySelector(".conteo-item-estado");
        indicador.textContent = texto;
        indicador.className = `conteo-item-estado ${clase}`.trim();
    }

    function pintarProgreso(progreso) {
        const {contados, total} = progreso;
        $("conteoProgresoTexto").textContent = `${contados} de ${total} contados`;
        const barra = $("conteoProgreso");
        barra.setAttribute("aria-valuenow", String(contados));
        barra.querySelector(".progress-bar").style.width =
            `${total ? (100 * contados / total) : 0}%`;
        document.querySelectorAll("[data-grupo]").forEach(grupo => {
            const delGrupo = grupo.querySelectorAll(".conteo-item");
            const hechos = grupo.querySelectorAll(".conteo-item.contado");
            grupo.querySelector("[data-grupo-cuenta]").textContent =
                `${hechos.length}/${delGrupo.length}`;
        });
    }

    function progresoLocal() {
        return {
            contados: items.filter(item => item.classList.contains("contado")).length,
            total: CONTEO.total
        };
    }

    async function guardar(item) {
        const linea = Number(item.dataset.linea);
        const info = estado.get(linea) || {guardado: undefined};
        estado.set(linea, info);
        const valor = valorCampo(item);

        if (valor !== null && (!Number.isFinite(valor) || valor < 0)) {
            mostrarEstado(item, "Cantidad no válida", "error");
            return;
        }
        if (valor !== null && item.dataset.entera === "true" && !Number.isInteger(valor)) {
            mostrarEstado(item, "Se cuenta en unidades enteras", "error");
            return;
        }
        if (info.guardado === valor && !info.pendiente) {
            return;
        }
        if (info.guardando) {
            info.pendiente = true;
            return;
        }

        info.guardando = true;
        info.pendiente = false;
        mostrarEstado(item, "Guardando…", "guardando");
        try {
            const respuesta = await fetch(
                `/api/inventario/conteos/${CONTEO.id}/lineas/${linea}`,
                {
                    method: "PUT",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({cantidad_contada: valor})
                }
            );
            const datos = await respuesta.json();
            if (!respuesta.ok || !datos.ok) {
                if (respuesta.status === 409) {
                    mostrarEstado(item, "El conteo ya no está en curso", "error");
                    setTimeout(() => window.location.reload(), 1500);
                    return;
                }
                info.pendiente = true;
                mostrarEstado(item, datos.mensaje || "No se guardó. Reintenta", "error");
                return;
            }
            info.guardado = datos.linea.cantidad_contada;
            item.classList.toggle("contado", info.guardado !== null);
            mostrarEstado(
                item,
                info.guardado === null ? "Sin contar" : "✓ Guardado",
                info.guardado === null ? "" : "guardado"
            );
            pintarProgreso(datos.progreso);
        } catch (error) {
            info.pendiente = true;
            mostrarEstado(item, "Sin conexión: se guardará al reintentar", "error");
        } finally {
            info.guardando = false;
            if (info.pendiente && valorCampo(item) !== info.guardado) {
                guardar(item);
            } else if (valorCampo(item) === info.guardado) {
                info.pendiente = false;
            }
        }
    }

    // Cantidades guardadas desde otros dispositivos (no toca el campo que
    // se está escribiendo ni los que tienen cambios sin guardar).
    async function sincronizar() {
        try {
            const respuesta = await fetch(`/api/inventario/conteos/${CONTEO.id}`, {cache: "no-store"});
            const datos = await respuesta.json();
            if (!respuesta.ok || !datos.ok) {
                return;
            }
            if (datos.estado !== "borrador") {
                window.location.reload();
                return;
            }
            datos.lineas.forEach(({id, cantidad_contada: cantidad}) => {
                const item = porLinea.get(id);
                if (!item || document.activeElement === campo(item)) {
                    return;
                }
                const info = estado.get(id) || {};
                if (info.guardando || info.pendiente) {
                    return;
                }
                if (valorCampo(item) !== cantidad) {
                    campo(item).value = cantidad === null ? "" : String(cantidad);
                    item.classList.toggle("contado", cantidad !== null);
                    mostrarEstado(item, cantidad === null ? "Sin contar" : "✓ Guardado (otro dispositivo)", cantidad === null ? "" : "guardado");
                }
                estado.set(id, {...info, guardado: cantidad});
            });
            pintarProgreso(datos.progreso);
            $("conteoSincronizado").textContent = "";
        } catch (error) {
            $("conteoSincronizado").textContent = "· sin conexión";
        }
    }

    items.forEach(item => {
        const entrada = campo(item);
        const linea = Number(item.dataset.linea);
        estado.set(linea, {guardado: valorCampo(item)});
        entrada.addEventListener("change", () => guardar(item));
        entrada.addEventListener("blur", () => guardar(item));
        entrada.addEventListener("input", () => {
            const info = estado.get(linea);
            if (valorCampo(item) !== info.guardado) {
                mostrarEstado(item, "Sin guardar", "pendiente");
            }
        });
        entrada.addEventListener("keydown", evento => {
            if (evento.key !== "Enter") {
                return;
            }
            evento.preventDefault();
            const visibles = items.filter(i => !i.hidden);
            const siguiente = visibles[visibles.indexOf(item) + 1];
            if (siguiente) {
                campo(siguiente).focus();
                campo(siguiente).select();
            } else {
                entrada.blur();
            }
        });
    });

    // Buscador: sin tildes ni mayúsculas.
    $("conteoBuscar").addEventListener("input", () => {
        const texto = normalizar($("conteoBuscar").value);
        let visibles = 0;
        items.forEach(item => {
            item.hidden = Boolean(texto) && !normalizar(item.dataset.nombre).includes(texto);
            visibles += item.hidden ? 0 : 1;
        });
        document.querySelectorAll("[data-grupo]").forEach(grupo => {
            grupo.hidden = ![...grupo.querySelectorAll(".conteo-item")].some(item => !item.hidden);
        });
        $("conteoSinResultados").hidden = visibles > 0;
    });

    // Conteo ciego por defecto; la preferencia se recuerda en este equipo.
    const interruptor = $("conteoMostrarStock");
    function aplicarMostrarStock() {
        document.querySelectorAll("[data-stock]").forEach(stock => {
            stock.hidden = !interruptor.checked;
        });
        $("conteoCiegoAviso").hidden = interruptor.checked;
    }
    try {
        interruptor.checked = localStorage.getItem(CLAVE_MOSTRAR_STOCK) === "1";
    } catch (error) {
        interruptor.checked = false;
    }
    interruptor.addEventListener("change", () => {
        try {
            localStorage.setItem(CLAVE_MOSTRAR_STOCK, interruptor.checked ? "1" : "0");
        } catch (error) {
            // Sin almacenamiento: solo esta vista.
        }
        aplicarMostrarStock();
    });
    aplicarMostrarStock();

    // Antes de revisar, guarda lo que quede pendiente.
    $("conteoRevisar").addEventListener("click", async evento => {
        const pendientes = items.filter(item => {
            const info = estado.get(Number(item.dataset.linea)) || {};
            return valorCampo(item) !== info.guardado || info.guardando;
        });
        if (!pendientes.length) {
            return;
        }
        evento.preventDefault();
        await Promise.all(pendientes.map(guardar));
        window.location.assign($("conteoRevisar").href);
    });

    $("conteoCancelar").addEventListener("click", async () => {
        const confirmado = await window.confirmarAccion(
            "¿Cancelar el conteo? Se descartan las cantidades contadas y el stock no cambia.",
            {destructiva: true, textoConfirmar: "Cancelar conteo", titulo: "Cancelar conteo"}
        );
        if (!confirmado) {
            return;
        }
        const respuesta = await fetch(`/api/inventario/conteos/${CONTEO.id}/cancelar`, {method: "POST"});
        const datos = await respuesta.json().catch(() => ({}));
        if (!respuesta.ok || !datos.ok) {
            await window.mostrarAviso({tipo: "error", titulo: "No se pudo cancelar", mensaje: datos.mensaje || "Inténtalo de nuevo."});
            return;
        }
        saliendo = true;
        window.location.assign(CONTEO.urlInventario);
    });

    // Aviso si se sale con cambios sin guardar.
    window.addEventListener("beforeunload", evento => {
        if (saliendo) {
            return;
        }
        const sinGuardar = items.some(item => {
            const info = estado.get(Number(item.dataset.linea)) || {};
            return valorCampo(item) !== info.guardado;
        });
        if (sinGuardar) {
            evento.preventDefault();
            evento.returnValue = "";
        }
    });

    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") {
            sincronizar();
        }
    });
    setInterval(() => {
        if (document.visibilityState === "visible") {
            sincronizar();
        }
    }, INTERVALO_SINCRONIZAR);

    pintarProgreso(progresoLocal());
})();

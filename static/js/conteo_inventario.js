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
    const items = [...document.querySelectorAll(".conteo-item[data-linea]")];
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

    // Conteo inicial: precio por unidad de los artículos sin precio.
    function campoPrecio(item) {
        return item.querySelector(".conteo-precio");
    }

    function valorPrecio(item) {
        const entrada = campoPrecio(item);
        if (!entrada) {
            return undefined;
        }
        const texto = entrada.value.trim().replace(",", ".");
        return texto === "" ? null : Number(texto);
    }

    // Lo que hay en pantalla, comparable con lo guardado.
    function claveItem(item) {
        return JSON.stringify([valorCampo(item), valorPrecio(item) ?? null]);
    }

    function textoGuardado(item, cantidad) {
        if (cantidad === null) {
            return ["Sin contar", ""];
        }
        if (campoPrecio(item) && cantidad > 0 && !(valorPrecio(item) > 0)) {
            return ["✓ Guardado · falta el precio por unidad", "pendiente"];
        }
        return ["✓ Guardado", "guardado"];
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
        const info = estado.get(linea) || {clave: undefined};
        estado.set(linea, info);
        const valor = valorCampo(item);
        const precio = valorPrecio(item);
        const clave = claveItem(item);

        if (valor !== null && (!Number.isFinite(valor) || valor < 0)) {
            mostrarEstado(item, "Cantidad no válida", "error");
            return;
        }
        if (valor !== null && item.dataset.entera === "true" && !Number.isInteger(valor)) {
            mostrarEstado(item, "Se cuenta en unidades enteras", "error");
            return;
        }
        if (precio !== undefined && precio !== null && (!Number.isFinite(precio) || precio <= 0)) {
            mostrarEstado(item, "El precio debe ser mayor que cero", "error");
            return;
        }
        if (info.clave === clave && !info.pendiente) {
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
                    body: JSON.stringify(
                        precio === undefined
                            ? {cantidad_contada: valor}
                            : {cantidad_contada: valor, precio_unitario: precio}
                    )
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
            info.clave = clave;
            item.classList.toggle("contado", datos.linea.cantidad_contada !== null);
            mostrarEstado(item, ...textoGuardado(item, datos.linea.cantidad_contada));
            pintarProgreso(datos.progreso);
        } catch (error) {
            info.pendiente = true;
            mostrarEstado(item, "Sin conexión: se guardará al reintentar", "error");
        } finally {
            info.guardando = false;
            if (info.pendiente && claveItem(item) !== info.clave) {
                guardar(item);
            } else if (claveItem(item) === info.clave) {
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
            datos.lineas.forEach(({id, cantidad_contada: cantidad, precio_unitario: precio}) => {
                const item = porLinea.get(id);
                if (
                    !item ||
                    document.activeElement === campo(item) ||
                    (campoPrecio(item) && document.activeElement === campoPrecio(item))
                ) {
                    return;
                }
                const info = estado.get(id) || {};
                if (info.guardando || info.pendiente) {
                    return;
                }
                const remota = JSON.stringify([cantidad, campoPrecio(item) ? precio : null]);
                if (claveItem(item) !== remota) {
                    campo(item).value = cantidad === null ? "" : String(cantidad);
                    if (campoPrecio(item)) {
                        campoPrecio(item).value = precio === null ? "" : String(precio);
                    }
                    item.classList.toggle("contado", cantidad !== null);
                    mostrarEstado(item, ...textoGuardado(item, cantidad));
                }
                estado.set(id, {...info, clave: remota});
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
        estado.set(linea, {clave: claveItem(item)});
        if (valorCampo(item) !== null) {
            mostrarEstado(item, ...textoGuardado(item, valorCampo(item)));
        }
        [entrada, campoPrecio(item)].filter(Boolean).forEach(control => {
            control.addEventListener("change", () => guardar(item));
            control.addEventListener("blur", () => guardar(item));
            control.addEventListener("input", () => {
                const info = estado.get(linea);
                if (claveItem(item) !== info.clave) {
                    mostrarEstado(item, "Sin guardar", "pendiente");
                }
            });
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
            return claveItem(item) !== info.clave || info.guardando;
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
            return claveItem(item) !== info.clave;
        });
        if (sinGuardar) {
            evento.preventDefault();
            evento.returnValue = "";
        }
    });

    if (CONTEO.inicial) {
        const modalArticulo = window.bootstrap.Modal.getOrCreateInstance($("modalArticuloConteo"));
        const errorArticulo = $("errorArticuloConteo");

        $("conteoAnadirArticulo").addEventListener("click", () => {
            $("formularioArticuloConteo").reset();
            errorArticulo.hidden = true;
            modalArticulo.show();
        });
        $("modalArticuloConteo").addEventListener("shown.bs.modal", () => $("articuloConteoNombre").focus());

        $("formularioArticuloConteo").addEventListener("submit", async evento => {
            evento.preventDefault();
            const boton = $("guardarArticuloConteo");
            const datos = {
                nombre: $("articuloConteoNombre").value.trim(),
                categoria: $("articuloConteoCategoria").value.trim(),
                unidad: $("articuloConteoUnidad").value.trim(),
                cantidad: $("articuloConteoCantidad").value,
                precio_unitario: $("articuloConteoPrecio").value
            };
            if (Object.values(datos).some(valor => String(valor).trim() === "")) {
                errorArticulo.textContent = "Completa todos los campos: nombre, categoría, unidad, cantidad y precio por unidad.";
                errorArticulo.hidden = false;
                errorArticulo.focus();
                return;
            }
            boton.disabled = true;
            try {
                const respuesta = await fetch(`/api/inventario/conteos/${CONTEO.id}/articulos`, {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify(datos)
                });
                const resultado = await respuesta.json().catch(() => ({}));
                if (!respuesta.ok || !resultado.ok) {
                    errorArticulo.textContent = resultado.mensaje || "No se pudo añadir el artículo.";
                    errorArticulo.hidden = false;
                    errorArticulo.focus();
                    return;
                }
                saliendo = true;
                window.location.reload();
            } catch (error) {
                errorArticulo.textContent = "No se pudo conectar con el servidor.";
                errorArticulo.hidden = false;
            } finally {
                boton.disabled = false;
            }
        });

        document.querySelectorAll("[data-quitar-articulo]").forEach(boton => {
            boton.addEventListener("click", async () => {
                const respuesta = await fetch(
                    `/api/inventario/conteos/${CONTEO.id}/articulos/${boton.dataset.quitarArticulo}`,
                    {method: "DELETE"}
                );
                if (respuesta.ok) {
                    saliendo = true;
                    window.location.reload();
                }
            });
        });
    }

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

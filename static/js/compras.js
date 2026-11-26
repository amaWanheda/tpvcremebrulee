// "Nueva compra" del inventario: cabecera, líneas, comprobantes (foto o PDF)
// y envío multipart con progreso. Los límites y el umbral del comprobante
// obligatorio llegan del backend en window.CONFIG_COMPRA.
(() => {
    "use strict";

    const CONFIG = window.CONFIG_COMPRA;
    const modal = document.getElementById("modalNuevaCompra");
    if (!CONFIG || !modal) {
        return;
    }

    // Fotos: lado mayor 2000 px y JPEG al 80 %: legibles y ligeras (Vercel
    // acepta como máximo 4,5 MB por petición).
    const LADO_MAXIMO_FOTO = 2000;
    const CALIDAD_FOTO = 0.8;
    const MAXIMO_RESULTADOS = 8;

    const $ = id => document.getElementById(id);
    const formulario = $("formularioNuevaCompra");
    const listaLineas = $("compraLineas");
    const plantillaLinea = $("plantillaLineaCompra");
    const listaArchivos = $("compraArchivos");
    const entradaArchivo = $("compraArchivoEntrada");
    const botonRegistrar = $("compraRegistrar");
    const cajaError = $("errorNuevaCompra");

    const lineas = new Map();   // <li> → estado de la línea
    const archivos = [];        // comprobantes adjuntos
    let saldos = null;          // {Efectivo, Banco} del Fondo
    let enviando = false;
    let registrada = false;
    let contadorLinea = 0;
    let contadorArchivo = 0;
    // Artículos ya contados en el conteo en borrador (aviso por línea).
    const contadosEnConteo = new Set((CONFIG.contados_en_conteo || []).map(Number));

    const instanciaModal = window.bootstrap?.Modal
        ? window.bootstrap.Modal.getOrCreateInstance(modal)
        : null;


    // ---------- Utilidades ----------

    function normalizar(texto) {
        return String(texto || "")
            .normalize("NFD")
            .replace(/[̀-ͯ]/g, "")
            .toLowerCase()
            .trim();
    }

    function dinero(valor) {
        const decimales = Math.abs(valor) < 100 && valor % 1 !== 0 ? 2 : 0;
        return "$" + Number(valor || 0).toLocaleString("es-CO", {
            minimumFractionDigits: decimales,
            maximumFractionDigits: decimales
        });
    }

    // "2026-11-15" → "15/11".
    function fechaCorta(iso) {
        const [, mes, dia] = iso.split("-");
        return `${dia}/${mes}`;
    }

    function megas(bytes) {
        const mb = bytes / (1024 * 1024);
        return mb >= 0.1
            ? `${mb.toLocaleString("es-CO", {maximumFractionDigits: 1})} MB`
            : `${Math.max(1, Math.round(bytes / 1024))} KB`;
    }

    function numero(campo) {
        const valor = Number(campo.value);
        return campo.value !== "" && Number.isFinite(valor) ? valor : 0;
    }

    function mostrarError(mensaje) {
        cajaError.textContent = mensaje;
        cajaError.hidden = !mensaje;
        if (mensaje) {
            cajaError.focus();
        }
    }


    // ---------- Líneas ----------

    function productosUsados(excepto) {
        const usados = new Set();
        lineas.forEach((estado, li) => {
            if (li !== excepto && estado.producto) {
                usados.add(normalizar(estado.producto.nombre));
            }
        });
        return usados;
    }

    function unidadLinea(estado, li) {
        if (!estado.producto) {
            return "";
        }
        return estado.producto.nuevo
            ? li.querySelector(".compra-nuevo-unidad").value.trim()
            : estado.producto.unidad;
    }

    function crearLinea() {
        const n = ++contadorLinea;
        const li = plantillaLinea.content.firstElementChild.cloneNode(true);
        // fuente: el último importe escrito ("total" o "unitario"); el
        // otro se calcula a partir de él y de la cantidad.
        const estado = {producto: null, activo: -1, opciones: [], fuente: "total"};
        lineas.set(li, estado);

        const campo = li.querySelector(".compra-buscador-campo");
        const listaOpciones = li.querySelector(".compra-buscador-lista");
        const ids = {
            producto: `compraLinea${n}Producto`,
            lista: `compraLinea${n}Opciones`,
            cantidad: `compraLinea${n}Cantidad`,
            precio: `compraLinea${n}Precio`,
            unitario: `compraLinea${n}PrecioUnitario`,
            unidad: `compraLinea${n}Unidad`,
            categoria: `compraLinea${n}Categoria`
        };
        campo.id = ids.producto;
        listaOpciones.id = ids.lista;
        campo.setAttribute("aria-controls", ids.lista);
        li.querySelector(".compra-producto > .form-label").htmlFor = ids.producto;
        const [etiquetaCantidad, etiquetaPrecio, etiquetaUnitario] =
            li.querySelectorAll(".compra-linea-importes .form-label");
        li.querySelector(".compra-cantidad").id = ids.cantidad;
        etiquetaCantidad.htmlFor = ids.cantidad;
        li.querySelector(".compra-precio").id = ids.precio;
        etiquetaPrecio.htmlFor = ids.precio;
        li.querySelector(".compra-precio-unitario").id = ids.unitario;
        etiquetaUnitario.htmlFor = ids.unitario;
        li.querySelector(".compra-unitario").id = `compraLinea${n}Variacion`;
        li.querySelector(".compra-precio-unitario").setAttribute(
            "aria-describedby", `compraLinea${n}Variacion`
        );
        const [etiquetaUnidad, etiquetaCategoria] =
            li.querySelectorAll(".compra-producto-nuevo .form-label");
        li.querySelector(".compra-nuevo-unidad").id = ids.unidad;
        etiquetaUnidad.htmlFor = ids.unidad;
        li.querySelector(".compra-nuevo-categoria").id = ids.categoria;
        etiquetaCategoria.htmlFor = ids.categoria;

        campo.addEventListener("input", () => mostrarOpciones(li));
        campo.addEventListener("focus", () => mostrarOpciones(li));
        campo.addEventListener("blur", () => {
            // Deja terminar el clic en una opción antes de cerrar.
            setTimeout(() => cerrarOpciones(li), 150);
        });
        campo.addEventListener("keydown", evento => teclaBuscador(li, evento));
        listaOpciones.addEventListener("mousedown", evento => evento.preventDefault());
        listaOpciones.addEventListener("click", evento => {
            const opcion = evento.target.closest("[role='option']");
            if (opcion && opcion.getAttribute("aria-disabled") !== "true") {
                elegirOpcion(li, Number(opcion.dataset.indice));
            }
        });

        li.querySelector(".compra-producto-cambiar").addEventListener("click", () => {
            const anterior = estado.producto;
            estado.producto = null;
            li.querySelector(".compra-buscador").hidden = false;
            li.querySelector(".compra-producto-elegido").hidden = true;
            li.querySelector(".compra-producto-nuevo").hidden = true;
            campo.value = anterior ? anterior.nombre : "";
            campo.focus();
            campo.select();
            actualizar();
        });

        li.querySelector(".compra-linea-quitar").addEventListener("click", () => {
            const siguiente = li.nextElementSibling || li.previousElementSibling;
            lineas.delete(li);
            li.remove();
            renumerar();
            actualizar();
            (siguiente?.querySelector("input") || $("compraAnadirLinea")).focus();
        });

        // Precio total ⇄ precio por unidad (redondeo a pesos). Se envía el
        // total de la línea, como siempre.
        const campoCantidad = li.querySelector(".compra-cantidad");
        const campoTotal = li.querySelector(".compra-precio");
        const campoUnitario = li.querySelector(".compra-precio-unitario");
        campoTotal.addEventListener("input", () => {
            estado.fuente = "total";
            enlazarImportes(li);
        });
        campoUnitario.addEventListener("input", () => {
            estado.fuente = "unitario";
            enlazarImportes(li);
        });
        campoCantidad.addEventListener("input", () => enlazarImportes(li));

        li.querySelectorAll("input").forEach(entrada =>
            entrada.addEventListener("input", actualizar)
        );

        listaLineas.appendChild(li);
        renumerar();
        actualizar();
        return li;
    }

    function enlazarImportes(li) {
        const estado = lineas.get(li);
        const cantidad = numero(li.querySelector(".compra-cantidad"));
        const campoTotal = li.querySelector(".compra-precio");
        const campoUnitario = li.querySelector(".compra-precio-unitario");
        if (!(cantidad > 0)) {
            return;
        }
        if (estado.fuente === "unitario") {
            const unitario = numero(campoUnitario);
            campoTotal.value = campoUnitario.value === "" ? "" : String(Math.round(unitario * cantidad));
        } else {
            const total = numero(campoTotal);
            campoUnitario.value = campoTotal.value === "" ? "" : String(Math.round(total / cantidad));
        }
    }

    // "Antes $3.600/kg → ahora $3.800/kg, +5,6 %" y aviso si pasa de ±50 %.
    function variacionPrecio(estado, cantidad, total, unidad) {
        const anterior = estado.producto && !estado.producto.nuevo
            ? Number(estado.producto.precio_unitario) || 0
            : 0;
        if (!(anterior > 0) || !(cantidad > 0) || !(total > 0)) {
            return {texto: "", aviso: false};
        }
        const ahora = total / cantidad;
        const cambio = (ahora - anterior) / anterior * 100;
        const signo = cambio > 0 ? "+" : cambio < 0 ? "−" : "";
        const porcentaje = Math.abs(cambio).toLocaleString("es-CO", {maximumFractionDigits: 1});
        const aviso = Math.abs(cambio) > CONFIG.variacion_aviso;
        return {
            texto: `Antes ${dinero(anterior)}/${unidad} → ahora ${dinero(ahora)}/${unidad}, ${signo}${porcentaje} %` +
                (aviso ? ` · ⚠ revisa: cambia más del ${CONFIG.variacion_aviso} %` : ""),
            aviso
        };
    }

    function renumerar() {
        const todas = [...listaLineas.children];
        todas.forEach((li, indice) => {
            li.querySelector(".compra-linea-numero").textContent =
                `Producto ${indice + 1}`;
            const quitar = li.querySelector(".compra-linea-quitar");
            quitar.setAttribute("aria-label", `Quitar producto ${indice + 1}`);
            quitar.hidden = todas.length === 1;
        });
    }

    function mostrarOpciones(li) {
        const estado = lineas.get(li);
        const campo = li.querySelector(".compra-buscador-campo");
        const lista = li.querySelector(".compra-buscador-lista");
        const texto = normalizar(campo.value);
        const usados = productosUsados(li);

        const coincidencias = CONFIG.productos.filter(producto =>
            !texto || normalizar(producto.nombre).includes(texto)
        );
        // Primero los que empiezan por el texto buscado.
        coincidencias.sort((a, b) =>
            Number(!normalizar(a.nombre).startsWith(texto)) -
            Number(!normalizar(b.nombre).startsWith(texto))
        );
        estado.opciones = coincidencias.slice(0, MAXIMO_RESULTADOS).map(producto => ({
            producto,
            usado: usados.has(normalizar(producto.nombre))
        }));
        const exacto = CONFIG.productos.some(p => normalizar(p.nombre) === texto);
        if (texto && !exacto && !usados.has(texto)) {
            estado.opciones.push({
                producto: {nombre: campo.value.trim(), nuevo: true},
                usado: false
            });
        }

        lista.replaceChildren(...estado.opciones.map((opcion, indice) => {
            const elemento = document.createElement("li");
            elemento.id = `${lista.id}-${indice}`;
            elemento.setAttribute("role", "option");
            elemento.dataset.indice = indice;
            elemento.className = "compra-opcion";
            if (opcion.producto.nuevo) {
                elemento.classList.add("compra-opcion-nueva");
                elemento.textContent = `＋ Crear «${opcion.producto.nombre}» como producto nuevo`;
            } else {
                const nombre = document.createElement("span");
                nombre.textContent = opcion.producto.nombre;
                const unidad = document.createElement("span");
                unidad.className = "compra-opcion-unidad";
                unidad.textContent = opcion.usado
                    ? "ya está en la compra"
                    : opcion.producto.unidad;
                elemento.append(nombre, unidad);
            }
            if (opcion.usado) {
                elemento.setAttribute("aria-disabled", "true");
            }
            return elemento;
        }));
        if (!estado.opciones.length) {
            const vacio = document.createElement("li");
            vacio.className = "compra-opcion-vacia";
            vacio.textContent = "Escribe el nombre del producto";
            lista.replaceChildren(vacio);
        }
        estado.activo = -1;
        lista.hidden = false;
        campo.setAttribute("aria-expanded", "true");
        campo.removeAttribute("aria-activedescendant");
    }

    function cerrarOpciones(li) {
        const campo = li.querySelector(".compra-buscador-campo");
        li.querySelector(".compra-buscador-lista").hidden = true;
        campo.setAttribute("aria-expanded", "false");
        campo.removeAttribute("aria-activedescendant");
    }

    function marcarActiva(li, indice) {
        const estado = lineas.get(li);
        const campo = li.querySelector(".compra-buscador-campo");
        const opciones = li.querySelectorAll("[role='option']");
        estado.activo = indice;
        opciones.forEach((opcion, i) => opcion.classList.toggle("activa", i === indice));
        if (opciones[indice]) {
            campo.setAttribute("aria-activedescendant", opciones[indice].id);
            opciones[indice].scrollIntoView({block: "nearest"});
        }
    }

    function teclaBuscador(li, evento) {
        const estado = lineas.get(li);
        const lista = li.querySelector(".compra-buscador-lista");
        const total = estado.opciones.length;
        if (evento.key === "ArrowDown" || evento.key === "ArrowUp") {
            evento.preventDefault();
            if (lista.hidden) {
                mostrarOpciones(li);
            }
            if (!total) {
                return;
            }
            const paso = evento.key === "ArrowDown" ? 1 : -1;
            marcarActiva(li, (estado.activo + paso + total) % total);
        } else if (evento.key === "Enter") {
            evento.preventDefault();
            const indice = estado.activo >= 0
                ? estado.activo
                : estado.opciones.findIndex(opcion => !opcion.usado);
            if (indice >= 0 && !estado.opciones[indice].usado) {
                elegirOpcion(li, indice);
            }
        } else if (evento.key === "Escape" && !lista.hidden) {
            evento.preventDefault();
            evento.stopPropagation();
            cerrarOpciones(li);
        }
    }

    function elegirOpcion(li, indice) {
        const estado = lineas.get(li);
        const opcion = estado.opciones[indice];
        if (!opcion || opcion.usado) {
            return;
        }
        estado.producto = {...opcion.producto};
        cerrarOpciones(li);
        li.querySelector(".compra-buscador").hidden = true;
        const elegido = li.querySelector(".compra-producto-elegido");
        elegido.hidden = false;
        elegido.querySelector(".compra-producto-nombre").textContent = estado.producto.nombre;
        elegido.querySelector(".compra-producto-unidad").textContent =
            estado.producto.nuevo ? "Nuevo" : estado.producto.unidad;
        li.querySelector(".compra-producto-nuevo").hidden = !estado.producto.nuevo;
        actualizar();
        (estado.producto.nuevo
            ? li.querySelector(".compra-nuevo-unidad")
            : li.querySelector(".compra-cantidad")).focus();
    }


    // ---------- Comprobantes ----------

    function cargarImagen(archivo) {
        return new Promise((resolver, rechazar) => {
            const url = URL.createObjectURL(archivo);
            const imagen = new Image();
            imagen.onload = () => {
                URL.revokeObjectURL(url);
                resolver(imagen);
            };
            imagen.onerror = () => {
                URL.revokeObjectURL(url);
                rechazar(new Error("imagen ilegible"));
            };
            imagen.src = url;
        });
    }

    // JPEG con fondo blanco, lado mayor 2000 px. Quita también los datos
    // EXIF (ubicación del móvil).
    async function comprimirFoto(archivo) {
        let fuente;
        try {
            fuente = await createImageBitmap(archivo, {imageOrientation: "from-image"});
        } catch (error) {
            fuente = await cargarImagen(archivo);
        }
        const ancho = fuente.width || fuente.naturalWidth;
        const alto = fuente.height || fuente.naturalHeight;
        if (!ancho || !alto) {
            throw new Error("imagen vacía");
        }
        const escala = Math.min(1, LADO_MAXIMO_FOTO / Math.max(ancho, alto));
        const lienzo = document.createElement("canvas");
        lienzo.width = Math.round(ancho * escala);
        lienzo.height = Math.round(alto * escala);
        const contexto = lienzo.getContext("2d");
        contexto.fillStyle = "#fff";
        contexto.fillRect(0, 0, lienzo.width, lienzo.height);
        contexto.drawImage(fuente, 0, 0, lienzo.width, lienzo.height);
        fuente.close?.();
        const blob = await new Promise(resolver =>
            lienzo.toBlob(resolver, "image/jpeg", CALIDAD_FOTO)
        );
        if (!blob) {
            throw new Error("no se pudo comprimir");
        }
        return blob;
    }

    function esPdf(archivo) {
        return archivo.type === "application/pdf" || /\.pdf$/i.test(archivo.name);
    }

    function anadirArchivos(lista) {
        mostrarError("");
        const libres = CONFIG.maximo_comprobantes - archivos.length;
        const nuevos = [...lista].slice(0, Math.max(0, libres));
        if (lista.length > nuevos.length) {
            mostrarError(
                `Puedes adjuntar como máximo ${CONFIG.maximo_comprobantes} comprobantes.`
            );
        }
        nuevos.forEach(archivo => {
            const entrada = {
                id: ++contadorArchivo,
                nombre: archivo.name || "comprobante",
                pdf: esPdf(archivo),
                estado: "listo",
                blob: archivo,
                vista: "",
                error: ""
            };
            archivos.push(entrada);
            if (entrada.pdf) {
                if (archivo.size > CONFIG.maximo_pdf) {
                    entrada.estado = "error";
                    entrada.error = `El PDF pesa ${megas(archivo.size)}; el máximo es ${megas(CONFIG.maximo_pdf)}.`;
                }
            } else if (!archivo.type.startsWith("image/") && archivo.type) {
                entrada.estado = "error";
                entrada.error = "Solo se admiten fotos o PDF.";
            } else {
                entrada.estado = "comprimiendo";
                comprimirFoto(archivo).then(blob => {
                    entrada.blob = blob;
                    entrada.nombre = entrada.nombre.replace(/\.[^.]*$/, "") + ".jpg";
                    entrada.vista = URL.createObjectURL(blob);
                    entrada.estado = "listo";
                }).catch(() => {
                    entrada.estado = "error";
                    entrada.error = "No se pudo leer la foto. Si es HEIC, guárdala como JPG e inténtalo de nuevo.";
                }).finally(() => {
                    pintarArchivos();
                    actualizar();
                });
            }
        });
        pintarArchivos();
        actualizar();
    }

    function quitarArchivo(id) {
        const indice = archivos.findIndex(archivo => archivo.id === id);
        if (indice < 0) {
            return;
        }
        if (archivos[indice].vista) {
            URL.revokeObjectURL(archivos[indice].vista);
        }
        archivos.splice(indice, 1);
        pintarArchivos();
        actualizar();
        entradaArchivo.focus();
    }

    function pintarArchivos() {
        listaArchivos.replaceChildren(...archivos.map(archivo => {
            const li = document.createElement("li");
            li.className = `compra-archivo compra-archivo-${archivo.estado}`;

            const vista = document.createElement("div");
            vista.className = "compra-archivo-vista";
            if (archivo.vista) {
                const imagen = document.createElement("img");
                imagen.src = archivo.vista;
                imagen.alt = "";
                vista.appendChild(imagen);
            } else {
                vista.textContent = archivo.pdf ? "📄" : archivo.estado === "error" ? "⚠️" : "⏳";
            }

            const datos = document.createElement("div");
            datos.className = "compra-archivo-datos";
            const nombre = document.createElement("span");
            nombre.className = "compra-archivo-nombre";
            nombre.textContent = archivo.nombre;
            const estado = document.createElement("span");
            estado.className = "compra-archivo-estado";
            estado.textContent =
                archivo.estado === "comprimiendo" ? "Comprimiendo…"
                    : archivo.estado === "error" ? archivo.error
                        : `${archivo.pdf ? "PDF" : "Foto"} · ${megas(archivo.blob.size)}`;
            datos.append(nombre, estado);

            const quitar = document.createElement("button");
            quitar.type = "button";
            quitar.className = "btn btn-sm btn-outline-danger compra-archivo-quitar";
            quitar.textContent = "✕";
            quitar.setAttribute("aria-label", `Quitar ${archivo.nombre}`);
            quitar.addEventListener("click", () => quitarArchivo(archivo.id));

            li.append(vista, datos, quitar);
            return li;
        }));
        const lleno = archivos.length >= CONFIG.maximo_comprobantes;
        $("compraArchivoBoton").classList.toggle("disabled", lleno);
        $("compraArchivoBoton").setAttribute("aria-disabled", String(lleno));
        entradaArchivo.disabled = lleno;
    }


    // ---------- Estado general ----------

    function metodoPago() {
        return formulario.querySelector("input[name='compraMetodo']:checked")?.value || "";
    }

    function calcular() {
        let total = 0;
        let incompleta = 0;
        let numeroLinea = 0;
        lineas.forEach((estado, li) => {
            numeroLinea += 1;
            const cantidad = numero(li.querySelector(".compra-cantidad"));
            const precio = numero(li.querySelector(".compra-precio"));
            const unidad = unidadLinea(estado, li);
            total += precio > 0 ? precio : 0;

            li.querySelector(".compra-cantidad-unidad").textContent = unidad || "—";
            li.querySelector(".compra-precio-unitario-etiqueta").textContent =
                `Precio por ${unidad || "unidad"}`;
            const variacion = variacionPrecio(estado, cantidad, precio, unidad);
            const nota = li.querySelector(".compra-unitario");
            nota.textContent = variacion.texto;
            nota.classList.toggle("compra-aviso-precio", variacion.aviso);
            // Conteo en borrador: este artículo ya se contó.
            li.querySelector(".compra-aviso-conteo").hidden = !(
                estado.producto && !estado.producto.nuevo &&
                contadosEnConteo.has(Number(estado.producto.id))
            );

            const completa = estado.producto && cantidad > 0 && precio > 0 &&
                (!estado.producto.nuevo || (
                    unidad &&
                    li.querySelector(".compra-nuevo-categoria").value.trim()
                ));
            if (!completa && !incompleta) {
                incompleta = numeroLinea;
            }
        });
        return {total, incompleta};
    }

    function actualizar() {
        const {total, incompleta} = calcular();
        const metodo = metodoPago();
        const obligatorio = total >= CONFIG.obligatorio_desde;
        const listos = archivos.filter(archivo => archivo.estado === "listo");
        const peso = listos.reduce((suma, archivo) => suma + archivo.blob.size, 0);

        $("compraTotal").textContent = dinero(total);

        const estadoComprobante = $("compraComprobanteEstado");
        estadoComprobante.textContent = obligatorio ? "Obligatorio" : "Opcional";
        estadoComprobante.classList.toggle("es-obligatorio", obligatorio);
        $("compraComprobanteAyuda").textContent =
            `${obligatorio ? "Obligatorio" : "Opcional"} en compras ${obligatorio ? "desde" : "de menos de"} ${dinero(CONFIG.obligatorio_desde)}. ` +
            `Hasta ${CONFIG.maximo_comprobantes} archivos; las fotos se comprimen antes de enviarlas y cada PDF puede pesar hasta ${megas(CONFIG.maximo_pdf)}.`;

        const saldo = saldos ? saldos[metodo] : null;
        const sinSaldo = saldo !== null && saldo !== undefined && total > saldo;
        const cajaSaldo = $("compraSaldo");
        cajaSaldo.textContent = saldo === null || saldo === undefined
            ? ""
            : `Saldo disponible en ${metodo}: ${dinero(saldo)}`;
        cajaSaldo.classList.toggle("sin-saldo", sinSaldo);

        let falta = "";
        const fecha = $("compraFecha").value;
        if (!fecha) {
            falta = "Indica la fecha de la compra.";
        } else if (fecha > CONFIG.hoy) {
            falta = "La fecha de la compra no puede ser futura.";
        } else if (CONFIG.fecha_minima && fecha < CONFIG.fecha_minima) {
            falta = `Ese periodo ya se contó el ${fechaCorta(CONFIG.fecha_minima)}; registra la compra con fecha posterior.`;
        } else if (!lineas.size) {
            falta = "Añade al menos un producto.";
        } else if (incompleta) {
            falta = `Completa el producto ${incompleta}: producto, cantidad y precio.`;
        } else if (archivos.some(archivo => archivo.estado === "comprimiendo")) {
            falta = "Preparando las fotos…";
        } else if (archivos.some(archivo => archivo.estado === "error")) {
            falta = "Quita los archivos con error.";
        } else if (peso > CONFIG.maximo_total) {
            falta = `Los comprobantes pesan ${megas(peso)}; el máximo es ${megas(CONFIG.maximo_total)}. Quita alguno.`;
        } else if (sinSaldo) {
            falta = `No hay suficiente saldo en ${metodo} para esta compra.`;
        } else if (obligatorio && !listos.length) {
            falta = `Adjunta la foto o el PDF de la factura (obligatorio desde ${dinero(CONFIG.obligatorio_desde)}).`;
        }
        $("compraFalta").textContent = falta;
        if (!enviando) {
            botonRegistrar.disabled = registrada || Boolean(falta) || !metodo;
        }
        return {total, falta};
    }

    async function cargarSaldos() {
        try {
            const respuesta = await fetch("/api/fondo/resumen", {cache: "no-store"});
            const datos = await respuesta.json();
            if (respuesta.ok && datos.ok !== false) {
                saldos = {
                    Efectivo: Number(datos.efectivo_actual) || 0,
                    Banco: Number(datos.banco_actual) || 0
                };
            }
        } catch (error) {
            saldos = null;  // El backend vuelve a comprobarlo al registrar.
        }
        actualizar();
    }


    // ---------- Envío ----------

    function ocultarModal() {
        if (!instanciaModal || !modal.classList.contains("show")) {
            return Promise.resolve();
        }
        return new Promise(resolver => {
            modal.addEventListener("hidden.bs.modal", resolver, {once: true});
            instanciaModal.hide();
        });
    }

    function datosLineas() {
        return [...listaLineas.children].map(li => {
            const estado = lineas.get(li);
            const base = {
                cantidad: li.querySelector(".compra-cantidad").value,
                precio: li.querySelector(".compra-precio").value
            };
            if (estado.producto.nuevo) {
                return {
                    ...base,
                    tipo: "nuevo",
                    nombre: estado.producto.nombre,
                    unidad: li.querySelector(".compra-nuevo-unidad").value.trim(),
                    categoria: li.querySelector(".compra-nuevo-categoria").value.trim()
                };
            }
            return {...base, tipo: "existente", inventario_id: estado.producto.id};
        });
    }

    function enviarConProgreso(datos) {
        return new Promise((resolver, rechazar) => {
            const peticion = new XMLHttpRequest();
            peticion.open("POST", "/api/inventario/compras");
            peticion.responseType = "json";
            peticion.upload.addEventListener("progress", evento => {
                if (evento.lengthComputable) {
                    const porcentaje = Math.round(evento.loaded / evento.total * 100);
                    botonRegistrar.textContent = porcentaje < 100
                        ? `Subiendo… ${porcentaje} %`
                        : "Guardando…";
                }
            });
            peticion.addEventListener("load", () => resolver({
                ok: peticion.status >= 200 && peticion.status < 300,
                datos: peticion.response || {}
            }));
            peticion.addEventListener("error", () => rechazar(new Error("red")));
            peticion.send(datos);
        });
    }

    async function registrar(evento) {
        evento.preventDefault();
        if (enviando || registrada) {
            return;
        }
        const {total, falta} = actualizar();
        if (falta || botonRegistrar.disabled) {
            return;
        }
        mostrarError("");
        enviando = true;
        botonRegistrar.disabled = true;
        botonRegistrar.textContent = "Preparando…";
        modal.classList.add("compra-enviando");

        const datos = new FormData();
        datos.append("fecha", $("compraFecha").value);
        datos.append("metodo_pago", metodoPago());
        datos.append("proveedor", $("compraProveedor").value.trim());
        datos.append("numero_factura", $("compraNumeroFactura").value.trim());
        datos.append("observaciones", $("compraObservaciones").value.trim());
        datos.append("lineas", JSON.stringify(datosLineas()));
        archivos.forEach(archivo => datos.append("comprobantes", archivo.blob, archivo.nombre));

        try {
            const {ok, datos: resultado} = await enviarConProgreso(datos);
            if (!ok || !resultado.ok) {
                mostrarError(resultado.mensaje || "No se pudo registrar la compra.");
                return;
            }
            // Registrada: ya se puede cerrar el modal (el botón sigue
            // desactivado hasta recargar la página).
            registrada = true;
            enviando = false;
            modal.classList.remove("compra-enviando");
            await ocultarModal();
            await window.mostrarAviso?.({
                tipo: "exito",
                titulo: "Compra registrada",
                mensaje: `Total ${dinero(total)} pagado desde ${metodoPago()}. Ya se sumó al inventario y se descontó del Fondo.`,
                textoBoton: "Entendido"
            });
            window.location.reload();
        } catch (error) {
            mostrarError("No se pudo conectar con el servidor. Revisa tu conexión e inténtalo de nuevo; la compra no se ha registrado.");
        } finally {
            enviando = false;
            modal.classList.remove("compra-enviando");
            botonRegistrar.textContent = registrada ? "Compra registrada" : "Registrar compra";
            actualizar();
        }
    }


    // ---------- Inicio ----------

    $("compraFecha").value = CONFIG.hoy;
    ["input", "change"].forEach(tipo => $("compraFecha").addEventListener(tipo, actualizar));
    $("compraFecha").max = CONFIG.hoy;
    if (CONFIG.fecha_minima) {
        $("compraFecha").min = CONFIG.fecha_minima;
    }
    $("compraProveedores").replaceChildren(...CONFIG.proveedores.map(proveedor => {
        const opcion = document.createElement("option");
        opcion.value = proveedor;
        return opcion;
    }));

    $("compraAnadirLinea").addEventListener("click", () => {
        if (lineas.size >= CONFIG.maximo_lineas) {
            mostrarError(`Una compra puede tener como máximo ${CONFIG.maximo_lineas} productos.`);
            return;
        }
        crearLinea().querySelector(".compra-buscador-campo").focus();
    });
    entradaArchivo.addEventListener("change", () => {
        anadirArchivos(entradaArchivo.files);
        entradaArchivo.value = "";
    });
    formulario.querySelectorAll("input[name='compraMetodo']").forEach(radio =>
        radio.addEventListener("change", actualizar)
    );
    formulario.addEventListener("submit", registrar);

    modal.addEventListener("show.bs.modal", () => {
        if (!lineas.size) {
            crearLinea();
        }
        cargarSaldos();
    });
    modal.addEventListener("shown.bs.modal", () => {
        const primera = listaLineas.querySelector(".compra-buscador:not([hidden]) input");
        (primera || $("compraProveedor")).focus();
    });
    modal.addEventListener("hide.bs.modal", evento => {
        if (enviando) {
            evento.preventDefault();
        }
    });

    window.abrirNuevaCompra = () => instanciaModal?.show();
    document.querySelectorAll("[data-abrir-nueva-compra]").forEach(boton =>
        boton.addEventListener("click", window.abrirNuevaCompra)
    );
    if (window.ABRIR_NUEVA_COMPRA) {
        window.abrirNuevaCompra();
    }
})();

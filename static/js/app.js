const MAXIMO_UNIDADES_LINEA = 999;
let productosDisponibles = [];
let cuentaSeleccionadaParaProductos = null;
let nombreCuentaSeleccionadaParaProductos = "";
let cuentaSeleccionadaParaCobro = null;
let totalCuentaSeleccionadaCobro = 0;
let metodosPagoSeleccionados = [];
let efectivoRecibidoCuenta = 0;
let confirmandoCobroCuenta = false;
let cajaAbierta = false;
let cuentaSeleccionadaParaTransferir = null;
let usuarioSeleccionadoParaTransferir = null;
// Última lista de /api/cuentas (se recarga tras cada cambio en una cuenta).
let cuentasAbiertasCargadas = [];

function formato(numero) {
    return "$" + numero.toLocaleString(
        "es-CO",
        { maximumFractionDigits: 0 }
    );
}

async function mostrarModalNuevaCuenta() {

    if (!cajaAbierta) {
        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Debes abrir tu caja antes de crear una cuenta",
            textoBoton: "Entendido"
        });
        return;
    }

    document.getElementById("nombreNuevaCuenta").value = "";

    const modal = bootstrap.Modal.getOrCreateInstance(
        document.getElementById("modalNuevaCuenta")
    );

    modal.show();

    document.getElementById("modalNuevaCuenta").addEventListener(
        "shown.bs.modal",
        () => document.getElementById("nombreNuevaCuenta").focus(),
        { once: true }
    );
}

async function crearCuenta() {

    if (!cajaAbierta) {
        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Debes abrir tu caja antes de crear una cuenta",
            textoBoton: "Entendido"
        });
        return;
    }

    const nombre = document.getElementById(
        "nombreNuevaCuenta"
    ).value.trim();

    if (!nombre || nombre.length > 100) {

        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Escribe un nombre de cuenta de hasta 100 caracteres",
            textoBoton: "Entendido"
        });

        return;
    }

    const response = await fetch(
        "/api/cuentas",
        {
            method: "POST",

            headers: {
                "Content-Type":
                    "application/json"
            },

            body: JSON.stringify({
                nombre
            })
        }
    );

    const resultado =
        await response.json();

    if (
        !response.ok ||
        !resultado.ok
    ) {

        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: resultado.mensaje ||
            "No se pudo crear la cuenta",
            textoBoton: "Entendido"
        });

        return;
    }

    bootstrap.Modal.getInstance(
        document.getElementById("modalNuevaCuenta")
    ).hide();

    await cargarCuentas();
}

async function cargarCuentas() {

    const response = await fetch(
        "/api/cuentas"
    );

    const resultado =
        await response.json();

    if (
        !response.ok ||
        !resultado.ok
    ) {

        return;
    }

    const contenedor = document.getElementById(
        "listaCuentas"
    );
    const mensajeSinCuenta = document.getElementById(
        "mensajeSinCuenta"
    );

    contenedor.innerHTML = "";
    cuentasAbiertasCargadas = resultado.cuentas;
    actualizarResumenCuentaSelector();

    mensajeSinCuenta.classList.toggle(
        "d-none",
        resultado.cuentas.length > 0
    );

    resultado.cuentas.forEach(cuenta => {
        contenedor.appendChild(
            renderizarCuenta(cuenta)
        );
    });
}

function renderizarCuenta(cuenta) {

    const tarjeta = document.createElement("article");
    tarjeta.className = "cuenta-btn";

    const encabezado = document.createElement("div");
    encabezado.className = "cuenta-btn-encabezado";

    const nombre = document.createElement("h5");
    nombre.className = "cuenta-btn-nombre";
    nombre.textContent = cuenta.nombre;

    const total = document.createElement("strong");
    total.className = "cuenta-btn-total";
    total.textContent = formato(cuenta.total);

    encabezado.append(nombre, total);
    tarjeta.appendChild(encabezado);

    const productos = document.createElement("ul");
    productos.className = "cuenta-productos";

    if (cuenta.items.length === 0) {
        const vacio = document.createElement("li");
        vacio.className = "cuenta-producto-vacio";
        vacio.textContent = "Sin productos todavía";
        productos.appendChild(vacio);
    }

    cuenta.items.forEach(item => {
        const fila = document.createElement("li");
        fila.className = "cuenta-producto";

        const informacion = document.createElement("div");
        informacion.className = "cuenta-producto-info";

        const nombreProducto = document.createElement("span");
        nombreProducto.className = "cuenta-producto-nombre";
        nombreProducto.textContent = item.nombre;

        const detalle = document.createElement("small");
        detalle.className = "cuenta-producto-detalle";
        detalle.textContent =
            `${item.cantidad} × ${formato(item.precio_unitario)}`;

        informacion.append(nombreProducto, detalle);

        const subtotal = document.createElement("strong");
        subtotal.className = "cuenta-producto-subtotal";
        subtotal.textContent = formato(item.subtotal);

        const cantidad = document.createElement("div");
        cantidad.className = "cuenta-producto-cantidad";

        const restar = crearBotonNota("−", "Restar una unidad");
        restar.addEventListener("click", () =>
            cambiarCantidadCuenta(
                cuenta.id,
                item.id,
                item.cantidad - 1
            )
        );

        const sumar = crearBotonNota("+", "Añadir una unidad");
        if (item.cantidad >= MAXIMO_UNIDADES_LINEA) {
            sumar.disabled = true;
            sumar.title = `Máximo ${MAXIMO_UNIDADES_LINEA} unidades por producto`;
        } else if (item.sin_unidades) {
            // El producto tiene cantidad limitada y ya no quedan unidades.
            sumar.disabled = true;
            sumar.title = `No quedan unidades de ${item.nombre}`;
            sumar.setAttribute(
                "aria-label",
                `Añadir una unidad: ${item.nombre} está agotado`
            );
        }
        sumar.addEventListener("click", () =>
            cambiarCantidadCuenta(
                cuenta.id,
                item.id,
                item.cantidad + 1
            )
        );

        cantidad.append(restar, subtotal, sumar);
        fila.append(informacion, cantidad);
        productos.appendChild(fila);
    });

    tarjeta.appendChild(productos);

    // Pie de la tarjeta: las dos acciones frecuentes a la vista y el
    // resto (transferir, cancelar) en el menú ⋮.
    const acciones = document.createElement("div");
    acciones.className = "cuenta-acciones";

    const agregar = document.createElement("button");
    agregar.type = "button";
    agregar.className = "btn btn-outline-primary cuenta-accion cuenta-accion-anadir";
    agregar.textContent = "+";
    agregar.setAttribute(
        "aria-label",
        `Añadir productos a la cuenta ${cuenta.nombre}`
    );
    agregar.title = "Añadir productos";
    agregar.addEventListener("click", () =>
        abrirSelectorProductosCuenta(cuenta.id, cuenta.nombre)
    );

    const totalCobro = formato(cuenta.total);
    const cobrar = document.createElement("button");
    cobrar.type = "button";
    cobrar.className = "btn btn-success cuenta-accion cuenta-accion-cobrar";
    // Dos piezas: si no cabe en una línea, el importe pasa debajo de
    // "Cobrar" en lugar de recortarse.
    const textoCobrar = document.createElement("span");
    textoCobrar.textContent = "Cobrar";
    const importeCobrar = document.createElement("span");
    importeCobrar.className = "importe";
    importeCobrar.textContent = totalCobro;
    cobrar.append(textoCobrar, " ", importeCobrar);
    cobrar.setAttribute(
        "aria-label",
        `Cobrar la cuenta ${cuenta.nombre} por ${totalCobro}`
    );
    cobrar.disabled = cuenta.items.length === 0;
    cobrar.addEventListener("click", () =>
        mostrarModalCobroCuenta(cuenta.id, cuenta.nombre, cuenta.total)
    );

    const masAcciones = document.createElement("div");
    masAcciones.className = "dropdown cb-actions-dropdown cuenta-mas-acciones";

    const botonAcciones = document.createElement("button");
    botonAcciones.type = "button";
    botonAcciones.className =
        "btn btn-outline-primary cb-actions-toggle";
    botonAcciones.setAttribute("data-bs-toggle", "dropdown");
    botonAcciones.setAttribute("data-bs-boundary", "viewport");
    botonAcciones.setAttribute("aria-label", "Más acciones");
    botonAcciones.setAttribute("aria-haspopup", "true");
    botonAcciones.setAttribute("aria-expanded", "false");
    botonAcciones.textContent = "⋮";

    const menuAcciones = document.createElement("div");
    menuAcciones.className =
        "dropdown-menu dropdown-menu-end cb-actions-menu";
    menuAcciones.setAttribute("role", "group");
    menuAcciones.setAttribute("aria-label", "Acciones disponibles");

    const cancelar = document.createElement("button");
    cancelar.type = "button";
    cancelar.className =
        "btn btn-sm btn-outline-danger dropdown-item cb-action-menu-item cb-action-destructive";
    cancelar.dataset.cbActionIcon = "×";
    cancelar.textContent = "Cancelar";
    cancelar.addEventListener("click", () =>
        cancelarCuenta(cuenta.id)
    );

    const transferir = document.createElement("button");
    transferir.type = "button";
    transferir.className =
        "btn btn-sm btn-outline-primary dropdown-item cb-action-menu-item";
    transferir.dataset.cbActionIcon = "↗";
    transferir.textContent = "Transferir";
    transferir.setAttribute(
        "aria-label",
        `Enviar cuenta ${cuenta.nombre}`
    );
    transferir.title = "Enviar cuenta a otro usuario";
    transferir.addEventListener("click", () =>
        mostrarModalTransferirCuenta(cuenta)
    );

    const separador = document.createElement("div");
    separador.className = "dropdown-divider";

    menuAcciones.append(transferir, separador, cancelar);
    masAcciones.append(botonAcciones, menuAcciones);
    acciones.append(agregar, cobrar, masAcciones);
    tarjeta.appendChild(acciones);

    return tarjeta;
}

async function mostrarModalTransferirCuenta(cuenta) {

    cuentaSeleccionadaParaTransferir = cuenta;
    const selector = document.getElementById("destinatarioCuenta");
    const error = document.getElementById("errorDestinatarioCuenta");
    selector.replaceChildren(
        new Option("Cargando usuarios...", "")
    );
    selector.disabled = true;
    document.getElementById(
        "continuarTransferenciaCuenta"
    ).disabled = true;
    error.classList.add("d-none");
    document.getElementById("resumenCuentaTransferir").textContent =
        `${cuenta.nombre} · ${cuenta.unidades} producto(s) · ${formato(cuenta.total)}`;

    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("modalTransferirCuenta")
    ).show();

    try {
        const response = await fetch(
            "/api/cuentas/transferencias/destinatarios"
        );
        const resultado = await response.json();

        if (!response.ok || !resultado.ok) {
            selector.replaceChildren(
                new Option("No se pudieron cargar los usuarios", "")
            );
            error.textContent =
                resultado.mensaje || "No se pudieron cargar los usuarios.";
            error.classList.remove("d-none");
            return;
        }

        selector.replaceChildren(
            new Option("Selecciona un usuario", "")
        );
        resultado.usuarios.forEach(usuario => {
            const opcion = new Option(
                `${usuario.usuario} · ${usuario.rol}`,
                usuario.id
            );
            selector.appendChild(opcion);
        });
        selector.disabled = false;
        document.getElementById(
            "continuarTransferenciaCuenta"
        ).disabled = resultado.usuarios.length === 0;
        if (resultado.usuarios.length === 0) {
            error.textContent =
                "No hay otros usuarios activos que puedan recibir cuentas.";
            error.classList.remove("d-none");
        }
    } catch (errorCarga) {
        console.error("Error al cargar usuarios para transferir:", errorCarga);
        selector.replaceChildren(
            new Option("No se pudieron cargar los usuarios", "")
        );
        error.textContent =
            "No se pudieron cargar los usuarios. Revisa tu conexión.";
        error.classList.remove("d-none");
    }
}


function prepararConfirmacionTransferenciaCuenta() {

    const selector = document.getElementById("destinatarioCuenta");
    const error = document.getElementById("errorDestinatarioCuenta");
    const destinatarioId = selector.value;

    if (!cuentaSeleccionadaParaTransferir || !destinatarioId) {
        error.textContent = "Selecciona quién recibirá la cuenta.";
        error.classList.remove("d-none");
        return;
    }

    const cuenta = cuentaSeleccionadaParaTransferir;
    document.getElementById(
        "resumenConfirmacionTransferencia"
    ).textContent =
        `Cuenta: ${cuenta.nombre} · ${cuenta.unidades} producto(s) · ` +
        `${formato(cuenta.total)}. Destinatario: ${usuarioSeleccionadoParaTransferir}.`;

    transicionarModalGasto(
        "modalTransferirCuenta",
        "modalConfirmarTransferenciaCuenta"
    );
}


async function confirmarTransferenciaCuenta() {

    if (
        !cuentaSeleccionadaParaTransferir ||
        !document.getElementById("destinatarioCuenta").value
    ) {
        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Selecciona un usuario para transferir la cuenta.",
            textoBoton: "Entendido"
        });
        return;
    }

    const boton = document.getElementById("confirmarTransferenciaCuenta");
    boton.disabled = true;
    boton.textContent = "Enviando...";

    try {
        const response = await fetch(
            `/api/cuentas/${cuentaSeleccionadaParaTransferir.id}/transferir`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    destinatario_id: Number(
                        document.getElementById("destinatarioCuenta").value
                    )
                })
            }
        );
        const resultado = await response.json();

        if (!response.ok || !resultado.ok) {
            await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: resultado.mensaje || "No se pudo enviar la cuenta.",
            textoBoton: "Entendido"
        });
            return;
        }

        bootstrap.Modal.getInstance(
            document.getElementById("modalConfirmarTransferenciaCuenta")
        ).hide();
        cuentaSeleccionadaParaTransferir = null;
        await cargarCuentas();
        await mostrarAviso({
            tipo: "exito",
            titulo: "Cuenta transferida",
            mensaje: resultado.mensaje,
            textoBoton: "Entendido"
        });
    } catch (errorEnvio) {
        console.error("Error al transferir la cuenta:", errorEnvio);
        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: "No se pudo enviar la cuenta. Revisa tu conexión e inténtalo nuevamente.",
            textoBoton: "Entendido"
        });
    } finally {
        boton.disabled = false;
        boton.textContent = "Confirmar envío";
    }
}


async function cargarTransferenciasRecibidas() {

    const lista = document.getElementById(
        "listaTransferenciasRecibidas"
    );
    if (!lista) {
        return;
    }

    try {
        const response = await fetch(
            "/api/cuentas/transferencias/recibidas"
        );
        const resultado = await response.json();

        if (!response.ok || !resultado.ok) {
            lista.replaceChildren();
            const mensaje = document.createElement("p");
            mensaje.className = "text-muted";
            mensaje.textContent =
                resultado.mensaje || "No se pudieron cargar las cuentas recibidas.";
            lista.appendChild(mensaje);
            return;
        }

        const transferencias = resultado.transferencias;
        const contador = document.getElementById("contadorTransferencias");
        contador.textContent = transferencias.length;
        contador.classList.toggle(
            "d-none",
            transferencias.length === 0
        );
        lista.replaceChildren();

        if (transferencias.length === 0) {
            const vacio = document.createElement("div");
            vacio.className = "text-center text-muted py-4";
            vacio.textContent = "No tienes cuentas pendientes de aceptar.";
            lista.appendChild(vacio);
            return;
        }

        transferencias.forEach(transferencia => {
            const tarjeta = document.createElement("article");
            tarjeta.className = "border rounded-3 p-3 mb-3";

            const titulo = document.createElement("h3");
            titulo.className = "h6 mb-1";
            titulo.textContent = transferencia.nombre;

            const remitente = document.createElement("p");
            remitente.className = "small text-muted mb-1";
            remitente.textContent =
                `Enviada por ${transferencia.remitente} · ${transferencia.fecha}`;

            const detalle = document.createElement("p");
            detalle.className = "small mb-3";
            detalle.textContent =
                `${transferencia.productos} producto(s) cargado(s)`;

            const aceptar = document.createElement("button");
            aceptar.type = "button";
            aceptar.className = "btn btn-sm btn-success w-100";
            aceptar.textContent = "Aceptar cuenta";
            aceptar.addEventListener("click", () =>
                aceptarTransferenciaCuenta(transferencia.id, aceptar)
            );

            tarjeta.append(titulo, remitente, detalle, aceptar);
            lista.appendChild(tarjeta);
        });
    } catch (errorCarga) {
        console.error("Error al consultar cuentas transferidas:", errorCarga);
        lista.replaceChildren();
        const mensaje = document.createElement("p");
        mensaje.className = "text-danger";
        mensaje.textContent =
            "No se pudieron cargar las cuentas recibidas. Revisa tu conexión.";
        lista.appendChild(mensaje);
    }
}


async function aceptarTransferenciaCuenta(transferenciaId, boton) {

    boton.disabled = true;

    try {
        const response = await fetch(
            `/api/cuentas/transferencias/${transferenciaId}/aceptar`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({})
            }
        );
        const resultado = await response.json();

        if (!response.ok || !resultado.ok) {
            await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: resultado.mensaje || "No se pudo aceptar la cuenta.",
            textoBoton: "Entendido"
        });
            return;
        }

        await Promise.all([
            cargarCuentas(),
            cargarTransferenciasRecibidas()
        ]);
        await mostrarAviso({
            tipo: "exito",
            titulo: "Cuenta aceptada",
            mensaje: resultado.mensaje,
            textoBoton: "Entendido"
        });
    } catch (errorAceptacion) {
        console.error("Error al aceptar la cuenta transferida:", errorAceptacion);
        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: "No se pudo aceptar la cuenta. Revisa tu conexión e inténtalo nuevamente.",
            textoBoton: "Entendido"
        });
    } finally {
        boton.disabled = false;
    }
}


function crearBotonNota(texto, etiqueta) {
    const boton = document.createElement("button");
    boton.type = "button";
    boton.className = "btn btn-sm btn-light cuenta-cantidad-btn";
    boton.textContent = texto;
    boton.setAttribute("aria-label", etiqueta);
    return boton;
}

// Devuelve {ok, sinUnidades, resultado}. Un 409 (no quedan unidades) no
// abre el aviso bloqueante: lo muestra el selector en su franja.
async function agregarProductoACuenta(
    cuentaId,
    productoId
) {

    const response = await fetch(

        `/api/cuentas/${cuentaId}/productos`,

        {
            method: "POST",

            headers: {
                "Content-Type":
                    "application/json"
            },

            body: JSON.stringify({
                producto_id:
                    Number(productoId)
            })
        }
    );

    const resultado =
        await response.json().catch(() => ({}));

    if (response.status === 409) {
        await cargarCuentas();
        return { ok: false, sinUnidades: true, resultado };
    }

    if (
        !response.ok ||
        !resultado.ok
    ) {

        console.error(
            "Error al añadir producto:",
            response.status,
            resultado
        );

        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: resultado.mensaje ||
            "No se pudo añadir el producto",
            textoBoton: "Entendido"
        });

        return { ok: false, sinUnidades: false, resultado };
    }

    await cargarCuentas();
    return { ok: true, sinUnidades: false, resultado };
}

// ---------- Selector de productos de la cuenta ----------

// Categoría abierta en el selector (null = vista de categorías).
let categoriaProductosCuentaActual = null;
let productosCuentaCargados = false;
let masVendidosCuenta = [];
let solicitudMasVendidosCuenta = 0;
let temporizadorBusquedaProductos = null;
const ESPERA_BUSQUEDA_PRODUCTOS_MS = 150;

// Minúsculas, sin tildes ni diéresis (ñ -> n) y sin espacios sobrantes.
function normalizarTextoBusqueda(texto) {
    return String(texto ?? "")
        .normalize("NFD")
        .replace(/[̀-ͯ]/g, "")
        .toLowerCase()
        .replace(/\s+/g, " ")
        .trim();
}

// Cada palabra buscada debe ser el comienzo de alguna palabra del nombre,
// en cualquier orden: "cafe lech" encuentra "Café con leche".
function coincideBusquedaProducto(nombre, consulta) {
    const separador = /[^a-z0-9]+/;
    const buscadas = normalizarTextoBusqueda(consulta)
        .split(separador)
        .filter(Boolean);
    if (buscadas.length === 0) {
        return false;
    }
    const palabras = normalizarTextoBusqueda(nombre)
        .split(separador)
        .filter(Boolean);
    return buscadas.every((buscada) =>
        palabras.some((palabra) => palabra.startsWith(buscada))
    );
}

async function abrirSelectorProductosCuenta(cuentaId, nombreCuenta) {

    cuentaSeleccionadaParaProductos = cuentaId;
    nombreCuentaSeleccionadaParaProductos = nombreCuenta;
    categoriaProductosCuentaActual = null;
    productosCuentaCargados = false;

    const categorias = document.getElementById(
        "categoriasProductosCuenta"
    );

    reiniciarBuscadorProductosCuenta();
    document.getElementById("listaProductosCuenta").replaceChildren();
    categorias.innerHTML = `
        <div class="text-center text-muted py-5">
            Cargando categorías...
        </div>
    `;
    actualizarVistaSelectorProductos();

    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("modalProductosCuenta")
    ).show();

    // Sin await: la fila de más vendidos no retrasa la apertura.
    cargarMasVendidosCuenta();

    try {
        const [categoriasResponse, productosResponse] = await Promise.all([
            fetch("/api/categorias-productos"),
            fetch("/api/productos")
        ]);
        const categoriasResultado = await categoriasResponse.json();
        const productosResultado = await productosResponse.json();

        if (
            !categoriasResponse.ok ||
            !Array.isArray(categoriasResultado)
        ) {
            throw new Error(
                categoriasResultado.mensaje ||
                "No se pudieron cargar las categorías"
            );
        }

        if (
            !productosResponse.ok ||
            !Array.isArray(productosResultado)
        ) {
            throw new Error(
                productosResultado.mensaje ||
                "No se pudieron cargar los productos"
            );
        }

        productosDisponibles = productosResultado;
        productosCuentaCargados = true;
        renderizarCategoriasProductosCuenta(categoriasResultado);
        // Si el cajero ya escribió mientras cargaba, muestra los resultados.
        aplicarBusquedaProductosCuenta();
    } catch (error) {
        console.error("Error al cargar productos de la cuenta:", error);
        const alerta = document.createElement("div");
        alerta.className = "alert alert-danger mb-0";
        alerta.setAttribute("role", "alert");
        alerta.textContent = error.message;
        categorias.replaceChildren(alerta);
    }
}

function renderizarCategoriasProductosCuenta(categorias) {

    const contenedor = document.getElementById(
        "categoriasProductosCuenta"
    );
    contenedor.replaceChildren();

    if (categorias.length === 0) {
        contenedor.textContent =
            "No hay categorías con productos activos.";
        return;
    }

    categorias.forEach(categoria => {
        const boton = document.createElement("button");
        boton.type = "button";
        boton.className = "cuenta-categoria-btn";
        boton.textContent = categoria;
        boton.addEventListener("click", () =>
            mostrarProductosCategoriaCuenta(categoria)
        );
        contenedor.appendChild(boton);
    });
}

const IMAGEN_PRODUCTO_POR_DEFECTO = "/static/img/productos/default.webp";
const INTERVALO_DISPONIBILIDAD_SELECTOR_MS = 25000;
const DURACION_AVISO_PRODUCTO_MS = 2000;
let temporizadorAvisoProducto = null;

function cuentaDelSelector() {

    return cuentasAbiertasCargadas.find(
        (cuenta) => cuenta.id === cuentaSeleccionadaParaProductos
    ) || null;
}

// Cabecera del modal: "Mesa 4 · $52.500" con el total recién recargado.
function actualizarResumenCuentaSelector() {

    const subtitulo = document.getElementById("subtituloProductosCuenta");
    if (!subtitulo || cuentaSeleccionadaParaProductos === null) {
        return;
    }
    const cuenta = cuentaDelSelector();
    subtitulo.textContent = cuenta
        ? `${nombreCuentaSeleccionadaParaProductos} · ${formato(cuenta.total)}`
        : nombreCuentaSeleccionadaParaProductos;
}

// Unidades de ese producto que hay ahora en la cuenta (por nombre: las
// líneas de /api/cuentas no traen el id del producto).
function cantidadProductoEnCuenta(nombreProducto) {

    const cuenta = cuentaDelSelector();
    if (!cuenta) {
        return null;
    }
    return cuenta.items
        .filter((item) => item.nombre === nombreProducto)
        .reduce((suma, item) => suma + item.cantidad, 0);
}

// Un único aviso que se reutiliza: varios toques seguidos lo actualizan
// en lugar de apilarse. Al vaciarse vuelve la indicación por defecto.
function mostrarAvisoProductoAnadido(producto) {

    const cantidad = cantidadProductoEnCuenta(producto.nombre);
    mostrarAvisoSelector(
        `✓ ${producto.nombre} añadido` +
        (cantidad ? ` · ${cantidad} en la cuenta` : "")
    );
}

// tipo "exito" (verde) o "error" ("Solo quedan 2 de...", "... está agotado").
function mostrarAvisoSelector(texto, tipo = "exito") {

    const aviso = document.getElementById("avisoProductoAnadido");
    aviso.textContent = texto;
    aviso.classList.toggle("aviso-error", tipo === "error");
    aviso.classList.remove("visible");
    // Reinicia la animación en toques seguidos.
    void aviso.offsetWidth;
    aviso.classList.add("visible");

    window.clearTimeout(temporizadorAvisoProducto);
    temporizadorAvisoProducto = window.setTimeout(
        ocultarAvisoProductoAnadido,
        DURACION_AVISO_PRODUCTO_MS
    );
}

function ocultarAvisoProductoAnadido() {

    window.clearTimeout(temporizadorAvisoProducto);
    const aviso = document.getElementById("avisoProductoAnadido");
    aviso.classList.remove("visible", "aviso-error");
    aviso.textContent = "";
}

// Añade el producto igual desde categorías, búsqueda o más vendidos.
// Solo se desactiva la tarjeta pulsada, para evitar un doble añadido.
async function anadirProductoDesdeSelector(boton, producto) {
    // Agotado: la tarjeta sigue visible pero no se puede pulsar.
    if (boton.getAttribute("aria-disabled") === "true") {
        return;
    }
    boton.disabled = true;
    try {
        const respuesta = await agregarProductoACuenta(
            cuentaSeleccionadaParaProductos,
            producto.id
        );
        if (respuesta.ok) {
            mostrarAvisoProductoAnadido(producto);
        } else if (respuesta.sinUnidades) {
            const datos = respuesta.resultado || {};
            mostrarAvisoSelector(
                datos.mensaje || `No quedan unidades de ${producto.nombre}`,
                "error"
            );
            // La etiqueta cambia ya, sin esperar a la recarga.
            actualizarDisponibilidadProductoSelector({
                ...producto,
                ilimitado: false,
                cantidad_disponible: Number(datos.cantidad_disponible) || 0,
                agotado: Boolean(datos.agotado),
                // El aviso lo decide la recarga (el servidor puede haber creado uno).
                aviso_abierto: undefined
            });
        }
    } finally {
        boton.disabled = false;
    }
    // Tras cada añadido se recargan las cantidades (otra caja pudo vender).
    await recargarDisponibilidadSelector();
}

// Etiqueta "Quedan N" / "Agotado", estado, aria-label y botón "Avisar"
// de una celda del selector. Solo toca lo que cambia (sin parpadeos).
function aplicarDisponibilidadTarjeta(celda, producto) {
    const boton = celda.querySelector(".producto-tarjeta");
    const marco = boton.querySelector(".producto-tarjeta-marco");
    const actual = marco.querySelector(".disponibilidad-etiqueta");
    const etiqueta = crearEtiquetaDisponibilidad(producto);
    if (
        !actual !== !etiqueta ||
        (actual && (actual.textContent !== etiqueta.textContent ||
            actual.className !== etiqueta.className))
    ) {
        actual?.remove();
        if (etiqueta) {
            marco.appendChild(etiqueta);
        }
    }

    const estado = estadoDisponibilidad(producto);
    aplicarBotonAvisar(celda, producto, estado);
    const agotado = estado?.tipo === "agotado";
    boton.classList.toggle("producto-tarjeta-agotada", agotado);
    if (agotado) {
        boton.setAttribute("aria-disabled", "true");
    } else {
        boton.removeAttribute("aria-disabled");
    }

    const mostrarCategoria = boton.dataset.mostrarCategoria === "true";
    const categoria = mostrarCategoria && producto.categoria
        ? ` (${producto.categoria})`
        : "";
    boton.setAttribute(
        "aria-label",
        agotado
            ? `${producto.nombre}${categoria}: agotado`
            : `Añadir ${producto.nombre}${categoria} a la cuenta por ` +
              formato(producto.precio) +
              (estado ? `. ${estado.texto}` : "")
    );
}

// "🔔 Avisar" solo con "Quedan N" en ámbar o "Agotado"; "✓ Avisado"
// (desactivado) si ya hay un aviso abierto para el producto.
function aplicarBotonAvisar(celda, producto, estado) {
    const avisar = celda.querySelector(".producto-avisar");
    const visible = estado?.tipo === "pocas" || estado?.tipo === "agotado";
    avisar.hidden = !visible;
    celda.classList.toggle("producto-celda-con-aviso", visible);
    if (!visible) {
        return;
    }
    const avisado = Boolean(producto.aviso_abierto);
    const texto = avisado ? "✓ Avisado" : "🔔 Avisar";
    if (avisar.textContent !== texto) {
        avisar.textContent = texto;
    }
    avisar.disabled = avisado;
    avisar.setAttribute(
        "aria-label",
        avisado
            ? `Ya se avisó a administración de ${producto.nombre}`
            : `Avisar a administración: ${producto.nombre} ` +
              (estado.tipo === "agotado" ? "está agotado" : estado.texto.toLowerCase())
    );
}

async function avisarProductoDesdeSelector(avisar, producto) {
    avisar.disabled = true;
    let resultado = {};
    let correcto = false;
    try {
        const response = await fetch(`/api/productos/${producto.id}/avisos`, {
            method: "POST"
        });
        resultado = await response.json().catch(() => ({}));
        correcto = response.ok && resultado.ok;
    } catch (error) {
        console.error("No se pudo enviar el aviso:", error);
        resultado = { mensaje: "No se pudo conectar con el servidor." };
    }

    if (correcto) {
        mostrarAvisoSelector(resultado.mensaje || "Aviso enviado a administración");
        actualizarDisponibilidadProductoSelector({
            ...productoActualSelector(producto.id, producto),
            aviso_abierto: true
        });
        return;
    }
    avisar.disabled = false;
    mostrarAvisoSelector(resultado.mensaje || "No se pudo enviar el aviso", "error");
    await recargarDisponibilidadSelector();
}

function productoActualSelector(productoId, respaldo) {
    return productosDisponibles.find((p) => p.id === productoId) ||
        masVendidosCuenta.find((p) => p.id === productoId) ||
        respaldo;
}

// Actualiza la disponibilidad de un producto en todas sus tarjetas del
// selector (categoría, búsqueda y más vendidos) sin volver a pintarlas.
function actualizarDisponibilidadProductoSelector(producto) {
    const campos = {
        ilimitado: producto.ilimitado,
        cantidad_disponible: producto.cantidad_disponible,
        agotado: producto.agotado
    };
    if (producto.aviso_abierto !== undefined) {
        campos.aviso_abierto = producto.aviso_abierto;
    }
    productosDisponibles = productosDisponibles.map((p) =>
        p.id === producto.id ? { ...p, ...campos } : p
    );
    masVendidosCuenta = masVendidosCuenta.map((p) =>
        p.id === producto.id ? { ...p, ...campos } : p
    );
    const actualizado = productoActualSelector(producto.id, { ...producto, ...campos });
    document.querySelectorAll(
        `#modalProductosCuenta .producto-celda[data-producto-id="${producto.id}"]`
    ).forEach((celda) => {
        aplicarDisponibilidadTarjeta(celda, { ...actualizado, ...campos });
    });
}

async function recargarDisponibilidadSelector() {
    try {
        const response = await fetch("/api/productos");
        const productos = await response.json();
        if (!response.ok || !Array.isArray(productos)) {
            return;
        }
        productosDisponibles = productos;
        productos.forEach(actualizarDisponibilidadProductoSelector);
    } catch (error) {
        console.error("No se pudo recargar la disponibilidad:", error);
    }
}

// Celda del selector: la tarjeta que añade el producto y, debajo y
// separado, el botón "🔔 Avisar" (en los agotados es lo único pulsable).
function crearBotonProductoCuenta(producto, mostrarCategoria = false) {

    const celda = document.createElement("div");
    celda.className = "producto-celda";
    celda.dataset.productoId = producto.id;

    const boton = document.createElement("button");
    boton.type = "button";
    boton.className = "producto-tarjeta";
    boton.dataset.mostrarCategoria = String(mostrarCategoria);

    const marco = document.createElement("span");
    marco.className = "producto-tarjeta-marco";

    const imagen = document.createElement("img");
    imagen.className = "producto-tarjeta-imagen";
    imagen.src = producto.imagen_url || IMAGEN_PRODUCTO_POR_DEFECTO;
    imagen.alt = "";
    imagen.loading = "lazy";
    imagen.decoding = "async";
    imagen.addEventListener("error", () => {
        if (!imagen.src.endsWith(IMAGEN_PRODUCTO_POR_DEFECTO)) {
            imagen.src = IMAGEN_PRODUCTO_POR_DEFECTO;
        }
    }, { once: true });

    const informacion = document.createElement("span");
    informacion.className = "producto-tarjeta-info";

    const nombre = document.createElement("span");
    nombre.className = "producto-tarjeta-nombre";
    nombre.textContent = producto.nombre;
    nombre.title = producto.nombre;

    const pie = document.createElement("span");
    pie.className = "producto-tarjeta-pie";

    const precio = document.createElement("span");
    precio.className = "producto-tarjeta-precio";
    precio.textContent = formato(producto.precio);
    pie.appendChild(precio);

    if (mostrarCategoria && producto.categoria) {
        const categoria = document.createElement("span");
        categoria.className = "producto-tarjeta-categoria";
        categoria.textContent = producto.categoria;
        pie.appendChild(categoria);
    }

    informacion.append(nombre, pie);

    marco.appendChild(imagen);
    boton.append(marco, informacion);
    boton.addEventListener("click", () =>
        anadirProductoDesdeSelector(boton, producto)
    );

    const avisar = document.createElement("button");
    avisar.type = "button";
    avisar.className = "producto-avisar";
    avisar.hidden = true;
    avisar.addEventListener("click", () =>
        avisarProductoDesdeSelector(
            avisar,
            productoActualSelector(producto.id, producto)
        )
    );

    celda.append(boton, avisar);
    aplicarDisponibilidadTarjeta(celda, producto);
    return celda;
}

// Único sitio que decide qué parte del selector se ve.
function actualizarVistaSelectorProductos() {

    const buscando = normalizarTextoBusqueda(
        document.getElementById("buscadorProductosCuenta").value
    ) !== "";
    const enCategoria = !buscando && categoriaProductosCuentaActual !== null;
    const enInicio = !buscando && !enCategoria;

    document.getElementById("resultadosBusquedaProductos")
        .classList.toggle("d-none", !buscando);
    document.getElementById("categoriasProductosCuenta")
        .classList.toggle("d-none", !enInicio);
    document.getElementById("masVendidosProductosCuenta")
        .classList.toggle("d-none", !enInicio || masVendidosCuenta.length === 0);
    document.getElementById("listaProductosCuenta")
        .classList.toggle("d-none", !enCategoria);
    document.getElementById("volverCategoriasProductos")
        .classList.toggle("d-none", !enCategoria);

    document.getElementById("nombreCategoriaProductosCuenta").textContent =
        enCategoria ? categoriaProductosCuentaActual : "";
    actualizarResumenCuentaSelector();
}

function mostrarProductosCategoriaCuenta(categoria) {

    const contenedor = document.getElementById(
        "listaProductosCuenta"
    );
    const productosCategoria = productosDisponibles.filter(
        producto => producto.categoria === categoria
    );

    categoriaProductosCuentaActual = categoria;
    contenedor.replaceChildren();
    actualizarVistaSelectorProductos();

    if (productosCategoria.length === 0) {
        contenedor.textContent =
            "No hay productos activos en esta categoría.";
        return;
    }

    productosCategoria.forEach(producto => {
        contenedor.appendChild(crearBotonProductoCuenta(producto));
    });
}

function mostrarCategoriasProductosCuenta() {

    categoriaProductosCuentaActual = null;
    actualizarVistaSelectorProductos();
}

function mensajeSelectorProductos(texto) {

    const mensaje = document.createElement("div");
    mensaje.className = "selector-productos-mensaje text-muted";
    mensaje.textContent = texto;
    return mensaje;
}

function aplicarBusquedaProductosCuenta() {

    window.clearTimeout(temporizadorBusquedaProductos);

    const consulta = document.getElementById("buscadorProductosCuenta").value;
    const resultados = document.getElementById("resultadosBusquedaProductos");

    if (normalizarTextoBusqueda(consulta) !== "") {
        const encontrados = productosDisponibles
            .filter((producto) =>
                coincideBusquedaProducto(producto.nombre, consulta)
            )
            .sort((a, b) =>
                Number(Boolean(a.agotado)) - Number(Boolean(b.agotado)) ||
                a.nombre.localeCompare(b.nombre, "es")
            );

        if (!productosCuentaCargados) {
            resultados.replaceChildren(
                mensajeSelectorProductos("Cargando productos...")
            );
        } else if (encontrados.length === 0) {
            resultados.replaceChildren(
                mensajeSelectorProductos("No hay productos que coincidan")
            );
        } else {
            resultados.replaceChildren(
                ...encontrados.map((producto) =>
                    crearBotonProductoCuenta(producto, true)
                )
            );
        }
        // Los primeros resultados quedan justo debajo del buscador.
        document.getElementById("cuerpoProductosCuenta").scrollTop = 0;
    } else {
        resultados.replaceChildren();
    }

    actualizarVistaSelectorProductos();
}

function programarBusquedaProductosCuenta() {

    const buscador = document.getElementById("buscadorProductosCuenta");
    document.getElementById("limpiarBuscadorProductos")
        .classList.toggle("d-none", buscador.value === "");

    window.clearTimeout(temporizadorBusquedaProductos);
    if (buscador.value.trim() === "") {
        // Al vaciar, la vista normal vuelve sin esperar.
        aplicarBusquedaProductosCuenta();
        return;
    }
    temporizadorBusquedaProductos = window.setTimeout(
        aplicarBusquedaProductosCuenta,
        ESPERA_BUSQUEDA_PRODUCTOS_MS
    );
}

function reiniciarBuscadorProductosCuenta() {

    window.clearTimeout(temporizadorBusquedaProductos);
    document.getElementById("buscadorProductosCuenta").value = "";
    document.getElementById("limpiarBuscadorProductos")
        .classList.add("d-none");
    document.getElementById("resultadosBusquedaProductos").replaceChildren();
}

function limpiarBuscadorProductosCuenta() {

    reiniciarBuscadorProductosCuenta();
    actualizarVistaSelectorProductos();
    document.getElementById("buscadorProductosCuenta").focus();
}

async function cargarMasVendidosCuenta() {

    const solicitud = ++solicitudMasVendidosCuenta;
    masVendidosCuenta = [];
    renderizarMasVendidosCuenta();

    let productos = [];
    try {
        const response = await fetch("/api/productos/mas-vendidos");
        const resultado = await response.json();
        if (response.ok && Array.isArray(resultado)) {
            productos = resultado;
        }
    } catch (error) {
        console.error("Error al cargar los más vendidos:", error);
    }

    // Otra apertura del selector empezó mientras cargaba.
    if (solicitud !== solicitudMasVendidosCuenta) {
        return;
    }
    masVendidosCuenta = productos;
    renderizarMasVendidosCuenta();
    actualizarVistaSelectorProductos();
}

function renderizarMasVendidosCuenta() {

    // Misma tarjeta que la rejilla; la fila hace scroll horizontal.
    document.getElementById("listaMasVendidosCuenta").replaceChildren(
        ...masVendidosCuenta.map((producto) =>
            crearBotonProductoCuenta(producto)
        )
    );
}

// En móvil el modal ocupa la pantalla; con el teclado abierto se ajusta
// a la parte visible para que el teclado no tape los resultados.
function ajustarSelectorProductosAlTeclado() {

    const dialogo = document.querySelector(
        "#modalProductosCuenta .modal-dialog"
    );
    const visible = window.visualViewport;
    if (
        !visible ||
        !window.matchMedia("(max-width: 575.98px)").matches
    ) {
        dialogo.style.removeProperty("height");
        dialogo.style.removeProperty("margin-top");
        return;
    }
    dialogo.style.height = `${visible.height}px`;
    dialogo.style.marginTop = `${visible.offsetTop}px`;
}

function configurarSelectorProductosCuenta() {

    const modal = document.getElementById("modalProductosCuenta");
    const buscador = document.getElementById("buscadorProductosCuenta");

    ocultarAvisoProductoAnadido();

    buscador.addEventListener("input", programarBusquedaProductosCuenta);
    buscador.addEventListener("keydown", (evento) => {
        if (evento.key === "Enter") {
            evento.preventDefault();
            aplicarBusquedaProductosCuenta();
        }
    });
    document.getElementById("limpiarBuscadorProductos").addEventListener(
        "click",
        limpiarBuscadorProductosCuenta
    );

    // Mientras está abierto, la disponibilidad se refresca sola (si un admin
    // repone, el producto deja de salir agotado sin cerrar el modal).
    let temporizadorDisponibilidad = null;
    modal.addEventListener("shown.bs.modal", () => {
        window.clearInterval(temporizadorDisponibilidad);
        temporizadorDisponibilidad = window.setInterval(() => {
            if (document.visibilityState === "visible") {
                recargarDisponibilidadSelector();
            }
        }, INTERVALO_DISPONIBILIDAD_SELECTOR_MS);
    });
    modal.addEventListener("hidden.bs.modal", () => {
        window.clearInterval(temporizadorDisponibilidad);
        temporizadorDisponibilidad = null;
    });
    document.addEventListener("visibilitychange", () => {
        if (
            document.visibilityState === "visible" &&
            modal.classList.contains("show")
        ) {
            recargarDisponibilidadSelector();
        }
    });

    modal.addEventListener("shown.bs.modal", () => {
        if (window.visualViewport) {
            window.visualViewport.addEventListener(
                "resize",
                ajustarSelectorProductosAlTeclado
            );
            window.visualViewport.addEventListener(
                "scroll",
                ajustarSelectorProductosAlTeclado
            );
        }
        ajustarSelectorProductosAlTeclado();
    });

    modal.addEventListener("hidden.bs.modal", () => {
        if (window.visualViewport) {
            window.visualViewport.removeEventListener(
                "resize",
                ajustarSelectorProductosAlTeclado
            );
            window.visualViewport.removeEventListener(
                "scroll",
                ajustarSelectorProductosAlTeclado
            );
        }
        const dialogo = modal.querySelector(".modal-dialog");
        dialogo.style.removeProperty("height");
        dialogo.style.removeProperty("margin-top");

        // Al cerrar se vacía el buscador y vuelve la vista normal.
        reiniciarBuscadorProductosCuenta();
        ocultarAvisoProductoAnadido();
        categoriaProductosCuentaActual = null;
        actualizarVistaSelectorProductos();
    });
}

async function cambiarCantidadCuenta(
    cuentaId,
    detalleId,
    cantidad
) {

    const response = await fetch(

        `/api/cuentas/${cuentaId}` +
        `/productos/${detalleId}`,

        {
            method:"PATCH",

            headers:{
                "Content-Type":
                    "application/json"
            },

            body:JSON.stringify({
                cantidad
            })
        }
    );

    const resultado =
        await response.json();

    if (
        !response.ok ||
        !resultado.ok
    ) {

        await mostrarAviso({
            tipo: response.status === 409 ? "advertencia" : "error",
            titulo: response.status === 409
                ? "No quedan unidades"
                : "Se produjo un error",
            mensaje: resultado.mensaje ||
            "No se pudo cambiar la cantidad",
            textoBoton: "Entendido"
        });

        // Sin unidades: la tarjeta se refresca y su + queda desactivado.
        if (response.status === 409) {
            await cargarCuentas();
        }
        return;
    }

    await cargarCuentas();
}

async function cancelarCuenta(cuentaId) {
    const confirmado = await confirmarAccion(
        "¿Quieres cancelar esta cuenta? " +
        "Los productos pendientes se perderán.",
        {destructiva: true}
    );

    if (!confirmado) {

        return;
    }

    const response = await fetch(
        `/api/cuentas/${cuentaId}/cancelar`,
        {
            method:"POST"
        }
    );

    const resultado =
        await response.json();

    if (
        !response.ok ||
        !resultado.ok
    ) {

        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: resultado.mensaje ||
            "No se pudo cancelar la cuenta",
            textoBoton: "Entendido"
        });

        return;
    }

    await cargarCuentas();
}

function mostrarModalCobroCuenta(cuentaId, nombreCuenta, total) {

    cuentaSeleccionadaParaCobro = cuentaId;
    totalCuentaSeleccionadaCobro = Math.round(total * 100) / 100;
    document.getElementById(
        "nombreCuentaMetodoPago"
    ).textContent = nombreCuenta;
    document.getElementById(
        "totalCuentaMetodoPago"
    ).textContent = formato(totalCuentaSeleccionadaCobro);
    document.getElementById(
        "metodoEfectivo"
    ).checked = false;
    document.getElementById(
        "metodoTransferencia"
    ).checked = false;
    document.getElementById(
        "metodoTarjeta"
    ).checked = false;
    metodosPagoSeleccionados = [];
    efectivoRecibidoCuenta = 0;
    confirmandoCobroCuenta = false;
    habilitarControlesResumenCobro(true);

    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("modalSeleccionMetodosPago")
    ).show();
}

function habilitarControlesResumenCobro(habilitados) {

    [
        "confirmarCobroFinal",
        "cerrarResumenCobro",
        "cancelarResumenCobro",
        "modificarResumenCobro"
    ].forEach(id => {
        document.getElementById(id).disabled = !habilitados;
    });
}

function transicionarModalCobro(modalActualId, modalSiguienteId) {

    const modalActual = document.getElementById(modalActualId);
    const modalSiguiente = document.getElementById(modalSiguienteId);

    modalActual.addEventListener(
        "hidden.bs.modal",
        () => bootstrap.Modal.getOrCreateInstance(modalSiguiente).show(),
        { once: true }
    );

    bootstrap.Modal.getInstance(modalActual).hide();
}

async function continuarSeleccionMetodosPago() {

    const opciones = [
        ["metodoEfectivo", "Efectivo"],
        ["metodoTransferencia", "Transferencia"],
        ["metodoTarjeta", "Tarjeta"]
    ];

    metodosPagoSeleccionados = opciones
        .filter(([id]) => document.getElementById(id).checked)
        .map(([, metodo]) => metodo);

    if (metodosPagoSeleccionados.length === 0) {
        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Selecciona al menos un método de pago",
            textoBoton: "Entendido"
        });
        return;
    }

    if (metodosPagoSeleccionados.includes("Efectivo")) {
        document.getElementById(
            "nombreCuentaEfectivoRecibido"
        ).textContent = document.getElementById(
            "nombreCuentaMetodoPago"
        ).textContent;
        document.getElementById(
            "efectivoRecibidoCuenta"
        ).value = "";
        prepararImportesRapidosEfectivo();
        transicionarModalCobro(
            "modalSeleccionMetodosPago",
            "modalEfectivoRecibido"
        );
        return;
    }

    efectivoRecibidoCuenta = 0;
    if (metodosPagoSeleccionados.length === 1) {
        prepararPagoUnicoCuenta();
        mostrarResumenCobroCuenta("modalSeleccionMetodosPago");
        return;
    }

    prepararDistribucionPagoCuenta();
    transicionarModalCobro(
        "modalSeleccionMetodosPago",
        "modalCobroCuenta"
    );
}

// Función pura: importes que probablemente entregará el cliente para pagar
// "total" en pesos colombianos (el importe exacto lo cubre el botón "Exacto").
// Une los redondeos al siguiente múltiplo de 1.000, 5.000 y 10.000 con todos
// los billetes mayores que el total; desde 100.000 añade los dos siguientes
// múltiplos de 50.000. Sin duplicados, solo valores mayores que el total y
// ordenados de menor a mayor.
// Ejemplos: 8.000 → [9.000, 10.000, 20.000, 50.000, 100.000]
//           130.000 → [131.000, 135.000, 140.000, 150.000, 200.000]
function sugerenciasEfectivo(total) {

    const importe = Number(total);
    if (!Number.isFinite(importe) || importe <= 0) {
        return [];
    }

    // Menor múltiplo de "paso" estrictamente mayor que "valor".
    const siguienteMultiplo = (valor, paso) =>
        (Math.floor(valor / paso) + 1) * paso;

    const candidatos = [
        siguienteMultiplo(importe, 1000),
        siguienteMultiplo(importe, 5000),
        siguienteMultiplo(importe, 10000),
        2000, 5000, 10000, 20000, 50000, 100000
    ];

    if (importe >= 100000) {
        const primero = siguienteMultiplo(importe, 50000);
        candidatos.push(primero, primero + 50000);
    }

    return [...new Set(candidatos)]
        .filter((valor) => valor > importe)
        .sort((a, b) => a - b);
}

function prepararImportesRapidosEfectivo() {

    const bloque = document.getElementById("importesRapidosEfectivo");
    const contenedor = document.getElementById("botonesImporteRapido");
    const soloEfectivo =
        metodosPagoSeleccionados.length === 1 &&
        metodosPagoSeleccionados[0] === "Efectivo";

    contenedor.replaceChildren();
    bloque.classList.toggle("d-none", !soloEfectivo);
    document.getElementById(
        "totalCuentaEfectivoRecibido"
    ).classList.toggle("d-none", !soloEfectivo);

    if (soloEfectivo) {
        document.getElementById(
            "importeCobrarEfectivo"
        ).textContent = formato(totalCuentaSeleccionadaCobro);

        const sugerencias = sugerenciasEfectivo(totalCuentaSeleccionadaCobro);
        const importes = [
            { valor: totalCuentaSeleccionadaCobro, texto: "Exacto" },
            ...sugerencias.map(
                (valor) => ({ valor, texto: formato(valor) })
            )
        ];

        importes.forEach(({ valor, texto }) => {
            const boton = document.createElement("button");
            boton.type = "button";
            boton.className = "btn btn-outline-success importe-rapido-btn";
            boton.dataset.importe = String(Math.round(valor * 100));
            boton.setAttribute("aria-pressed", "false");
            boton.textContent = texto;
            if (texto === "Exacto") {
                boton.classList.add("importe-rapido-exacto");
                boton.textContent = `Exacto · ${formato(valor)}`;
            }
            boton.addEventListener("click", () => {
                const input = document.getElementById("efectivoRecibidoCuenta");
                // Sustituye el valor (no suma) y recalcula como si se tecleara.
                input.value = Number.isInteger(valor)
                    ? String(valor)
                    : valor.toFixed(2);
                input.dispatchEvent(new Event("input", { bubbles: true }));
            });
            contenedor.appendChild(boton);
        });
    }

    actualizarImporteRapidoSeleccionado();
}

// Marca el botón que coincide con lo escrito y muestra el cambio en vivo
// cuando se cobra todo en efectivo.
function actualizarImporteRapidoSeleccionado() {

    const valor = document.getElementById(
        "efectivoRecibidoCuenta"
    ).value.trim();
    const recibido = valor === "" ? NaN : Number(valor);
    const recibidoCentavos = Number.isFinite(recibido)
        ? Math.round(recibido * 100)
        : null;

    document.querySelectorAll(
        "#botonesImporteRapido .importe-rapido-btn"
    ).forEach((boton) => {
        const seleccionado =
            recibidoCentavos !== null &&
            Number(boton.dataset.importe) === recibidoCentavos;
        boton.classList.toggle("btn-success", seleccionado);
        boton.classList.toggle("btn-outline-success", !seleccionado);
        boton.setAttribute("aria-pressed", String(seleccionado));
    });

    const cambio = document.getElementById("cambioEfectivoRecibido");
    const soloEfectivo =
        metodosPagoSeleccionados.length === 1 &&
        metodosPagoSeleccionados[0] === "Efectivo";

    if (!soloEfectivo || recibidoCentavos === null || recibidoCentavos <= 0) {
        cambio.classList.add("d-none");
        return;
    }

    const diferencia =
        recibidoCentavos - Math.round(totalCuentaSeleccionadaCobro * 100);
    const texto = document.getElementById("textoCambioEfectivoRecibido");
    const importe = document.getElementById("valorCambioEfectivoRecibido");

    cambio.classList.remove("d-none");
    texto.textContent = diferencia >= 0 ? "Cambio a devolver" : "Falta";
    importe.textContent = formato(Math.abs(diferencia) / 100);
    cambio.classList.toggle("text-danger", diferencia < 0);
    cambio.classList.toggle("text-success", diferencia >= 0);
}

function volverASeleccionMetodosPago() {

    transicionarModalCobro(
        "modalEfectivoRecibido",
        "modalSeleccionMetodosPago"
    );
}

async function continuarEfectivoRecibido() {

    const input = document.getElementById("efectivoRecibidoCuenta");
    const valor = input.value.trim();
    const recibido = valor ? Number(valor) : NaN;

    if (!Number.isFinite(recibido) || recibido <= 0) {
        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Ingresa cuánto efectivo te entregó el cliente",
            textoBoton: "Entendido"
        });
        input.focus();
        return;
    }

    efectivoRecibidoCuenta = Math.round(recibido * 100) / 100;
    if (metodosPagoSeleccionados.length === 1) {
        if (
            Math.round(efectivoRecibidoCuenta * 100) <
            Math.round(totalCuentaSeleccionadaCobro * 100)
        ) {
            await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "El efectivo recibido no alcanza para pagar la cuenta. Vuelve atrás y selecciona otro medio de pago.",
            textoBoton: "Entendido"
        });
            input.focus();
            return;
        }

        prepararPagoUnicoCuenta();
        mostrarResumenCobroCuenta("modalEfectivoRecibido");
        return;
    }

    prepararDistribucionPagoCuenta();
    transicionarModalCobro(
        "modalEfectivoRecibido",
        "modalCobroCuenta"
    );
}

function prepararDistribucionPagoCuenta() {

    const titulos = {
        Efectivo: "pagoEfectivoCuenta",
        Transferencia: "pagoTransferenciaCuenta",
        Tarjeta: "pagoTarjetaCuenta"
    };
    const filas = {
        Efectivo: "filaPagoEfectivo",
        Transferencia: "filaPagoTransferencia",
        Tarjeta: "filaPagoTarjeta"
    };
    document.getElementById(
        "nombreCuentaCobro"
    ).textContent = document.getElementById(
        "nombreCuentaMetodoPago"
    ).textContent;
    document.getElementById(
        "totalCuentaCobro"
    ).textContent = formato(totalCuentaSeleccionadaCobro);

    Object.entries(titulos).forEach(([metodo, inputId]) => {
        const habilitado = metodosPagoSeleccionados.includes(metodo);
        const input = document.getElementById(inputId);
        document.getElementById(filas[metodo]).classList.toggle(
            "d-none",
            !habilitado
        );
        input.disabled = !habilitado;
        input.value = "";
        input.oninput = actualizarResumenPagoCuenta;
    });

    actualizarResumenPagoCuenta();
}

function prepararPagoUnicoCuenta() {

    prepararDistribucionPagoCuenta();
    const inputPorMetodo = {
        Efectivo: "pagoEfectivoCuenta",
        Transferencia: "pagoTransferenciaCuenta",
        Tarjeta: "pagoTarjetaCuenta"
    };
    const input = document.getElementById(
        inputPorMetodo[metodosPagoSeleccionados[0]]
    );
    input.value = totalCuentaSeleccionadaCobro.toFixed(2);
    actualizarResumenPagoCuenta();
}

function actualizarResumenPagoCuenta() {

    const pagos = {
        Efectivo: "pagoEfectivoCuenta",
        Transferencia: "pagoTransferenciaCuenta",
        Tarjeta: "pagoTarjetaCuenta"
    };
    const importes = Object.entries(pagos)
        .filter(([metodo]) => metodosPagoSeleccionados.includes(metodo))
        .map(([, id]) => {
            const valor = document.getElementById(id).value.trim();
            return valor === "" ? 0 : Number(valor);
        });
    const valido = importes.every(
        importe => Number.isFinite(importe) && importe > 0
    );
    const sumaCentavos = valido
        ? importes.reduce(
            (suma, importe) => suma + Math.round(importe * 100),
            0
        )
        : 0;
    const restanteCentavos =
        Math.round(totalCuentaSeleccionadaCobro * 100) - sumaCentavos;
    const estado = document.getElementById("estadoPagoCuenta");
    const restante = document.getElementById("restanteCuentaCobro");

    restante.textContent = formato(restanteCentavos / 100);
    estado.className = "text-muted";

    if (!valido) {
        estado.textContent = "Revisa los importes ingresados";
        estado.className = "text-danger";
    } else if (metodosPagoSeleccionados.includes("Efectivo") &&
        Number(document.getElementById("pagoEfectivoCuenta").value || 0) >
            efectivoRecibidoCuenta) {
        estado.textContent = "El efectivo aplicado supera el dinero recibido";
        estado.className = "text-danger";
    } else if (restanteCentavos === 0 && sumaCentavos > 0) {
        estado.textContent = "El pago coincide con el total";
        estado.className = "text-success";
    } else if (restanteCentavos < 0) {
        estado.textContent = "El pago supera el total";
        estado.className = "text-danger";
    } else {
        estado.textContent = "Falta por pagar";
    }

    const efectivoAplicado = Number(
        document.getElementById("pagoEfectivoCuenta").value || 0
    );
    const efectivoSuficiente = !metodosPagoSeleccionados.includes("Efectivo") ||
        Math.round(efectivoAplicado * 100) <=
            Math.round(efectivoRecibidoCuenta * 100);

    document.getElementById(
        "confirmarPagoCuenta"
    ).disabled = !(
        valido &&
        sumaCentavos > 0 &&
        restanteCentavos === 0 &&
        efectivoSuficiente
    );
}

function leerDistribucionPagoCuenta() {

    return {
        Efectivo: Number(
            document.getElementById("pagoEfectivoCuenta").value || 0
        ),
        Transferencia: Number(
            document.getElementById("pagoTransferenciaCuenta").value || 0
        ),
        Tarjeta: Number(
            document.getElementById("pagoTarjetaCuenta").value || 0
        )
    };
}

function mostrarResumenCobroCuenta(modalActualId = "modalCobroCuenta") {

    actualizarResumenPagoCuenta();

    if (document.getElementById("confirmarPagoCuenta").disabled) {
        return;
    }

    const pagos = leerDistribucionPagoCuenta();
    const lista = document.getElementById("metodosResumenCobro");
    lista.replaceChildren();

    const nombresMetodo = {
        Efectivo: "💵 Efectivo",
        Transferencia: "🏦 Transferencia bancaria",
        Tarjeta: "💳 Tarjeta"
    };

    metodosPagoSeleccionados.forEach(metodo => {
        const item = document.createElement("li");
        item.className =
            "list-group-item d-flex justify-content-between align-items-center";
        const nombre = document.createElement("span");
        nombre.textContent = nombresMetodo[metodo];
        const valor = document.createElement("strong");
        valor.textContent = formato(pagos[metodo]);
        item.append(nombre, valor);
        lista.appendChild(item);
    });

    document.getElementById(
        "totalMediosPagoResumen"
    ).textContent = formato(
        Object.values(pagos).reduce((total, importe) => total + importe, 0)
    );

    document.getElementById(
        "nombreCuentaResumenCobro"
    ).textContent = document.getElementById(
        "nombreCuentaMetodoPago"
    ).textContent;
    document.getElementById(
        "totalResumenCobro"
    ).textContent = formato(totalCuentaSeleccionadaCobro);

    const detalleEfectivo = document.getElementById(
        "detalleEfectivoResumen"
    );
    const efectivoAplicado = pagos.Efectivo;

    if (metodosPagoSeleccionados.includes("Efectivo")) {
        detalleEfectivo.classList.remove("d-none");
        document.getElementById(
            "efectivoRecibidoResumen"
        ).textContent = formato(efectivoRecibidoCuenta);
        document.getElementById(
            "efectivoAplicadoResumen"
        ).textContent = formato(efectivoAplicado);
        document.getElementById(
            "cambioResumen"
        ).textContent = formato(efectivoRecibidoCuenta - efectivoAplicado);
    } else {
        detalleEfectivo.classList.add("d-none");
    }

    transicionarModalCobro(
        modalActualId,
        "modalResumenCobroCuenta"
    );
}

function volverDesdeDistribucionPago() {

    if (metodosPagoSeleccionados.includes("Efectivo")) {
        transicionarModalCobro(
            "modalCobroCuenta",
            "modalEfectivoRecibido"
        );
        return;
    }

    transicionarModalCobro(
        "modalCobroCuenta",
        "modalSeleccionMetodosPago"
    );
}

function volverADistribucionPago() {

    if (metodosPagoSeleccionados.length === 1) {
        const modalSiguiente = metodosPagoSeleccionados.includes("Efectivo")
            ? "modalEfectivoRecibido"
            : "modalSeleccionMetodosPago";
        transicionarModalCobro(
            "modalResumenCobroCuenta",
            modalSiguiente
        );
        return;
    }

    transicionarModalCobro(
        "modalResumenCobroCuenta",
        "modalCobroCuenta"
    );
}

function cancelarFlujoCobro() {

    const modal = document.getElementById("modalResumenCobroCuenta");
    bootstrap.Modal.getInstance(modal).hide();
    cuentaSeleccionadaParaCobro = null;
    totalCuentaSeleccionadaCobro = 0;
    metodosPagoSeleccionados = [];
    efectivoRecibidoCuenta = 0;
    confirmandoCobroCuenta = false;
}

async function confirmarCuentaSeleccionada() {

    if (cuentaSeleccionadaParaCobro === null || confirmandoCobroCuenta) {
        return;
    }

    confirmandoCobroCuenta = true;
    habilitarControlesResumenCobro(false);

    try {
        const response = await fetch(
            `/api/cuentas/${cuentaSeleccionadaParaCobro}/confirmar`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    pagos: leerDistribucionPagoCuenta(),
                    efectivo_recibido: efectivoRecibidoCuenta
                })
            }
        );

        const resultado = await response.json();

        if (!response.ok || !resultado.ok) {
            await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: resultado.mensaje ||
                "No se pudo confirmar la venta",
            textoBoton: "Entendido"
        });
            confirmandoCobroCuenta = false;
            habilitarControlesResumenCobro(true);
            return;
        }

        bootstrap.Modal.getInstance(
            document.getElementById("modalResumenCobroCuenta")
        ).hide();
        resultado.cuenta_id = cuentaSeleccionadaParaCobro;
        cuentaSeleccionadaParaCobro = null;
        totalCuentaSeleccionadaCobro = 0;
        metodosPagoSeleccionados = [];
        efectivoRecibidoCuenta = 0;

        await completarCobroCuenta(resultado);
    } catch (error) {
        console.error("Error al confirmar el cobro:", error);
        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "No se pudo completar el cobro. Inténtalo nuevamente.",
            textoBoton: "Entendido"
        });
        confirmandoCobroCuenta = false;
        habilitarControlesResumenCobro(true);
    }
}

async function completarCobroCuenta(resultado) {

    const nombresMetodo = {
        pago_efectivo: "efectivo",
        pago_transferencia: "transferencia",
        pago_tarjeta: "tarjeta"
    };
    const formasPago = Object.entries(resultado.pagos)
        .filter(([, importe]) => importe > 0)
        .map(([metodo]) => nombresMetodo[metodo]);

    // Confirmación que no bloquea: el cajero sigue trabajando y, si quiere,
    // imprime el ticket. No se imprime nada si no lo pulsa.
    mostrarAvisoCobro(
        `✓ Venta de ${formato(resultado.total)} confirmada ` +
        `(${formasPago.join(" + ")}).`,
        resultado.cuenta_id
    );

    await cargarCuentas();

    await cargarCaja();
}

// ---------- Ticket: confirmación del cobro y "Tickets del turno" ----------

let cuentaAvisoCobro = null;

function mostrarAvisoCobro(texto, cuentaId) {
    const aviso = document.getElementById("avisoCobro");
    if (!aviso) {
        return;
    }
    cuentaAvisoCobro = cuentaId;
    document.getElementById("avisoCobroTexto").textContent = texto;
    document.getElementById("imprimirTicketCobro").hidden = cuentaId == null;
    aviso.hidden = false;
    document.body.classList.add("con-aviso-cobro");
    // Para teclado y lectores de pantalla (sin pulsar nada por error).
    aviso.focus({ preventScroll: true });
}

function cerrarAvisoCobro() {
    const aviso = document.getElementById("avisoCobro");
    aviso.hidden = true;
    document.body.classList.remove("con-aviso-cobro");
    cuentaAvisoCobro = null;
}

function crearTicketTurno(cuenta) {
    const elemento = document.createElement("li");
    elemento.className = "ticket-turno" + (cuenta.anulada ? " ticket-turno-anulado" : "");

    const datos = document.createElement("div");
    datos.className = "ticket-turno-datos";
    const nombre = document.createElement("strong");
    nombre.className = "ticket-turno-nombre";
    nombre.textContent = cuenta.nombre;
    if (cuenta.anulada) {
        const etiqueta = document.createElement("span");
        etiqueta.className = "badge bg-danger ms-1";
        etiqueta.textContent = "Anulada";
        nombre.append(" ", etiqueta);
    }
    const meta = document.createElement("span");
    meta.className = "ticket-turno-meta";
    meta.textContent = [cuenta.hora, cuenta.metodo_pago].filter(Boolean).join(" · ");
    datos.append(nombre, meta);

    const total = document.createElement("strong");
    total.className = "ticket-turno-total";
    total.textContent = formato(cuenta.total);

    const imprimir = document.createElement("button");
    imprimir.type = "button";
    imprimir.className = "btn btn-outline-primary btn-sm ticket-turno-imprimir";
    imprimir.textContent = "🖨️ Imprimir";
    imprimir.setAttribute(
        "aria-label",
        `Imprimir ticket de ${cuenta.nombre}` + (cuenta.anulada ? " (anulada)" : "")
    );
    imprimir.addEventListener("click", () => imprimirTicket(cuenta.id));

    elemento.append(datos, total, imprimir);
    return elemento;
}

async function cargarTicketsTurno() {
    const lista = document.getElementById("listaTicketsTurno");
    const estado = document.getElementById("estadoTicketsTurno");
    if (!lista.children.length) {
        estado.textContent = "Cargando tickets...";
    }
    try {
        const response = await fetch("/api/caja/tickets");
        const datos = await response.json();
        if (!response.ok || !datos.ok) {
            throw new Error(datos.mensaje || "No se pudieron cargar los tickets");
        }
        lista.replaceChildren(...datos.cuentas.map(crearTicketTurno));
        estado.textContent = !datos.caja_abierta
            ? "Abre la caja para ver los tickets del turno."
            : datos.cuentas.length
                ? ""
                : "Todavía no hay cuentas cobradas en este turno.";
    } catch (error) {
        console.error("Error al cargar los tickets del turno:", error);
        estado.textContent = "No se pudieron cargar los tickets. Inténtalo de nuevo.";
    }
}

function configurarTickets() {
    const aviso = document.getElementById("avisoCobro");
    if (!aviso) {
        return;
    }
    document.getElementById("imprimirTicketCobro").addEventListener("click", () => {
        if (cuentaAvisoCobro != null) {
            imprimirTicket(cuentaAvisoCobro);
        }
    });
    document.getElementById("cerrarAvisoCobro").addEventListener("click", cerrarAvisoCobro);

    document.getElementById("panelTicketsTurno").addEventListener(
        "show.bs.offcanvas",
        cargarTicketsTurno
    );

    // Ajustes de impresión: ancho del papel (este PC) y ticket de prueba.
    const alternar = document.getElementById("alternarAjustesImpresion");
    const ajustes = document.getElementById("ajustesImpresion");
    alternar.addEventListener("click", () => {
        ajustes.hidden = !ajustes.hidden;
        alternar.setAttribute("aria-expanded", String(!ajustes.hidden));
        if (!ajustes.hidden) {
            document.getElementById(`anchoTicket${leerAnchoTicket()}`).checked = true;
        }
    });
    document.querySelectorAll('input[name="anchoTicket"]').forEach((opcion) => {
        opcion.addEventListener("change", () => guardarAnchoTicket(opcion.value));
    });
    document.getElementById("imprimirTicketPrueba").addEventListener(
        "click",
        () => imprimirTicket("prueba")
    );
}

async function cargarProductos() {

    const response = await fetch(
        "/api/productos"
    );

    const data = await response.json();

    if (!response.ok) {

        console.error(
            "No se pudieron cargar los productos",
            data
        );

        return;
    }

    productosDisponibles = data;
}

async function iniciar() {

    configurarSelectorProductosCuenta();
    configurarTickets();

    document.getElementById(
        "continuarTransferenciaCuenta"
    ).addEventListener(
        "click",
        prepararConfirmacionTransferenciaCuenta
    );
    document.getElementById(
        "confirmarTransferenciaCuenta"
    ).addEventListener(
        "click",
        confirmarTransferenciaCuenta
    );

    await cargarCaja();

    await cargarProductos();

    await cargarCuentas();

    const bandejaTransferencias = document.getElementById(
        "bandejaTransferencias"
    );
    if (bandejaTransferencias) {
        await cargarTransferenciasRecibidas();
        bandejaTransferencias.addEventListener(
            "shown.bs.offcanvas",
            cargarTransferenciasRecibidas
        );
        window.setInterval(
            cargarTransferenciasRecibidas,
            30000
        );
    }
}

const TEXTO_SIN_CUENTA_POR_ESTADO = {
    abierta: "Pulsa «Nueva cuenta» para empezar un pedido.",
    cerrada: "Abre la caja para empezar a registrar cuentas.",
    desconocida: "Abre la caja para empezar a registrar cuentas."
};

// Única fuente de verdad de las acciones de la caja. estado: "abierta",
// "cerrada" o "desconocida" (no se pudo consultar). Cada botón declara en
// data-acciones-caja el estado en el que se muestra; el resto se oculta.
function aplicarEstadoCaja(estado) {

    const estadoValido = Object.prototype.hasOwnProperty.call(
        TEXTO_SIN_CUENTA_POR_ESTADO,
        estado
    )
        ? estado
        : "desconocida";

    cajaAbierta = estadoValido === "abierta";

    document.getElementById(
        "estadoCajaPanel"
    ).dataset.estadoCaja = estadoValido;

    document.querySelectorAll("[data-acciones-caja]").forEach(boton => {
        boton.hidden = boton.dataset.accionesCaja !== estadoValido;
    });

    document.getElementById(
        "textoSinCuenta"
    ).textContent = TEXTO_SIN_CUENTA_POR_ESTADO[estadoValido];
}

async function cargarCaja() {

    const contenedor =
        document.getElementById(
            "cajaContainer"
        );

    let response;
    let data;

    try {
        response = await fetch(
            "/api/caja"
        );
        data = await response.json();
    } catch (error) {
        console.error("No se pudo consultar la caja:", error);
        response = { ok: false };
        data = {};
    }

    if (
        !response.ok ||
        data.ok === false
    ) {
        aplicarEstadoCaja("desconocida");

        contenedor.innerHTML = `

            <div class="text-danger fw-semibold">

                No se pudo consultar la caja

            </div>

        `;

        return;
    }

    if (!data.abierta) {

        aplicarEstadoCaja("cerrada");

        contenedor.innerHTML = `

            <div class="d-flex align-items-center gap-3">

                <span
                    class="caja-estado-punto cerrada"
                >
                </span>

                <strong>
                    Caja cerrada
                </strong>

            </div>

        `;

        return;
    }

    aplicarEstadoCaja("abierta");

    contenedor.innerHTML = `

        <div class="d-flex align-items-center gap-3">

            <span
                class="caja-estado-punto abierta"
            >
            </span>

            <div>

                <strong>
                    Caja abierta
                </strong>

                <div class="small text-muted">

                    Apertura:
                    ${formato(data.apertura)}

                </div>

            </div>

        </div>

    `;
}

function mostrarModalAperturaCaja() {

    construirConteoEfectivo("conteoEfectivoApertura");

    const modal =
        bootstrap.Modal.getOrCreateInstance(
            document.getElementById(
                "modalAperturaCaja"
            )
        );

    modal.show();

    setTimeout(
        () => {
            enfocarConteoEfectivo("conteoEfectivoApertura");
        },
        300
    );
}


async function mostrarModalCierreCaja() {

    try {
        const response = await fetch("/api/caja");
        const data = await response.json();

        if (!response.ok || data.ok === false) {
            await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: data.mensaje || "No se pudo consultar la caja",
            textoBoton: "Entendido"
        });
            return;
        }

        if (!data.abierta) {
            await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "No tienes una caja abierta",
            textoBoton: "Entendido"
        });
            return;
        }

        if (data.cuentas_abiertas > 0) {
            await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: `No puedes cerrar la caja. Tienes ${data.cuentas_abiertas} cuenta(s) abierta(s). Confírmalas o cancélalas primero.`,
            textoBoton: "Entendido"
        });
            return;
        }
    } catch (error) {
        console.error("Error al validar el cierre de caja:", error);
        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: "No se pudo consultar la caja. Inténtalo nuevamente.",
            textoBoton: "Entendido"
        });
        return;
    }

    construirConteoEfectivo("conteoEfectivoCierre");
    document.getElementById(
        "cierreTransferencia"
    ).value = "";
    document.getElementById(
        "cierreTarjeta"
    ).value = "";
    document.getElementById(
        "sinPagosElectronicos"
    ).checked = false;
    actualizarFormularioCierreElectronico();

    const modal =
        bootstrap.Modal.getOrCreateInstance(
            document.getElementById(
                "modalCierreCaja"
            )
        );

    modal.show();

    setTimeout(
        () => {

            enfocarConteoEfectivo("conteoEfectivoCierre");
        },
        300
    );
}

// Conteo del efectivo por denominaciones (pesos colombianos).
// Lo comparten los modales de apertura y cierre (templates/_conteo_efectivo.html).
// El servidor vuelve a validar el desglose y calcula el total él mismo.
const DENOMINACIONES_EFECTIVO = [
    { valor: 100000, tipo: "Billetes" },
    { valor: 50000, tipo: "Billetes" },
    { valor: 20000, tipo: "Billetes" },
    { valor: 10000, tipo: "Billetes" },
    { valor: 5000, tipo: "Billetes" },
    { valor: 2000, tipo: "Billetes" },
    { valor: 1000, tipo: "Monedas" },
    { valor: 500, tipo: "Monedas" },
    { valor: 200, tipo: "Monedas" },
    { valor: 100, tipo: "Monedas" },
    { valor: 50, tipo: "Monedas" }
];
const MAXIMO_UNIDADES_DENOMINACION = 10000;

function construirConteoEfectivo(contenedorId) {

    const contenedor = document.getElementById(contenedorId);
    contenedor.replaceChildren();
    let tipoActual = null;

    DENOMINACIONES_EFECTIVO.forEach(({ valor, tipo }) => {

        if (tipo !== tipoActual) {
            tipoActual = tipo;
            const titulo = document.createElement("div");
            titulo.className = "conteo-efectivo-grupo";
            titulo.textContent = tipo;
            contenedor.appendChild(titulo);
        }

        const idCampo = `${contenedorId}-${valor}`;
        const fila = document.createElement("div");
        fila.className = "conteo-efectivo-fila";

        const etiqueta = document.createElement("label");
        etiqueta.className = "conteo-efectivo-denominacion cb-money";
        etiqueta.htmlFor = idCampo;
        etiqueta.textContent = formato(valor);

        const controles = document.createElement("div");
        controles.className = "input-group input-group-sm conteo-efectivo-controles";

        const menos = document.createElement("button");
        menos.type = "button";
        menos.className = "btn btn-outline-secondary";
        menos.textContent = "−";
        menos.setAttribute("aria-label", `Quitar uno de ${formato(valor)}`);

        const campo = document.createElement("input");
        campo.type = "text";
        campo.id = idCampo;
        campo.className = "form-control text-center conteo-efectivo-cantidad";
        campo.inputMode = "numeric";
        campo.pattern = "[0-9]*";
        campo.autocomplete = "off";
        campo.placeholder = "0";
        campo.dataset.denominacion = String(valor);

        const mas = document.createElement("button");
        mas.type = "button";
        mas.className = "btn btn-outline-secondary";
        mas.textContent = "+";
        mas.setAttribute("aria-label", `Añadir uno de ${formato(valor)}`);

        const subtotal = document.createElement("span");
        subtotal.className = "conteo-efectivo-subtotal cb-money";
        subtotal.textContent = formato(0);

        campo.addEventListener("input", () => {
            const limpio = campo.value.replace(/\D/g, "").replace(/^0+(?=\d)/, "");
            campo.value = limpio === ""
                ? ""
                : String(Math.min(Number(limpio), MAXIMO_UNIDADES_DENOMINACION));
            actualizarConteoEfectivo(contenedorId);
        });
        menos.addEventListener("click", () => cambiarCantidadDenominacion(contenedorId, campo, -1));
        mas.addEventListener("click", () => cambiarCantidadDenominacion(contenedorId, campo, 1));

        controles.append(menos, campo, mas);
        fila.append(etiqueta, controles, subtotal);
        contenedor.appendChild(fila);
    });

    actualizarConteoEfectivo(contenedorId);
}

function enfocarConteoEfectivo(contenedorId) {

    const primerCampo = document.querySelector(
        `#${contenedorId} .conteo-efectivo-cantidad`
    );
    if (primerCampo) {
        primerCampo.focus();
    }
}

function cambiarCantidadDenominacion(contenedorId, campo, paso) {

    const actual = Number(campo.value) || 0;
    const nueva = Math.min(
        Math.max(actual + paso, 0),
        MAXIMO_UNIDADES_DENOMINACION
    );
    campo.value = nueva === 0 ? "" : String(nueva);
    actualizarConteoEfectivo(contenedorId);
}

function leerConteoEfectivo(contenedorId) {

    const desglose = {};
    let total = 0;

    document.querySelectorAll(
        `#${contenedorId} .conteo-efectivo-cantidad`
    ).forEach((campo) => {
        const cantidad = Number(campo.value) || 0;
        if (cantidad > 0) {
            desglose[campo.dataset.denominacion] = cantidad;
            total += Number(campo.dataset.denominacion) * cantidad;
        }
    });

    return { desglose, total };
}

function actualizarConteoEfectivo(contenedorId) {

    const contenedor = document.getElementById(contenedorId);

    contenedor.querySelectorAll(".conteo-efectivo-fila").forEach((fila) => {
        const campo = fila.querySelector(".conteo-efectivo-cantidad");
        const cantidad = Number(campo.value) || 0;
        fila.querySelector(".conteo-efectivo-subtotal").textContent =
            formato(cantidad * Number(campo.dataset.denominacion));
        fila.classList.toggle("conteo-efectivo-fila-activa", cantidad > 0);
    });

    document.getElementById(contenedor.dataset.total).textContent =
        formato(leerConteoEfectivo(contenedorId).total);
}

function mostrarDesgloseEfectivo(listaId, desglose) {

    const lista = document.getElementById(listaId);
    lista.replaceChildren();

    const filas = DENOMINACIONES_EFECTIVO.filter(
        ({ valor }) => Number(desglose?.[String(valor)]) > 0
    );

    if (!filas.length) {
        const vacio = document.createElement("li");
        vacio.className = "list-group-item text-muted";
        vacio.textContent = "Sin efectivo contado";
        lista.appendChild(vacio);
        return;
    }

    filas.forEach(({ valor }) => {
        const cantidad = Number(desglose[String(valor)]);
        const item = document.createElement("li");
        item.className = "list-group-item d-flex justify-content-between";

        const detalle = document.createElement("span");
        detalle.textContent = `${cantidad} × ${formato(valor)}`;

        const subtotal = document.createElement("span");
        subtotal.className = "cb-money";
        subtotal.textContent = formato(cantidad * valor);

        item.append(detalle, subtotal);
        lista.appendChild(item);
    });
}

function actualizarFormularioCierreElectronico() {

    const desactivar = document.getElementById(
        "sinPagosElectronicos"
    ).checked;

    const campos = document.getElementById(
        "camposPagosElectronicos"
    );

    campos.disabled = desactivar;

    if (desactivar) {
        document.getElementById(
            "cierreTransferencia"
        ).value = "";
        document.getElementById(
            "cierreTarjeta"
        ).value = "";
    }
}


async function mostrarModalGastoCaja() {

    if (!cajaAbierta) {
        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Debes abrir tu caja antes de registrar un gasto",
            textoBoton: "Entendido"
        });
        return;
    }

    document.getElementById(
        "conceptoGastoCaja"
    ).value = "";

    document.getElementById(
        "categoriaGastoCaja"
    ).value = "";

    document.getElementById(
        "valorGastoCaja"
    ).value = "";

    const modal =
        bootstrap.Modal.getOrCreateInstance(
            document.getElementById(
                "modalGastoCaja"
            )
        );

    modal.show();

    setTimeout(
        () => {
            document.getElementById(
                "conceptoGastoCaja"
            ).focus();
        },
        300
    );
}


function revisarAperturaCaja() {

    const conteo = leerConteoEfectivo("conteoEfectivoApertura");

    mostrarDesgloseEfectivo("confirmarDesgloseApertura", conteo.desglose);
    document.getElementById(
        "confirmarTotalApertura"
    ).textContent = formato(conteo.total);

    transicionarModalCierreCaja(
        "modalAperturaCaja",
        "modalConfirmarAperturaCaja"
    );
}

function volverEditarAperturaCaja() {

    transicionarModalCierreCaja(
        "modalConfirmarAperturaCaja",
        "modalAperturaCaja"
    );
}

async function abrirCaja() {

    const conteo = leerConteoEfectivo("conteoEfectivoApertura");
    const boton = document.getElementById("confirmarAperturaFinal");
    boton.disabled = true;

    try {
        const response = await fetch(
            "/api/caja/apertura",
            {
                method: "POST",

                headers: {
                    "Content-Type":
                        "application/json"
                },

                body: JSON.stringify({
                    desglose_efectivo: conteo.desglose
                })
            }
        );

        const resultado = await response.json();

        if (!response.ok || !resultado.ok) {
            await mostrarAviso({
                tipo: "error",
                titulo: "Se produjo un error",
                mensaje: resultado.mensaje ||
                "No se pudo abrir la caja",
                textoBoton: "Entendido"
            });
            return;
        }

        bootstrap.Modal.getInstance(
            document.getElementById(
                "modalConfirmarAperturaCaja"
            )
        ).hide();

        await cargarCaja();
    } catch (error) {
        console.error("Error al abrir la caja:", error);
        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: "No se pudo abrir la caja. Inténtalo nuevamente.",
            textoBoton: "Entendido"
        });
    } finally {
        boton.disabled = false;
    }
}

function transicionarModalGasto(modalActualId, modalSiguienteId) {

    const modalActual = document.getElementById(modalActualId);
    const modalSiguiente = document.getElementById(modalSiguienteId);

    modalActual.addEventListener(
        "hidden.bs.modal",
        () => bootstrap.Modal.getOrCreateInstance(modalSiguiente).show(),
        { once: true }
    );

    bootstrap.Modal.getInstance(modalActual).hide();
}

async function revisarGastoCaja() {

    const concepto = document.getElementById(
        "conceptoGastoCaja"
    ).value.trim();
    const categoria = document.getElementById(
        "categoriaGastoCaja"
    ).value;
    const valorInput = document.getElementById(
        "valorGastoCaja"
    ).value.trim();
    const valor = Number(valorInput);

    if (
        !concepto ||
        concepto.length > 200 ||
        !categoria ||
        !valorInput ||
        !Number.isFinite(valor) ||
        valor <= 0
    ) {
        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Introduce un concepto, selecciona una categoría y un valor válido mayor que cero",
            textoBoton: "Entendido"
        });
        return;
    }

    document.getElementById(
        "resumenConceptoGasto"
    ).textContent = concepto;
    document.getElementById(
        "resumenCategoriaGasto"
    ).textContent = categoria;
    document.getElementById(
        "resumenValorGasto"
    ).textContent = formato(valor);

    transicionarModalGasto(
        "modalGastoCaja",
        "modalConfirmarGastoCaja"
    );
}

async function confirmarRegistroGastoCaja() {

    const concepto = document.getElementById(
        "conceptoGastoCaja"
    ).value.trim();
    const categoria = document.getElementById(
        "categoriaGastoCaja"
    ).value;
    const valor = Number(
        document.getElementById("valorGastoCaja").value.trim()
    );
    const boton = document.getElementById("confirmarRegistroGastoCaja");
    boton.disabled = true;

    try {
        const response = await fetch(
            "/api/gasto",
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    concepto,
                    categoria,
                    valor
                })
            }
        );

        const resultado = await response.json();

        if (!response.ok || !resultado.ok) {
            await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: resultado.mensaje ||
                "No se pudo registrar el gasto",
            textoBoton: "Entendido"
        });
            return;
        }
    } catch (error) {
        console.error("Error al registrar el gasto:", error);
        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: "No se pudo registrar el gasto. Inténtalo nuevamente.",
            textoBoton: "Entendido"
        });
        return;
    } finally {
        boton.disabled = false;
    }

    bootstrap.Modal.getInstance(
        document.getElementById(
            "modalConfirmarGastoCaja"
        )
    ).hide();

    await cargarCaja();
}

function volverEditarGastoCaja() {

    transicionarModalGasto(
        "modalConfirmarGastoCaja",
        "modalGastoCaja"
    );
}

function transicionarModalCierreCaja(modalActualId, modalSiguienteId) {

    const modalActual = document.getElementById(modalActualId);
    const modalSiguiente = document.getElementById(modalSiguienteId);

    modalActual.addEventListener(
        "hidden.bs.modal",
        () => bootstrap.Modal.getOrCreateInstance(modalSiguiente).show(),
        { once: true }
    );

    bootstrap.Modal.getInstance(modalActual).hide();
}

async function cerrarCaja() {

    const conteo = leerConteoEfectivo("conteoEfectivoCierre");
    const cierreTransferenciaInput = document.getElementById(
        "cierreTransferencia"
    ).value.trim();
    const cierreTarjetaInput = document.getElementById(
        "cierreTarjeta"
    ).value.trim();
    const cierreTransferencia = cierreTransferenciaInput
        ? Number(cierreTransferenciaInput)
        : 0;
    const cierreTarjeta = cierreTarjetaInput
        ? Number(cierreTarjetaInput)
        : 0;
    const sinPagosElectronicos = document.getElementById(
        "sinPagosElectronicos"
    ).checked;

    if (
        !Number.isFinite(cierreTransferencia) ||
        cierreTransferencia < 0 ||
        !Number.isFinite(cierreTarjeta) ||
        cierreTarjeta < 0
    ) {

        await mostrarAviso({
            tipo: "advertencia",
            titulo: "Atención",
            mensaje: "Introduce correctamente los pagos electrónicos",
            textoBoton: "Entendido"
        });

        return;
    }

    mostrarDesgloseEfectivo("confirmarDesgloseEfectivo", conteo.desglose);
    document.getElementById(
        "confirmarCierreEfectivo"
    ).textContent = formato(conteo.total);
    document.getElementById(
        "confirmarCierreTransferencias"
    ).textContent = formato(sinPagosElectronicos ? 0 : cierreTransferencia);
    document.getElementById(
        "confirmarCierreTarjeta"
    ).textContent = formato(sinPagosElectronicos ? 0 : cierreTarjeta);

    transicionarModalCierreCaja(
        "modalCierreCaja",
        "modalConfirmarCierreCaja"
    );
}

function volverEditarCierreCaja() {

    transicionarModalCierreCaja(
        "modalConfirmarCierreCaja",
        "modalCierreCaja"
    );
}

async function confirmarCierreCaja() {

    const conteo = leerConteoEfectivo("conteoEfectivoCierre");
    const cierreTransferenciaInput = document.getElementById(
        "cierreTransferencia"
    ).value.trim();
    const cierreTarjetaInput = document.getElementById(
        "cierreTarjeta"
    ).value.trim();
    const sinPagosElectronicos = document.getElementById(
        "sinPagosElectronicos"
    ).checked;
    const cierreTransferencia = sinPagosElectronicos || !cierreTransferenciaInput
        ? 0
        : Number(cierreTransferenciaInput);
    const cierreTarjeta = sinPagosElectronicos || !cierreTarjetaInput
        ? 0
        : Number(cierreTarjetaInput);
    const boton = document.getElementById("confirmarCierreFinal");
    boton.disabled = true;

    try {
        const response = await fetch(
            "/api/caja/cierre",
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    desglose_efectivo: conteo.desglose,
                    cierre_transferencia: cierreTransferencia,
                    cierre_tarjeta: cierreTarjeta,
                    desactivar_electronicos: sinPagosElectronicos
                })
            }
        );
        const resultado = await response.json();

        if (!response.ok || !resultado.ok) {
            await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: resultado.mensaje ||
                "Debes cerrar todas tus cuentas antes de cerrar la caja",
            textoBoton: "Entendido"
        });
            return;
        }

        mostrarDesgloseEfectivo(
            "resumenDesgloseEfectivo",
            resultado.desglose_efectivo
        );
        document.getElementById(
            "resumenCierreEfectivo"
        ).textContent = formato(resultado.cierre_efectivo);
        document.getElementById(
            "resumenCierreTransferencias"
        ).textContent = formato(resultado.cierre_transferencia);
        document.getElementById(
            "resumenCierreTarjeta"
        ).textContent = formato(resultado.cierre_tarjeta);
        document.getElementById(
            "resumenCierreGastos"
        ).textContent = formato(resultado.total_gastos);
        document.getElementById(
            "resumenCierreRecaudo"
        ).textContent = formato(resultado.recaudo_neto);
        document.getElementById(
            "resumenCierreCuentas"
        ).textContent = resultado.cantidad_cuentas_cobradas;

        transicionarModalCierreCaja(
            "modalConfirmarCierreCaja",
            "modalResumenCierreCaja"
        );

        await cargarCaja();
    } catch (error) {
        console.error("Error al cerrar la caja:", error);
        await mostrarAviso({
            tipo: "error",
            titulo: "Se produjo un error",
            mensaje: "No se pudo cerrar la caja. Inténtalo nuevamente.",
            textoBoton: "Entendido"
        });
    } finally {
        boton.disabled = false;
    }
}

iniciar();
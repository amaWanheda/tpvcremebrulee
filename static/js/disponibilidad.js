// Etiqueta de disponibilidad compartida por la Caja (selector "Añadir
// productos") y la Gestión de carta, para que ambas digan lo mismo.
// El umbral llega del backend: window.UMBRAL_POCAS_UNIDADES
// (UMBRAL_POCAS_UNIDADES en app.py).

// null si el producto es ilimitado; si no, {tipo, texto, cantidad} con
// tipo "normal", "pocas" (ámbar) o "agotado".
function estadoDisponibilidad(producto) {
    if (!producto || producto.ilimitado !== false) {
        return null;
    }
    const cantidad = Math.max(0, Math.trunc(Number(producto.cantidad_disponible) || 0));
    if (producto.agotado === true || cantidad === 0) {
        return { tipo: "agotado", texto: "Agotado", cantidad: 0 };
    }
    const umbral = Number(window.UMBRAL_POCAS_UNIDADES) || 0;
    return {
        tipo: cantidad <= umbral ? "pocas" : "normal",
        texto: `Quedan ${cantidad}`,
        cantidad
    };
}

function crearEtiquetaDisponibilidad(producto) {
    const estado = estadoDisponibilidad(producto);
    if (!estado) {
        return null;
    }
    const etiqueta = document.createElement("span");
    etiqueta.className = `disponibilidad-etiqueta disponibilidad-${estado.tipo}`;
    etiqueta.textContent = estado.texto;
    return etiqueta;
}

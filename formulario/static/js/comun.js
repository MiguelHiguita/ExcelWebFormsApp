/* Utilidades compartidas: API con CSRF, alertas, diálogo, toasts, iconos. */
(function () {
  "use strict";

  const csrf = () => document.querySelector('meta[name="csrf-token"]').content;

  function icono(nombre, clase) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "ico" + (clase ? " " + clase : ""));
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#i-" + nombre);
    svg.appendChild(use);
    return svg;
  }

  function el(tag, props, ...hijos) {
    const e = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === "class") e.className = v;
        else if (k === "text") e.textContent = v;
        else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
        else e.setAttribute(k, v === true ? "" : v);
      }
    }
    for (const h of hijos.flat()) if (h !== null && h !== undefined) e.append(h);
    return e;
  }

  async function api(url, cuerpo) {
    let resp;
    try {
      resp = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
        body: JSON.stringify(cuerpo || {}),
        credentials: "same-origin",
      });
    } catch (e) {
      return { ok: false, tipo: "error", mensaje: "No hay conexión con la aplicación. Vuelva a abrir el formulario." };
    }
    let datos;
    try { datos = await resp.json(); } catch (e) {
      datos = { ok: false, tipo: "error", mensaje: resp.status === 503
        ? "El formulario se está cerrando. Vuelva a abrirlo desde su acceso directo."
        : "Respuesta inválida del servidor (" + resp.status + ")." };
    }
    if (resp.status === 401 && datos.redirigir) {
      setTimeout(() => { window.location.href = datos.redirigir; }, 1500);
    }
    return datos;
  }

  const CLASE_ALERTA = { success: "exito", exito: "exito", warning: "aviso", aviso: "aviso", error: "error", info: "info" };

  function alerta(tipo, mensaje, opciones) {
    const o = opciones || {};
    const hijos = [];
    if (o.icono) hijos.push(icono(o.icono));
    const p = el("p", { text: mensaje });
    hijos.push(p);
    const caja = el("div", { class: "alerta " + (CLASE_ALERTA[tipo] || "info"), role: tipo === "error" ? "alert" : "status" }, hijos);
    if (o.lista && o.lista.length) {
      const ul = el("ul");
      o.lista.forEach((t) => ul.append(el("li", { text: t })));
      p.append(ul);
    }
    return caja;
  }

  function toast(mensaje, iconoNombre) {
    const t = el("div", { class: "toast", role: "status" }, iconoNombre ? icono(iconoNombre) : null, el("span", { text: mensaje }));
    document.getElementById("toasts").append(t);
    setTimeout(() => t.remove(), 4000);
  }

  /* Diálogo modal: devuelve {cuerpo, cerrar, bloquear(bool)}.
     opciones.fijo: no se cierra con Escape ni con clic fuera (solo con sus botones). */
  function dialogo(titulo, alCerrar, opciones) {
    const fijo = !!(opciones && opciones.fijo);
    let bloqueado = false;
    const cuerpo = el("div", { class: "modal-cuerpo" });
    const btnCerrar = el("button", { type: "button", class: "modal-cerrar", "aria-label": "Cerrar" }, icono("close"));
    const idTitulo = "modal-titulo-" + Date.now();
    const modal = el("div", { class: "modal", role: "dialog", "aria-modal": "true", "aria-labelledby": idTitulo },
      btnCerrar, el("h3", { id: idTitulo, text: titulo }), cuerpo);
    const fondo = el("div", { class: "modal-fondo" }, modal);
    const previo = document.activeElement;
    const fuera = [...document.body.children].filter((n) => !n.inert);  // lo de atrás no recibe foco ni clics

    function cerrar() {
      if (bloqueado) return;
      document.removeEventListener("keydown", teclas);
      fondo.remove();
      fuera.forEach((n) => { n.inert = false; });
      if (previo && previo.focus) previo.focus();
      if (alCerrar) alCerrar();
    }
    function teclas(ev) { if (ev.key === "Escape" && !fijo) cerrar(); }
    btnCerrar.addEventListener("click", cerrar);
    fondo.addEventListener("mousedown", (ev) => { if (ev.target === fondo && !fijo) cerrar(); });
    document.addEventListener("keydown", teclas);
    document.body.append(fondo);
    fuera.forEach((n) => { n.inert = true; });
    setTimeout(() => { const b = cuerpo.querySelector("button:not(:disabled)"); (b || btnCerrar).focus(); }, 0);
    return {
      cuerpo,
      cerrar,
      bloquear(v) { bloqueado = !!v; btnCerrar.disabled = !!v; },
    };
  }

  function formatoNumero(valor, decimales) {
    return new Intl.NumberFormat("es-CO", { minimumFractionDigits: 0, maximumFractionDigits: decimales }).format(valor);
  }

  /* Latido: mientras haya una página abierta el servidor sigue activo; al cerrar el navegador se apaga solo. */
  (function latido() {
    const id = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : Date.now() + "-" + Math.random().toString(16).slice(2);
    const url = (evento) => "/__latido?id=" + encodeURIComponent(id) + "&evento=" + evento;
    let fallos = 0;
    let aviso = null;
    function vivo() {
      fetch(url("vivo"), { method: "POST", cache: "no-store", credentials: "same-origin" })
        .then((r) => { fallos = r.ok ? 0 : fallos + 1; })
        .catch(() => { fallos += 1; })
        .finally(() => {
          const contenido = document.querySelector(".contenido");
          if (fallos >= 2 && !aviso && contenido) {
            aviso = alerta("error", "El formulario se cerró. Vuelva a abrirlo desde su acceso directo.");
            contenido.prepend(aviso);
          } else if (fallos === 0 && aviso) {  // se recuperó (p. ej. tras suspender el PC): se quita el aviso
            aviso.remove();
            aviso = null;
          }
        });
    }
    function avisar(evento) { try { navigator.sendBeacon(url(evento)); } catch (e) { /* sin conexión */ } }
    window.addEventListener("pageshow", vivo);                        // carga y regreso con "Atrás"
    window.addEventListener("pagehide", () => avisar("cerrar"));      // pestaña o navegador cerrado
    document.addEventListener("freeze", () => avisar("congelar"));    // pestaña suspendida por el navegador
    document.addEventListener("resume", vivo);
    setInterval(vivo, 20000);
  })();

  window.APP = { api, alerta, toast, dialogo, icono, el, formatoNumero, esperar: (ms) => new Promise((r) => setTimeout(r, ms)) };
})();

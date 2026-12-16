/* Administración de usuarios: ingreso del administrador y gestión del archivo único de usuarios
   (compartido por todas las copias del formulario). */
(function () {
  "use strict";
  const { api, alerta, toast, dialogo, icono, el, esperar } = window.APP;
  const $ = (id) => document.getElementById(id);

  /* ------------------------------------------------------------ ingreso del administrador */
  const formLogin = $("form-admin-login");
  if (formLogin) {
    const usuario = $("usuario"), pin = $("pin"), alertas = $("alertas-login"), verPin = $("ver-pin");
    let enviando = false;
    verPin.addEventListener("click", () => {
      const visible = pin.type === "text";
      pin.type = visible ? "password" : "text";
      verPin.replaceChildren(icono(visible ? "visibility" : "visibility_off"));
      verPin.setAttribute("aria-label", visible ? "Mostrar PIN" : "Ocultar PIN");
    });
    formLogin.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (enviando) return;
      if (!usuario.value.trim() || !pin.value) {
        alertas.replaceChildren(alerta("warning", "Campos obligatorios"));
        return;
      }
      enviando = true;
      const r = await api("/api/admin/login", { usuario: usuario.value, pin: pin.value });
      if (r.ok) {
        alertas.replaceChildren(alerta("success", r.mensaje, { icono: "how_to_reg" }));
        await esperar(600);
        window.location.href = r.redirigir;
        return;
      }
      alertas.replaceChildren(alerta(r.tipo || "error", r.mensaje || "No fue posible ingresar"));
      pin.value = "";
      pin.focus();
      enviando = false;
    });
    return;
  }

  /* ------------------------------------------------------------ panel */
  const datos = JSON.parse($("datos-admin").textContent);
  const cuerpoTabla = $("cuerpo-usuarios"), buscar = $("buscar"), alertas = $("alertas-admin"), resumen = $("resumen");
  let usuarios = [];

  const normal = (t) => (t || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

  async function cargar() {
    const r = await api("/api/admin/usuarios");
    if (!r.ok) {
      alertas.replaceChildren(alerta(r.tipo || "error", r.mensaje || "No se pudo leer la lista de usuarios."));
      return;
    }
    alertas.replaceChildren();
    usuarios = r.usuarios;
    pintar();
  }

  function pintar() {
    const q = normal(buscar.value.trim());
    const visibles = usuarios.filter((u) => !q || normal(u.usuario + " " + u.nombre + " " + u.area).includes(q));
    cuerpoTabla.replaceChildren(...(visibles.length ? visibles.map(fila)
      : [el("tr", null, el("td", { colspan: "6", class: "vacio",
          text: q ? "Ningún usuario coincide con la búsqueda." : "No hay usuarios." }))]));
    const activos = usuarios.filter((u) => u.activo).length;
    resumen.textContent = usuarios.length + " usuario(s): " + activos + " activo(s), "
      + (usuarios.length - activos) + " inactivo(s).";
  }

  function boton(texto, nombreIcono, alClic, opciones) {
    const o = opciones || {};
    return el("button", {
      type: "button", class: "boton boton-chico" + (o.peligro ? " boton-peligro" : ""),
      disabled: !!o.deshabilitado, title: o.titulo, onclick: alClic,
    }, nombreIcono ? icono(nombreIcono) : null, el("span", { text: texto }));
  }

  function fila(u) {
    const yo = u.usuario === datos.yo;
    const propio = yo ? "No puede aplicarlo a su propio usuario" : undefined;
    return el("tr", { class: u.activo ? "" : "inactivo" },
      el("td", null, el("strong", { text: u.usuario }), yo ? el("span", { class: "etiqueta-estado admin marca-yo", text: "usted" }) : null),
      el("td", { text: u.nombre }),
      el("td", { text: u.area }),
      el("td", null, el("span", { class: "etiqueta-estado " + (u.activo ? "activo" : "inactivo"), text: u.activo ? "Activo" : "Inactivo" })),
      el("td", null, u.admin ? el("span", { class: "etiqueta-estado admin", text: "Administrador" }) : "Usuario"),
      el("td", { class: "col-acciones" },
        boton("Editar", null, () => editar(u)),
        boton("PIN", "passkey", () => restablecerPin(u)),
        boton(u.activo ? "Desactivar" : "Activar", null, () => cambiarEstado(u),
          { deshabilitado: yo && u.activo, titulo: u.activo ? propio : undefined }),
        boton(u.admin ? "Quitar admin" : "Hacer admin", null, () => cambiarRol(u),
          { deshabilitado: yo && u.admin, titulo: u.admin ? propio : undefined }),
        boton("Eliminar", "delete", () => eliminar(u), { peligro: true, deshabilitado: yo, titulo: propio })));
  }

  /* ------------------------------------------------------------ campos y diálogos */
  function campoTexto(etiqueta, props, ayuda) {
    const input = el("input", Object.assign({ type: "text", autocomplete: "off", spellcheck: "false" }, props));
    return {
      input,
      nodo: el("label", { class: "campo" }, el("span", { class: "etiqueta", text: etiqueta }),
        el("span", { class: "entrada" }, input), ayuda ? el("span", { class: "ayuda-campo", text: ayuda }) : null),
    };
  }

  function campoArea(valor) {
    const select = el("select", { "aria-label": "Área" },
      el("option", { value: "", text: "Seleccione el área", disabled: true }),
      datos.areas.map((a) => el("option", { value: a, text: a })));
    select.value = valor || "";
    return {
      select,
      nodo: el("label", { class: "campo" }, el("span", { class: "etiqueta", text: "Área" }),
        el("span", { class: "selector" }, select, icono("expand_more"))),
    };
  }

  /* Diálogo con formulario: enviar() devuelve la respuesta de la API; alExito(r) se ejecuta tras cerrarlo. */
  function formulario(titulo, campos, textoBoton, enviar, alExito) {
    const d = dialogo(titulo);
    const avisos = el("div", { class: "alertas", role: "status" });
    const btn = el("button", { type: "submit", class: "boton" }, el("span", { text: textoBoton }));
    const cancelar = el("button", { type: "button", class: "boton", onclick: () => d.cerrar() }, el("span", { text: "Cancelar" }));
    const form = el("form", { class: "form-dialogo", novalidate: true }, campos, avisos,
      el("div", { class: "acciones-fila" }, cancelar, btn));
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (btn.disabled) return;
      btn.disabled = cancelar.disabled = true;
      d.bloquear(true);
      const r = await enviar();
      d.bloquear(false);
      btn.disabled = cancelar.disabled = false;
      if (r.ok) {
        d.cerrar();
        if (alExito) alExito(r);
        return;
      }
      avisos.replaceChildren(alerta(r.tipo || "error", r.mensaje || "No fue posible guardar."));
    });
    d.cuerpo.append(form);
    setTimeout(() => { const i = form.querySelector("input:not([readonly]), select"); if (i) i.focus(); }, 10);
  }

  function confirmar(titulo, mensaje, textoBoton, accion, peligro) {
    const d = dialogo(titulo);
    const avisos = el("div", { class: "alertas", role: "status" });
    const no = el("button", { type: "button", class: "boton", onclick: () => d.cerrar() }, el("span", { text: "Cancelar" }));
    const si = el("button", { type: "button", class: "boton" + (peligro ? " boton-peligro" : "") }, el("span", { text: textoBoton }));
    si.addEventListener("click", async () => {
      si.disabled = no.disabled = true;
      d.bloquear(true);
      const r = await accion();
      d.bloquear(false);
      si.disabled = no.disabled = false;
      if (r.ok) {
        d.cerrar();
        listo(r);
        return;
      }
      avisos.replaceChildren(alerta(r.tipo || "error", r.mensaje || "No fue posible guardar."));
    });
    d.cuerpo.append(el("p", { class: "texto-dialogo", text: mensaje }), avisos, el("div", { class: "acciones-fila" }, no, si));
  }

  function mostrarPin(usuario, pin) {
    const d = dialogo("PIN asignado", null, { fijo: true });  // no se cierra por accidente: el PIN no se vuelve a mostrar
    const copiar = el("button", { type: "button", class: "boton" }, el("span", { text: "Copiar" }));
    copiar.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(pin);
        toast("PIN copiado", "check_circle");
      } catch (e) {
        toast("No se pudo copiar: selecciónelo y cópielo manualmente", "warning");
      }
    });
    d.cuerpo.append(
      el("p", { class: "texto-dialogo", text: "Usuario: " + usuario }),
      el("div", { class: "pin-generado", text: pin }),
      alerta("warning", "Anótelo y entréguelo al usuario por un canal privado. No se volverá a mostrar.", { icono: "warning" }),
      el("div", { class: "acciones-fila" }, copiar,
        el("button", { type: "button", class: "boton", onclick: () => d.cerrar() }, el("span", { text: "Listo" }))));
  }

  function listo(r) {
    toast(r.mensaje, "check_circle");
    cargar();
  }

  /* ------------------------------------------------------------ acciones */
  const AYUDA_PIN = "Déjelo vacío para generar uno aleatorio de 6 dígitos. Mínimo 4 caracteres; no se aceptan 1234, 0000 ni años.";

  function nuevo() {
    const usuario = campoTexto("Usuario (de red)", { placeholder: "Ej: user1", maxlength: "40" });
    const nombre = campoTexto("Nombre completo", { maxlength: "80" });
    const area = campoArea("");
    const pin = campoTexto("PIN (opcional)", { maxlength: "64" }, AYUDA_PIN);
    const admin = el("input", { type: "checkbox" });
    formulario("Nuevo usuario", [usuario.nodo, nombre.nodo, area.nodo, pin.nodo,
      el("label", { class: "casilla" }, admin, el("span", { text: "Administrador (puede entrar a esta sección)" }))],
    "Crear", () => api("/api/admin/crear", {
      usuario: usuario.input.value, nombre: nombre.input.value, area: area.select.value,
      admin: admin.checked, pin: pin.input.value,
    }), (r) => {
      listo(r);
      if (r.pin) mostrarPin(r.usuario, r.pin);
    });
  }

  function editar(u) {
    const usuario = campoTexto("Usuario", { value: u.usuario, readonly: true });
    const nombre = campoTexto("Nombre completo", { value: u.nombre, maxlength: "80" });
    const area = campoArea(u.area);
    formulario("Editar usuario", [usuario.nodo, nombre.nodo, area.nodo], "Guardar",
      () => api("/api/admin/editar", { usuario: u.usuario, nombre: nombre.input.value, area: area.select.value }), listo);
  }

  function restablecerPin(u) {
    const pin = campoTexto("Nuevo PIN (opcional)", { maxlength: "64" }, AYUDA_PIN);
    formulario("Restablecer PIN", [
      el("p", { class: "texto-dialogo", text: u.nombre + " (" + u.usuario + "). El PIN anterior deja de funcionar "
        + "de inmediato en todas las copias del formulario." }), pin.nodo],
    "Restablecer", () => api("/api/admin/pin", { usuario: u.usuario, pin: pin.input.value }), (r) => {
      listo(r);
      if (r.pin) mostrarPin(u.usuario, r.pin);
    });
  }

  function cambiarEstado(u) {
    const cambiar = () => api("/api/admin/estado", { usuario: u.usuario, activo: !u.activo });
    if (!u.activo) {
      cambiar().then((r) => (r.ok ? listo(r) : alertas.replaceChildren(alerta(r.tipo || "error", r.mensaje))));
      return;
    }
    confirmar("Desactivar usuario", u.nombre + " (" + u.usuario + ") no podrá ingresar en ninguna copia del "
      + "formulario; si tiene la sesión abierta, se cerrará en su siguiente acción. Puede activarlo de nuevo cuando quiera.",
    "Desactivar", cambiar, true);
  }

  function cambiarRol(u) {
    confirmar(u.admin ? "Quitar rol de administrador" : "Dar rol de administrador",
      u.admin ? u.nombre + " (" + u.usuario + ") ya no podrá entrar a esta sección."
        : u.nombre + " (" + u.usuario + ") podrá crear, modificar y eliminar usuarios.",
      u.admin ? "Quitar" : "Dar rol", () => api("/api/admin/rol", { usuario: u.usuario, admin: !u.admin }), u.admin);
  }

  function eliminar(u) {
    confirmar("Eliminar usuario", "Se eliminará a " + u.nombre + " (" + u.usuario + ") del archivo de usuarios. "
      + "Si solo quiere bloquear el acceso por un tiempo, use \"Desactivar\".",
    "Eliminar", () => api("/api/admin/eliminar", { usuario: u.usuario }), true);
  }

  $("btn-nuevo").addEventListener("click", nuevo);
  buscar.addEventListener("input", pintar);
  $("btn-salir-admin").addEventListener("click", async () => {
    const r = await api("/api/admin/salir");
    window.location.href = r.redirigir || "/admin";
  });
  cargar();
})();

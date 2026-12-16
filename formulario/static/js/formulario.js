/* Formulario de registros: multiselect de conceptos, filas dinámicas y envío.
   Reglas de la versión anterior:
   - Cada concepto seleccionado crea una fila; al quitarlo se eliminan todas sus filas.
   - "Duplicar" inserta una fila nueva (valores por defecto) debajo de la fila.
   - "Eliminar" solo se habilita si el concepto tiene más de una fila.
   - Tras un envío exitoso se limpian las filas y la selección. */
(function () {
  "use strict";
  const { api, alerta, toast, dialogo, icono, el, formatoNumero, esperar } = window.APP;

  const datos = JSON.parse(document.getElementById("datos-formulario").textContent);
  const unidadDe = new Map(datos.conceptos.map((c) => [c.nombre, c.unidad]));
  const ENTERAS = new Set(["Cantidad", "Pesos"]);
  const ICONO_UNIDAD = { Cantidad: "dataset", Pesos: "payments", Porcentaje: "percent", Toneladas: "weight" };

  let seleccionados = [];   // conceptos en orden de selección
  let filas = [];           // {id, concepto, anio, mes, especificacion, ciudad, valor}
  let siguienteId = 1;

  const $ = (id) => document.getElementById(id);
  const ms = $("multiselect"), msInput = $("ms-input"), msValores = $("ms-valores"), msLista = $("ms-lista");
  const msLimpiar = $("ms-limpiar"), msFlecha = $("ms-flecha"), msControl = $("ms-control");
  const tabla = $("tabla-filas"), contFilas = $("filas"), btnEnviar = $("btn-enviar"), total = $("total-registros");
  const avisoConsulta = $("aviso-consulta");

  const alertasForm = el("div", { class: "alertas", id: "alertas-form", role: "status" });
  btnEnviar.before(alertasForm);

  const normal = (t) => t.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

  function filaNueva(concepto) {
    return {
      id: "f" + siguienteId++,
      concepto,
      anio: datos.anios[datos.anios.length - 1],
      mes: datos.mesDefecto,
      especificacion: datos.especificaciones[0],
      ciudad: datos.ciudades[0],
      valor: "0",
    };
  }

  /* ------------------------------------------------------------ multiselect */
  let activo = 0;

  function opcionesDisponibles() {
    const q = normal(msInput.value.trim());
    return datos.conceptos.map((c) => c.nombre)
      .filter((n) => !seleccionados.includes(n) && (!q || normal(n).includes(q)));
  }

  function pintarLista() {
    const ops = opcionesDisponibles();
    if (activo >= ops.length) activo = Math.max(0, ops.length - 1);
    msLista.replaceChildren(...(ops.length
      ? ops.map((n, i) => el("li", {
          role: "option", id: "ms-op-" + i, "aria-selected": "false", class: i === activo ? "activo" : "",
          text: n, onmousedown: (ev) => { ev.preventDefault(); seleccionar(n); },
          onmousemove: () => { if (activo !== i) { activo = i; pintarLista(); } },
        }))
      : [el("li", { class: "vacio", text: "No hay resultados" })]));
    msInput.setAttribute("aria-activedescendant", ops.length ? "ms-op-" + activo : "");
    const act = msLista.querySelector("li.activo");
    if (act) act.scrollIntoView({ block: "nearest" });
  }

  function abrir() {
    if (!msLista.classList.contains("oculto")) return;
    msLista.classList.remove("oculto");
    ms.classList.add("abierto");
    msInput.setAttribute("aria-expanded", "true");
    activo = 0;
    pintarLista();
  }

  function cerrar() {
    msLista.classList.add("oculto");
    ms.classList.remove("abierto");
    msInput.setAttribute("aria-expanded", "false");
  }

  function pintarChips() {
    msValores.querySelectorAll(".ms-chip").forEach((c) => c.remove());
    seleccionados.forEach((n) => {
      const chip = el("span", { class: "ms-chip", title: n },
        el("span", { text: n }),
        el("button", { type: "button", "aria-label": "Quitar " + n, tabindex: "-1",
          onmousedown: (ev) => { ev.preventDefault(); ev.stopPropagation(); quitar(n); } }, icono("close")));
      msValores.insertBefore(chip, msInput);
    });
    msInput.placeholder = seleccionados.length ? "" : "💡Por favor seleccione los conceptos...";
    msLimpiar.classList.toggle("oculto", seleccionados.length === 0);
  }

  function seleccionar(nombre) {
    if (seleccionados.includes(nombre)) return;
    seleccionados.push(nombre);
    msInput.value = "";
    sincronizarFilas();
    pintarChips();
    pintarLista();
  }

  function quitar(nombre) {
    seleccionados = seleccionados.filter((n) => n !== nombre);
    sincronizarFilas();
    pintarChips();
    if (!msLista.classList.contains("oculto")) pintarLista();
  }

  msControl.addEventListener("mousedown", (ev) => {
    if (ev.target.closest("#ms-limpiar")) return;
    if (ev.target !== msInput) ev.preventDefault();
    const estabaAbierta = !msLista.classList.contains("oculto");  // focus() la abre: se mira antes
    msInput.focus();
    if (ev.target.closest("#ms-flecha") && estabaAbierta) cerrar(); else abrir();
  });
  msLimpiar.addEventListener("mousedown", (ev) => {
    ev.preventDefault();
    seleccionados = [];
    sincronizarFilas();
    pintarChips();
    if (!msLista.classList.contains("oculto")) pintarLista();
  });
  msInput.addEventListener("focus", abrir);
  msInput.addEventListener("blur", () => setTimeout(cerrar, 100));
  msInput.addEventListener("input", () => { abrir(); activo = 0; pintarLista(); });
  msInput.addEventListener("keydown", (ev) => {
    const ops = opcionesDisponibles();
    const cerrada = msLista.classList.contains("oculto");
    if (ev.key === "ArrowDown") { ev.preventDefault(); if (cerrada) abrir(); else { activo = Math.min(activo + 1, ops.length - 1); pintarLista(); } }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); activo = Math.max(activo - 1, 0); pintarLista(); }
    else if (ev.key === "Enter") { ev.preventDefault(); if (!cerrada && ops[activo]) seleccionar(ops[activo]); }
    else if (ev.key === "Escape") { cerrar(); }
    else if (ev.key === "Backspace" && !msInput.value && seleccionados.length) { quitar(seleccionados[seleccionados.length - 1]); }
  });

  /* ------------------------------------------------------------ filas */
  function sincronizarFilas() {
    filas = filas.filter((f) => seleccionados.includes(f.concepto));
    const existentes = new Set(filas.map((f) => f.concepto));
    seleccionados.forEach((c) => { if (!existentes.has(c)) filas.push(filaNueva(c)); });
    pintarFilas();
  }

  function valorValido(texto, unidad) {
    const t = String(texto).trim();
    return ENTERAS.has(unidad) ? /^-?\d+$/.test(t) : /^-?\d+([.,]\d+)?$/.test(t);
  }

  function textoGuia(fila) {
    const unidad = unidadDe.get(fila.concepto);
    const t = String(fila.valor).trim().replace(",", ".");
    const v = valorValido(fila.valor, unidad) ? Number(t) : 0;
    switch (unidad) {
      case "Cantidad": return "Unidades: " + formatoNumero(v, 0);
      case "Pesos": return "Valor: $" + formatoNumero(v, 0);
      case "Porcentaje": return "Porcentaje: " + formatoNumero(v, 6) + "%";
      case "Toneladas": return "Toneladas: " + formatoNumero(v, 2);
      default: return "Unidad no reconocida";
    }
  }

  function selector(opciones, valor, etiqueta, alCambiar) {
    const s = el("select", { "aria-label": etiqueta, title: String(valor) });
    opciones.forEach((o) => s.append(el("option", { value: String(o), text: String(o) })));
    s.value = String(valor);
    s.addEventListener("change", () => { s.title = s.value; alCambiar(s.value); });
    return el("span", { class: "selector" }, s, icono("expand_more"));
  }

  function enfocar(id) {  // tras redibujar las filas, el foco vuelve a la fila correspondiente
    const b = contFilas.querySelector('[data-id="' + id + '"] .c-dup button');
    if (b) b.focus();
  }

  function pintarFilas() {
    contFilas.replaceChildren();
    filas.forEach((f, idx) => {
      const unidad = unidadDe.get(f.concepto);
      const guia = el("span", { class: "insignia", text: textoGuia(f) });
      const entrada = el("input", {
        type: "text", inputmode: ENTERAS.has(unidad) ? "numeric" : "decimal", "aria-label": "Valor " + f.concepto,
        value: f.valor, autocomplete: "off",
      });
      const paso = (delta) => {
        const actual = valorValido(entrada.value, unidad) ? Number(String(entrada.value).trim().replace(",", ".")) : 0;
        const nuevo = Math.round((actual + delta) * 1e6) / 1e6;
        entrada.value = ENTERAS.has(unidad) ? String(nuevo) : String(nuevo).replace(".", ",");
        entrada.dispatchEvent(new Event("input"));
      };
      const cajaNumero = el("span", { class: "numero" + (valorValido(f.valor, unidad) ? "" : " invalido") },
        icono(ICONO_UNIDAD[unidad] || "dataset"), entrada,
        el("button", { type: "button", class: "paso", "aria-label": "Restar 1", tabindex: "-1", text: "−", onclick: () => paso(-1) }),
        el("button", { type: "button", class: "paso", "aria-label": "Sumar 1", tabindex: "-1", text: "+", onclick: () => paso(1) }));
      entrada.addEventListener("input", () => {
        // Solo se descartan caracteres que nunca son válidos; "." y "," se conservan para
        // que un decimal en una unidad entera se marque como error en vez de alterarse (12.5 ≠ 125).
        const limpio = entrada.value.replace(/[^\d,.-]/g, "");
        if (limpio !== entrada.value) entrada.value = limpio;
        f.valor = entrada.value;
        const ok = valorValido(f.valor, unidad);
        cajaNumero.classList.toggle("invalido", !ok);
        entrada.title = ok ? "" : (ENTERAS.has(unidad) ? "Solo números enteros, sin puntos de miles" : "Número válido, ej: 12,5");
        guia.textContent = textoGuia(f);
        if (alertasForm.firstChild && !erroresLocales().length) alertasForm.replaceChildren();  // ya se corrigió
      });

      const delMismo = filas.filter((x) => x.concepto === f.concepto).length;
      const puedeEliminar = delMismo > 1;

      const btnDup = el("button", { type: "button", class: "boton boton-icono", "aria-label": "Duplicar" }, icono("control_point_duplicate"));
      btnDup.addEventListener("click", () => { const n = filaNueva(f.concepto); filas.splice(idx + 1, 0, n); pintarFilas(); enfocar(n.id); });
      const btnDel = el("button", { type: "button", class: "boton boton-icono", "aria-label": "Eliminar", disabled: !puedeEliminar }, icono("delete"));
      btnDel.addEventListener("click", () => {
        if (!puedeEliminar) return;
        filas = filas.filter((x) => x.id !== f.id);
        pintarFilas();
        const vecina = filas[Math.min(idx, filas.length - 1)];
        if (vecina) enfocar(vecina.id);
      });

      contFilas.append(el("div", { class: "fila", role: "row", "data-id": f.id },
        el("span", { class: "c-concepto", role: "cell" }, el("span", { class: "insignia", title: f.concepto, text: f.concepto })),
        el("span", { class: "c-anio", role: "cell" }, selector(datos.anios, f.anio, "Año", (v) => { f.anio = Number(v); })),
        el("span", { class: "c-mes", role: "cell" }, selector(datos.meses, f.mes, "Mes", (v) => { f.mes = v; })),
        el("span", { class: "c-esp", role: "cell" }, selector(datos.especificaciones, f.especificacion, "Especificación", (v) => { f.especificacion = v; })),
        el("span", { class: "c-ciudad", role: "cell" }, selector(datos.ciudades, f.ciudad, "Ciudad", (v) => { f.ciudad = v; })),
        el("span", { class: "c-valor", role: "cell" }, cajaNumero),
        el("span", { class: "c-guia", role: "cell" }, guia),
        el("span", { class: "c-dup", role: "cell" }, el("span", { "data-ayuda": "Duplicar" }, btnDup)),
        el("span", { class: "c-del", role: "cell" }, el("span", {
          "data-ayuda": puedeEliminar ? "Eliminar" : "Para eliminar este concepto, deselecciónelo desde el multiselect" }, btnDel)),
      ));
    });

    const hay = seleccionados.length > 0;
    tabla.classList.toggle("oculto", !hay);
    btnEnviar.classList.toggle("oculto", !hay);
    if (avisoConsulta) avisoConsulta.classList.toggle("oculto", !hay);
    total.textContent = String(filas.length);
    alertasForm.replaceChildren();
  }

  /* ------------------------------------------------------------ envío */
  function filasParaEnviar() {
    return filas.map((f) => ({ concepto: f.concepto, anio: f.anio, mes: f.mes, especificacion: f.especificacion,
      ciudad: f.ciudad, valor: String(f.valor).trim() }));
  }

  function erroresLocales() {
    const errores = [];
    filas.forEach((f, i) => {
      const unidad = unidadDe.get(f.concepto);
      if (!valorValido(f.valor, unidad)) {
        errores.push("Fila " + (i + 1) + " (" + f.concepto + "): " +
          (ENTERAS.has(unidad) ? "solo números enteros, sin puntos ni comas de miles (ej: 1500000)."
            : "ingrese un número válido (ej: 12,5)."));
      }
    });
    return errores;
  }

  function listaErrores(r) {
    return (r.errores || []).map((e) => (e.fila ? "Fila " + e.fila + ": " : "") + e.mensaje);
  }

  btnEnviar.addEventListener("click", () => {
    if (datos.soloConsulta) return;
    const errores = erroresLocales();
    if (errores.length) {
      alertasForm.replaceChildren(alerta("error", "Revise los valores antes de enviar:", { lista: errores }));
      const primero = contFilas.querySelector(".numero.invalido input");
      if (primero) primero.focus();
      return;
    }
    alertasForm.replaceChildren();
    abrirDialogoEnvio();
  });

  function abrirDialogoEnvio() {
    const d = dialogo("¿Está seguro(a) de enviar los registros?");
    const avisos = el("div", { class: "alertas" });
    // Se habilita cuando termina la validación: así se ven los avisos de duplicados antes de enviar.
    const btn = el("button", { type: "button", class: "boton", text: "Enviar registros", disabled: true });
    d.cuerpo.append(avisos, btn);

    const cantidad = filas.length;
    api("/api/validar", { filas: filasParaEnviar() }).then((r) => {
      if (!document.body.contains(avisos)) return;
      btn.disabled = false;
      btn.focus();
      if (r.ok && r.advertencias && r.advertencias.length) {
        avisos.replaceChildren(alerta("warning", "Atención:", { lista: r.advertencias }));
      } else if (!r.ok) {
        avisos.replaceChildren(alerta("error", r.mensaje, { lista: listaErrores(r) }));
      }
    });

    btn.addEventListener("click", async () => {
      d.bloquear(true);
      const barra = el("div");
      const progreso = el("div", { class: "progreso", role: "progressbar", "aria-label": "Guardando" }, barra);
      d.cuerpo.replaceChildren(el("div", { class: "spinner" }, icono("progress_activity"), el("span", { text: "Enviando registros..." })), progreso);
      let pct = 0;
      const temporizador = setInterval(() => { pct = Math.min(pct + 5, 85); barra.style.width = pct + "%"; }, 800);

      const r = await api("/api/enviar", { filas: filasParaEnviar() });
      clearInterval(temporizador);
      barra.style.width = "100%";
      await esperar(200);

      if (r.ok) {
        d.cuerpo.replaceChildren();
        toast("Registros enviados y guardados con éxito", "folder_check");
        d.cuerpo.append(alerta("success", r.mensaje || ("Se enviaron " + cantidad + " registro(s)")));
        const hayAdvertencias = r.advertencias && r.advertencias.length;
        if (hayAdvertencias) d.cuerpo.append(alerta("warning", "Revise en Excel:", { lista: r.advertencias }));
        seleccionados = [];
        filas = [];
        await esperar(400);
        pintarChips();
        sincronizarFilas();
        d.bloquear(false);
        if (hayAdvertencias) {  // queda abierto hasta que el usuario lo cierre (las advertencias no se pierden)
          const entendido = el("button", { type: "button", class: "boton", text: "Entendido", onclick: () => d.cerrar() });
          d.cuerpo.append(entendido);
          entendido.focus();
        } else {
          d.cerrar();
        }
      } else {
        d.bloquear(false);
        const reintentar = el("button", { type: "button", class: "boton", text: "Enviar registros" });
        reintentar.addEventListener("click", () => { d.cerrar(); abrirDialogoEnvio(); });
        d.cuerpo.replaceChildren(alerta("error", r.mensaje || "No se pudo guardar.", { lista: listaErrores(r) }), reintentar);
        if (r.redirigir) setTimeout(() => { window.location.href = r.redirigir; }, 1500);
      }
    });
  }

  /* ------------------------------------------------------------ cerrar sesión */
  $("btn-cerrar-sesion").addEventListener("click", () => {
    const d = dialogo("¿Está seguro(a) de cerrar sesión?");
    const btn = el("button", { type: "button", class: "boton" }, icono("logout"), el("span", { text: "Confirmar Cerrar Sesión" }));
    btn.addEventListener("click", async () => {
      const r = await api("/api/logout");
      window.location.href = r.redirigir || "/login";
    });
    d.cuerpo.append(btn);
  });

  pintarChips();
  pintarFilas();
})();

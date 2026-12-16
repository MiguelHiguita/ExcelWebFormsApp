/* Inicio de sesión: mismas reglas y mensajes que la versión anterior. */
(function () {
  "use strict";
  const { api, alerta, esperar, icono } = window.APP;
  const form = document.getElementById("form-login");
  const usuario = document.getElementById("usuario");
  const pin = document.getElementById("pin");
  const alertas = document.getElementById("alertas-login");
  const verPin = document.getElementById("ver-pin");
  let enviando = false;

  verPin.addEventListener("click", () => {
    const visible = pin.type === "text";
    pin.type = visible ? "password" : "text";
    verPin.replaceChildren(icono(visible ? "visibility" : "visibility_off"));
    verPin.setAttribute("aria-label", visible ? "Mostrar PIN" : "Ocultar PIN");
  });

  function mostrar(tipo, mensaje, iconoNombre) {
    alertas.replaceChildren(alerta(tipo, mensaje, { icono: iconoNombre }));
  }

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (enviando) return;
    if (!usuario.value.trim() || !pin.value) {
      mostrar("warning", "Campos obligatorios");
      return;
    }
    enviando = true;
    const r = await api("/api/login", { usuario: usuario.value, pin: pin.value });
    if (r.ok) {
      mostrar("success", r.mensaje, "how_to_reg");
      await esperar(1000);
      window.location.href = r.redirigir;
      return;
    }
    mostrar(r.tipo || "error", r.mensaje || "Usuario o contraseña incorrectos");
    enviando = false;
  });
})();

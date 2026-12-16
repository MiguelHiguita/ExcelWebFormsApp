"""Aplicación web (Flask): páginas, API JSON y seguridad de sesión."""
from __future__ import annotations

import logging
import secrets
import time
from datetime import date, timedelta
from functools import wraps

from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from markupsafe import Markup, escape
from werkzeug.exceptions import HTTPException

from . import __version__
from .config import Config
from .excel.escritura import EscritorExcel
from .excel.libro import ErrorLibro
from .iconos import ICONOS, VIEWBOX
from .parametros import MESES, RepositorioParametros, anios_disponibles
from .seguridad import ErrorUsuarios, LimitadorIntentos, RepositorioUsuarios, generar_pin, huella, verificar_pin
from .servicio import validar_filas

log = logging.getLogger(__name__)
ADMIN_MINUTOS = 15  # la sección de administración se cierra tras este tiempo sin uso


def advertencias_porcentaje(registros) -> list[str]:
    """Aviso si un porcentaje parece escrito como fracción (0,85 en vez de 85): se guardaría 0,85 %."""
    pequenos = [r for r in registros if r.unidad == "Porcentaje" and 0 < abs(r.valor) < 0.01]
    if not pequenos:
        return []
    escrito = f"{round(pequenos[0].valor * 100, 10):g}".replace(".", ",")
    sugerido = f"{round(pequenos[0].valor * 10000, 8):g}".replace(".", ",")
    return [f"{len(pequenos)} porcentaje(s) menor(es) a 1 (p. ej. {escrito} se guarda como {escrito} %). "
            f"Si quiso decir {sugerido} %, escriba {sugerido}."]


def crear_app(cfg: Config) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=cfg.clave_sesion,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_NAME="formulario_session",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=cfg.sesion_horas),
        JSON_AS_ASCII=False,
        MAX_CONTENT_LENGTH=1024 * 1024,
        SEND_FILE_MAX_AGE_DEFAULT=0,
        # solo se atiende por 127.0.0.1/localhost (evita que una página externa use el formulario con "DNS rebinding")
        TRUSTED_HOSTS=["127.0.0.1", "localhost"] if cfg.host in ("127.0.0.1", "localhost") else None,
    )
    app.json.ensure_ascii = False

    def ico(nombre: str, clase: str = "") -> Markup:
        return Markup(f'<svg class="ico {escape(clase)}" aria-hidden="true" focusable="false">'
                      f'<use href="#i-{escape(nombre)}"></use></svg>')

    app.jinja_env.globals.update(ico=ico, ICONOS=ICONOS, VIEWBOX=VIEWBOX)

    usuarios = RepositorioUsuarios(cfg.archivo_usuarios)  # archivo único compartido; se relee si cambia
    limitador = LimitadorIntentos(cfg.intentos_maximos, cfg.bloqueo_minutos * 60)
    parametros = RepositorioParametros(cfg)
    escritor = EscritorExcel(cfg.ruta_excel, cfg.motor_excel, cfg.carpeta_respaldos,
                             cfg.espera_bloqueo_seg, cfg.clave_hoja, cfg.proteccion_hoja)
    app.extensions["app"] = {"cfg": cfg, "escritor": escritor, "parametros": parametros, "usuarios": usuarios}
    instancia = secrets.token_hex(8)  # cambia en cada arranque: invalida sesiones de ejecuciones anteriores
    admin_sesiones: dict[str, tuple[str, str, float]] = {}  # token -> (usuario, huella, vence); solo en memoria

    # ------------------------------------------------------------------ utilidades
    def cuerpo_json() -> dict:
        datos = request.get_json(silent=True)
        return datos if isinstance(datos, dict) else {}

    def area_no_configurada(u) -> str:
        return f'El área "{u.area}" no está configurada en este formulario. Contacte al administrador.'

    def usuario_actual():
        if session.get("instancia") != instancia:
            return None
        u = usuarios.buscar(session.get("usuario", ""))
        return u if u and u.activo and session.get("huella") == huella(u) else None

    def admin_actual():
        datos = admin_sesiones.get(session.get("admin", ""))
        if datos is None or time.time() > datos[2]:
            return None
        u = usuarios.buscar(datos[0])
        return u if u and u.activo and u.admin and huella(u) == datos[1] else None

    def requiere_admin_api(f):
        @wraps(f)
        def envoltura(*a, **k):
            u = admin_actual()
            if u is None:
                return jsonify(ok=False, tipo="error", mensaje="La sesión de administración expiró. Ingrese de nuevo.",
                               redirigir=url_for("admin")), 401
            admin_sesiones[session["admin"]] = (u.usuario, huella(u), time.time() + ADMIN_MINUTOS * 60)
            try:
                return f(u, cuerpo_json(), *a, **k)
            except ErrorUsuarios as e:
                return jsonify(ok=False, tipo="error", mensaje=str(e)), 409
        return envoltura

    def token_csrf() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def requiere_sesion_api(f):
        @wraps(f)
        def envoltura(*a, **k):
            if usuario_actual() is None:
                return jsonify(ok=False, tipo="error", mensaje="La sesión expiró. Inicie sesión de nuevo.",
                               redirigir=url_for("login")), 401
            return f(*a, **k)
        return envoltura

    @app.before_request
    def verificar_csrf():
        if request.method == "POST":
            enviado = request.headers.get("X-CSRF-Token", "")
            if not enviado or not secrets.compare_digest(enviado.encode(), session.get("csrf", "").encode()):
                return jsonify(ok=False, tipo="error",
                               mensaje="La página expiró. Recárguela e intente de nuevo."), 403

    @app.after_request
    def cabeceras_seguridad(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "font-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if request.path.startswith("/api/") or resp.mimetype == "text/html":
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.context_processor
    def contexto():
        return {"csrf_token": token_csrf(), "version": __version__}

    # ------------------------------------------------------------------ páginas
    @app.get("/")
    def inicio():
        return redirect(url_for("formulario" if usuario_actual() else "login"))

    @app.get("/login")
    def login():
        if usuario_actual():
            return redirect(url_for("formulario"))
        return render_template("login.html")

    @app.get("/formulario")
    def formulario():
        u = usuario_actual()
        if u is None:
            return redirect(url_for("login"))
        area = cfg.areas.get(u.area)
        if area is None:  # p. ej. usuario creado desde otra copia con otra configuración
            session.clear()
            return render_template("error.html", mensaje=area_no_configurada(u)), 403
        try:
            p = parametros.obtener(area.nombre)
        except (ErrorLibro, OSError) as e:
            log.exception("No se pudieron leer los parámetros")
            return render_template("error.html", mensaje=str(e)), 503
        hoy = date.today()
        datos = {
            "conceptos": [{"nombre": c.nuevo, "unidad": c.unidad} for c in p.conceptos],
            "especificaciones": p.especificaciones,
            "ciudades": p.ciudades,
            "anios": anios_disponibles(hoy.year),
            "meses": MESES,
            "mesDefecto": MESES[hoy.month - 1],  # mismo valor por defecto que la versión anterior (mes actual)
            "soloConsulta": area.solo_consulta,
        }
        return render_template("formulario.html", usuario=u, area=area, datos=datos)

    @app.get("/salud")
    def salud():
        return jsonify(ok=True, app="formulario-app", version=__version__)

    # ------------------------------------------------------------------ API
    @app.post("/api/login")
    def api_login():
        cuerpo = cuerpo_json()
        usuario = str(cuerpo.get("usuario", "")).strip().lower()  # los usuarios se guardan en minúsculas
        pin = str(cuerpo.get("pin", ""))
        if not usuario or not pin:
            return jsonify(ok=False, tipo="warning", mensaje="Campos obligatorios")
        espera = limitador.segundos_bloqueo(usuario)
        if espera:
            minutos = max(1, round(espera / 60))
            return jsonify(ok=False, tipo="error",
                           mensaje=f"Demasiados intentos fallidos. Intente de nuevo en {minutos} minuto(s).")
        try:
            u = usuarios.obtener(forzar=True).get(usuario)
        except ErrorUsuarios as e:
            log.error("Inicio de sesión imposible: %s", e)
            return jsonify(ok=False, tipo="error", mensaje=str(e))
        if u is None or not u.activo or not verificar_pin(pin, u.pin_hash):
            limitador.registrar_fallo(usuario)
            log.info("Inicio de sesión fallido para '%s'", usuario)
            return jsonify(ok=False, tipo="error", mensaje="Usuario o contraseña incorrectos")
        limitador.registrar_exito(usuario)
        if u.area not in cfg.areas:
            log.warning("Inicio de sesión de '%s' rechazado: área '%s' no configurada", u.usuario, u.area)
            return jsonify(ok=False, tipo="error", mensaje=area_no_configurada(u))
        csrf = session.get("csrf")
        session.clear()
        session.permanent = True
        session["usuario"] = u.usuario
        session["huella"] = huella(u)
        session["instancia"] = instancia
        session["csrf"] = csrf or secrets.token_urlsafe(32)
        log.info("Inicio de sesión: %s (%s)", u.usuario, u.area)
        return jsonify(ok=True, nombre=u.nombre, mensaje=f"Bienvenido(a) {u.nombre}. Inicio de sesión completo",
                       redirigir=url_for("formulario"))

    @app.post("/api/logout")
    def api_logout():
        session.clear()
        return jsonify(ok=True, redirigir=url_for("login"))

    def _preparar():
        u = usuario_actual()
        area = cfg.areas.get(u.area)
        if area is None:
            return None, None, (jsonify(ok=False, tipo="error", mensaje=area_no_configurada(u)), 403)
        if area.solo_consulta:
            return None, None, (jsonify(ok=False, tipo="error",
                                        mensaje="Perfil de solo consulta: no puede enviar registros."), 403)
        cuerpo = cuerpo_json()
        p = parametros.obtener(area.nombre)
        registros, errores = validar_filas(cuerpo.get("filas"), p)
        if errores:
            return None, None, (jsonify(ok=False, tipo="error", mensaje="Revise los datos del formulario.",
                                        errores=[{"fila": e.fila, "mensaje": e.mensaje} for e in errores]), 400)
        return area, registros, None

    @app.post("/api/validar")
    @requiere_sesion_api
    def api_validar():
        try:
            area, registros, error = _preparar()
            if error:
                return error
            plan = escritor.previsualizar(area.hoja, registros)
        except ErrorLibro as e:
            return jsonify(ok=False, tipo="error", mensaje=str(e)), 409
        except OSError as e:
            log.warning("No se pudo leer el libro al validar: %s", e)
            return jsonify(ok=False, tipo="error", mensaje="No se pudo acceder al archivo de Excel (verifique la "
                                                          "conexión a la red o VPN). Intente de nuevo."), 503
        advertencias = []
        if plan.duplicados_libro:
            advertencias.append(f"{len(plan.duplicados_libro)} registro(s) ya existen en el archivo para el mismo "
                                "año, mes, concepto, especificación y ciudad.")
        if plan.duplicados_lote:
            advertencias.append(f"{len(plan.duplicados_lote)} registro(s) están repetidos en este envío.")
        advertencias += advertencias_porcentaje(registros)
        return jsonify(ok=True, advertencias=advertencias, total=len(registros))

    @app.post("/api/enviar")
    @requiere_sesion_api
    def api_enviar():
        u = usuario_actual()
        try:
            area, registros, error = _preparar()
            if error:
                return error
            resultado = escritor.guardar(area.hoja, registros, u.usuario)
        except ErrorLibro as e:
            log.warning("Guardado rechazado (%s): %s", u.usuario, e)
            return jsonify(ok=False, tipo="error", mensaje=str(e)), 409
        except OSError as e:  # antes de guardar (bloqueo/lectura en la red): no se escribió nada
            log.warning("Guardado imposible (%s): %s", u.usuario, e)
            return jsonify(ok=False, tipo="error", mensaje="No se pudo acceder al archivo de Excel (verifique la "
                                                          "conexión a la red o VPN). No se guardó nada."), 503
        except Exception:  # noqa: BLE001 - nunca informar éxito si algo falló
            log.exception("Error inesperado al guardar (%s)", u.usuario)
            return jsonify(ok=False, tipo="error",
                           mensaje="Ocurrió un error inesperado y no se confirmó el guardado. Revise el log."), 500
        return jsonify(ok=True, total=len(registros), mensaje=f"Se enviaron {len(registros)} registro(s)",
                       filas=[resultado.fila_inicial, resultado.fila_final], advertencias=resultado.advertencias)

    # ------------------------------------------------------------------ administración de usuarios
    @app.get("/admin")
    def admin():
        u = admin_actual()
        if u is None:
            return render_template("admin_login.html")
        datos = {"areas": list(cfg.areas), "yo": u.usuario}
        return render_template("admin.html", admin=u, datos=datos, archivo=str(cfg.archivo_usuarios))

    @app.post("/api/admin/login")
    def api_admin_login():
        cuerpo = cuerpo_json()
        usuario = str(cuerpo.get("usuario", "")).strip().lower()  # los usuarios se guardan en minúsculas
        pin = str(cuerpo.get("pin", ""))
        if not usuario or not pin:
            return jsonify(ok=False, tipo="warning", mensaje="Campos obligatorios")
        clave = usuario  # mismo contador de intentos que el inicio de sesión del formulario
        espera = limitador.segundos_bloqueo(clave)
        if espera:
            minutos = max(1, round(espera / 60))
            return jsonify(ok=False, tipo="error",
                           mensaje=f"Demasiados intentos fallidos. Intente de nuevo en {minutos} minuto(s).")
        try:
            u = usuarios.obtener(forzar=True).get(usuario)
        except ErrorUsuarios as e:
            return jsonify(ok=False, tipo="error", mensaje=str(e))
        pin_correcto = u is not None and u.activo and verificar_pin(pin, u.pin_hash)
        if not pin_correcto or not u.admin:
            if not pin_correcto:
                limitador.registrar_fallo(clave)
            log.warning("Ingreso a administración fallido para '%s'", usuario)
            return jsonify(ok=False, tipo="error",
                           mensaje="Usuario o PIN incorrectos, o el usuario no es administrador")
        limitador.registrar_exito(clave)
        ahora = time.time()
        for token, (_, _, vence) in list(admin_sesiones.items()):
            if vence < ahora:
                admin_sesiones.pop(token, None)
        token = secrets.token_urlsafe(32)
        admin_sesiones[token] = (u.usuario, huella(u), ahora + ADMIN_MINUTOS * 60)
        session["admin"] = token
        log.info("Ingreso a administración: %s", u.usuario)
        return jsonify(ok=True, mensaje=f"Bienvenido(a) {u.nombre}", redirigir=url_for("admin"))

    @app.post("/api/admin/salir")
    def api_admin_salir():
        admin_sesiones.pop(session.pop("admin", ""), None)
        return jsonify(ok=True, redirigir=url_for("admin"))

    def _area(cuerpo) -> str:
        area = str(cuerpo.get("area", "")).strip()
        if area not in cfg.areas:
            raise ErrorUsuarios("Seleccione un área válida.")
        return area

    @app.post("/api/admin/usuarios")
    @requiere_admin_api
    def api_admin_usuarios(_admin, _cuerpo):
        lista = sorted(usuarios.obtener(forzar=True).values(), key=lambda x: (x.area, x.nombre.lower()))
        return jsonify(ok=True, usuarios=[{"usuario": x.usuario, "nombre": x.nombre, "area": x.area,
                                           "activo": x.activo, "admin": x.admin} for x in lista])

    @app.post("/api/admin/crear")
    @requiere_admin_api
    def api_admin_crear(adm, cuerpo):
        pin = str(cuerpo.get("pin", ""))
        generado = generar_pin() if not pin else None
        nuevo = usuarios.crear(adm.usuario, cuerpo.get("usuario", ""), cuerpo.get("nombre", ""), _area(cuerpo),
                               cuerpo.get("admin") is True, pin or generado)
        respuesta = {"ok": True, "usuario": nuevo.usuario, "mensaje": f'Usuario "{nuevo.usuario}" creado.'}
        if generado:
            respuesta["pin"] = generado
        return jsonify(respuesta)

    @app.post("/api/admin/editar")
    @requiere_admin_api
    def api_admin_editar(adm, cuerpo):
        usuario = str(cuerpo.get("usuario", ""))
        usuarios.editar(adm.usuario, usuario, cuerpo.get("nombre", ""), _area(cuerpo))
        return jsonify(ok=True, mensaje=f'Usuario "{usuario}" actualizado.')

    @app.post("/api/admin/pin")
    @requiere_admin_api
    def api_admin_pin(adm, cuerpo):
        usuario = str(cuerpo.get("usuario", ""))
        pin = str(cuerpo.get("pin", ""))
        generado = generar_pin() if not pin else None
        usuarios.cambiar_pin(adm.usuario, usuario, pin or generado)
        if usuario == adm.usuario:  # su propio PIN: la sesión sigue válida con la nueva credencial
            nuevo = usuarios.buscar(usuario)
            if nuevo is not None:
                admin_sesiones[session["admin"]] = (nuevo.usuario, huella(nuevo), time.time() + ADMIN_MINUTOS * 60)
                if session.get("usuario") == usuario:
                    session["huella"] = huella(nuevo)
        respuesta = {"ok": True, "usuario": usuario, "mensaje": f'PIN de "{usuario}" restablecido.'}
        if generado:
            respuesta["pin"] = generado
        return jsonify(respuesta)

    @app.post("/api/admin/estado")
    @requiere_admin_api
    def api_admin_estado(adm, cuerpo):
        usuario, activo = str(cuerpo.get("usuario", "")), cuerpo.get("activo") is True
        usuarios.cambiar_estado(adm.usuario, usuario, activo)
        return jsonify(ok=True, mensaje=f'Usuario "{usuario}" {"activado" if activo else "desactivado"}.')

    @app.post("/api/admin/rol")
    @requiere_admin_api
    def api_admin_rol(adm, cuerpo):
        usuario, es_admin = str(cuerpo.get("usuario", "")), cuerpo.get("admin") is True
        usuarios.cambiar_admin(adm.usuario, usuario, es_admin)
        return jsonify(ok=True, mensaje=f'"{usuario}" {"ahora es" if es_admin else "ya no es"} administrador.')

    @app.post("/api/admin/eliminar")
    @requiere_admin_api
    def api_admin_eliminar(adm, cuerpo):
        usuario = str(cuerpo.get("usuario", ""))
        usuarios.eliminar(adm.usuario, usuario)
        return jsonify(ok=True, mensaje=f'Usuario "{usuario}" eliminado.')

    @app.errorhandler(HTTPException)
    def error_http(e):
        if request.path.startswith("/api/"):  # la página espera JSON (p. ej. 405 o 413)
            return jsonify(ok=False, tipo="error", mensaje=f"Solicitud no válida ({e.code})."), e.code
        return e

    @app.errorhandler(404)
    def no_encontrado(_e):
        if request.path.startswith("/api/"):
            return jsonify(ok=False, mensaje="No encontrado"), 404
        return redirect(url_for("inicio"))

    @app.errorhandler(500)
    def error_interno(_e):
        log.exception("Error interno")
        if request.path.startswith("/api/"):
            return jsonify(ok=False, tipo="error", mensaje="Error interno. Revise el log."), 500
        return render_template("error.html", mensaje="Error interno. Revise el log."), 500

    return app

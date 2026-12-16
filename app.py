"""Formulario Informe Mensual - punto de entrada.

Uso:  python app.py
Inicia el servidor local, muestra la URL y abre el navegador.
Para detenerlo: cerrar esta ventana o presionar Ctrl+C.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("Se requiere Python 3.10 o superior. Versión actual: " + sys.version.split()[0])

try:
    from waitress import serve

    from formulario import __version__
    from formulario.config import ErrorConfiguracion, cargar_config
    from formulario.web import crear_app
except ImportError as e:
    sys.exit(f"Falta una dependencia ({e.name}). Abra el formulario con iniciar.pyw o su .exe (instala lo necesario).")


def configurar_logs(carpeta) -> None:
    # Un archivo por PC y usuario: en la carpeta compartida varios PCs escriben a la vez y, en Windows, rotar un
    # archivo que otro PC tiene abierto falla (se perderían los registros).
    equipo = f"{os.environ.get('COMPUTERNAME') or socket.gethostname()}_{os.environ.get('USERNAME', '')}".strip("_")
    nombre = f"formulario_{re.sub(r'[^A-Za-z0-9._-]', '_', equipo)}.log"
    formato = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    try:
        carpeta.mkdir(parents=True, exist_ok=True)
        archivo = RotatingFileHandler(carpeta / nombre, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    except OSError:  # carpeta sin permiso de escritura o no disponible: log local del usuario
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "FormularioApp"
        local.mkdir(parents=True, exist_ok=True)
        archivo = RotatingFileHandler(local / nombre, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    archivo.setFormatter(formato)
    consola = logging.StreamHandler(sys.stdout)
    consola.setFormatter(formato)
    consola.setLevel(logging.WARNING)
    raiz = logging.getLogger()
    raiz.setLevel(logging.INFO)
    raiz.handlers[:] = [archivo, consola]
    logging.getLogger("waitress").setLevel(logging.WARNING)
    logging.getLogger("waitress.queue").setLevel(logging.ERROR)  # "Task queue depth": aviso normal al cargar la página


def existe(ruta) -> bool:
    """exists() que no se cae si la red o los permisos fallan (se trata como 'no encontrado')."""
    try:
        return ruta.exists()
    except OSError:
        return False


def puerto_ocupado(host: str, puerto: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, puerto)) == 0


def es_esta_app(url: str) -> bool:
    try:
        # sin proxy: con un proxy corporativo, 127.0.0.1 podría enviarse al proxy y no responder
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url + "/salud", timeout=2) as r:
            return json.loads(r.read().decode()).get("app") == "formulario-app"
    except Exception:  # noqa: BLE001
        return False


def abrir_cuando_este_lista(url: str) -> None:
    for _ in range(50):
        if es_esta_app(url):
            webbrowser.open(url)
            return
        time.sleep(0.2)


class ControlApagado:
    """Apagado seguro del servidor cuando lo inicia el lanzador (iniciar.pyw / .exe).

    - /__apagar (con token): lo pide el lanzador.
    - /__latido: lo envía cada página abierta (comun.js). Si se cierran todas (se cerró el navegador)
      o dejan de responder, el servidor se apaga solo.
    Nunca se apaga con una petición en curso (p. ej. un guardado en Excel).
    """

    GRACIA_CIERRE = 15           # s tras cerrar la última página (recargar o pasar del login al formulario)
    ESPERA_PRIMERA_PAGINA = 120  # s para que el navegador abra la primera página
    SIN_LATIDO = 180             # s sin latidos de una página (navegador cerrado a la fuerza)
    CONGELADA = 8 * 3600         # s de espera para una pestaña suspendida por el navegador
    MAX_PAGINAS = 200

    def __init__(self, app, token: str) -> None:
        self.app = app
        self.token = token.encode()
        self.activas = 0
        self.apagando = False
        self.candado = threading.Lock()
        self.paginas: dict[str, tuple[float, bool]] = {}  # id -> (último latido, congelada)
        self.hubo_paginas = False
        self.ultima_senal = time.monotonic()
        if token:  # solo con el lanzador; con "python app.py" se detiene con Ctrl+C
            threading.Thread(target=self._vigilar, daemon=True).start()

    def __call__(self, environ, start_response):
        ruta = environ.get("PATH_INFO")
        if ruta == "/__latido":
            self._latido(environ.get("QUERY_STRING", ""))
            start_response("204 No Content", [("Cache-Control", "no-store")])
            return [b""]
        if ruta == "/__apagar" and environ.get("REQUEST_METHOD") == "POST":
            enviado = environ.get("HTTP_X_TOKEN", "").encode("latin-1", "replace")
            if not self.token or not secrets.compare_digest(enviado, self.token):
                start_response("403 Forbidden", [("Content-Type", "text/plain")])
                return [b"403"]
            threading.Thread(target=self._apagar, daemon=True).start()
            start_response("202 Accepted", [("Content-Type", "text/plain")])
            return [b"ok"]
        with self.candado:
            if self.apagando:
                start_response("503 Service Unavailable", [("Content-Type", "text/plain; charset=utf-8")])
                return ["El formulario se está cerrando. Vuelva a abrirlo en unos segundos.".encode()]
            self.activas += 1
            self.ultima_senal = time.monotonic()
        try:
            return self.app(environ, start_response)
        finally:
            with self.candado:
                self.activas -= 1
                self.ultima_senal = time.monotonic()

    def _latido(self, consulta: str) -> None:
        datos = urllib.parse.parse_qs(consulta)
        pagina = datos.get("id", [""])[0][:64]
        evento = datos.get("evento", ["vivo"])[0]
        if not pagina:
            return
        ahora = time.monotonic()
        with self.candado:
            self.ultima_senal = ahora
            if evento == "cerrar":
                self.paginas.pop(pagina, None)
            elif pagina in self.paginas or len(self.paginas) < self.MAX_PAGINAS:
                self.paginas[pagina] = (ahora, evento == "congelar")
                self.hubo_paginas = True

    def _vigilar(self) -> None:
        anterior = time.monotonic()
        while True:
            time.sleep(2)
            ahora = time.monotonic()
            with self.candado:
                if ahora - anterior > 30:  # el PC estuvo suspendido: nuevo plazo para las páginas
                    self.paginas = {p: (ahora, c) for p, (_, c) in self.paginas.items()}
                    self.ultima_senal = ahora
                anterior = ahora
                for pagina, (visto, congelada) in list(self.paginas.items()):
                    if ahora - visto > (self.CONGELADA if congelada else self.SIN_LATIDO):
                        del self.paginas[pagina]
                espera = self.GRACIA_CIERRE if self.hubo_paginas else self.ESPERA_PRIMERA_PAGINA
                if not self.activas and not self.paginas and ahora - self.ultima_senal > espera:
                    self.apagando = True
                    break
        self._salir("se cerró el navegador")

    def _apagar(self) -> None:
        while True:
            with self.candado:
                if self.activas == 0:
                    self.apagando = True
                    break
            time.sleep(0.2)
        time.sleep(0.5)  # deja salir la respuesta 202
        self._salir("solicitado por el lanzador")

    @staticmethod
    def _salir(motivo: str) -> None:
        logging.getLogger(__name__).info("Servidor detenido (%s)", motivo)
        logging.shutdown()
        os._exit(0)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        cfg = cargar_config()
    except ErrorConfiguracion as e:
        sys.exit(f"ERROR DE CONFIGURACIÓN: {e}")
    if os.environ.get("FORMULARIO_PUERTO"):  # puerto libre elegido por el lanzador
        cfg = replace(cfg, puerto=int(os.environ["FORMULARIO_PUERTO"]))
    configurar_logs(cfg.carpeta_logs)

    host_url = "127.0.0.1" if cfg.host in ("0.0.0.0", "") else cfg.host
    url = f"http://{host_url}:{cfg.puerto}"

    if puerto_ocupado(host_url, cfg.puerto):
        if es_esta_app(url):
            print(f"La aplicación ya está en ejecución: {url}")
            if cfg.abrir_navegador:
                webbrowser.open(url)
            return
        sys.exit(f"El puerto {cfg.puerto} está ocupado por otro programa. Cambie [servidor] puerto en config/config.ini.")

    try:
        app = crear_app(cfg)
    except FileNotFoundError as e:
        sys.exit(f"ERROR: {e}. Ejecute: python herramientas/gestionar_usuarios.py")

    if cfg.motor_excel != "xlwings":
        print("ADVERTENCIA: motor de Excel de PRUEBAS activo (openpyxl_pruebas). No usar con el archivo real.")
    if not existe(cfg.ruta_excel):
        print(f"ADVERTENCIA: no se encuentra el archivo de Excel configurado:\n  {cfg.ruta_excel}")
    if not existe(cfg.archivo_usuarios):
        print(f"ADVERTENCIA: no se encuentra el archivo de usuarios:\n  {cfg.archivo_usuarios}")
        logging.getLogger(__name__).warning("No se encuentra el archivo de usuarios: %s", cfg.archivo_usuarios)

    print("=" * 64)
    print(f"  Formulario Informe Mensual  v{__version__}")
    print(f"  Abra en el navegador:  {url}")
    print(f"  Excel: {cfg.ruta_excel}")
    print(f"  Usuarios: {cfg.archivo_usuarios}")
    print("  Para detener: cierre esta ventana o presione Ctrl+C")
    print("=" * 64)
    logging.getLogger(__name__).info("Servidor iniciado en %s (motor=%s)", url, cfg.motor_excel)

    token = os.environ.get("FORMULARIO_TOKEN", "")
    if cfg.abrir_navegador or token:  # con el lanzador siempre se abre (si no, el formulario quedaría invisible)
        threading.Thread(target=abrir_cuando_este_lista, args=(url,), daemon=True).start()
    try:
        serve(ControlApagado(app, token), host=cfg.host, port=cfg.puerto, threads=4, ident="formulario-app")
    except KeyboardInterrupt:
        pass
    finally:
        logging.getLogger(__name__).info("Servidor detenido")


if __name__ == "__main__":
    main()

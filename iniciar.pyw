
"""Lanzador del Formulario Informe Mensual (sin consola).

Doble clic en este archivo (o en el .exe generado a partir de él) para abrir el formulario:
  1. La primera vez en cada PC busca Python 3.10-3.14, crea el entorno en
     %LOCALAPPDATA%\\FormularioApp\\venv-<versión> e instala requirements.txt.
     El entorno es local (no en la carpeta compartida) para que sea rápido.
  2. Inicia app.py sin ventanas y el navegador se abre en 127.0.0.1, siempre en el inicio de sesión
     (si ya estaba abierto, lo cierra sin interrumpir un guardado en curso y lo vuelve a iniciar).
  3. Queda abierto mientras se usa el formulario. Al cerrar el navegador el servidor se apaga solo
     y el lanzador termina; si el lanzador se detiene, el servidor se cierra con él.

Convertir a .exe con auto-py-to-exe: Script = este archivo, "One File", "Window Based (hide the console)".
El .exe debe quedar en esta misma carpeta (junto a app.py).
Solo usa la biblioteca estándar de Python.
"""
from __future__ import annotations

import configparser
import ctypes
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TITULO = "Formulario Informe Mensual"
VERSIONES = [(3, 14), (3, 13), (3, 12), (3, 11), (3, 10)]  # soportadas, en orden de preferencia
CONGELADO = getattr(sys, "frozen", False)  # True cuando se ejecuta como .exe
RAIZ = Path(os.path.abspath(sys.executable if CONGELADO else __file__)).parent
LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "FormularioApp"
ESTADO = LOCAL / "servidor.json"
LOG_INSTALACION = LOCAL / "instalacion.log"
LOG_SERVIDOR = LOCAL / "servidor.log"
ES_WINDOWS = os.name == "nt"
SIN_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PUERTOS_ALTERNOS = 20
# Conexiones a 127.0.0.1 sin pasar por el proxy corporativo.
SIN_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))

ICONO_ERROR, ICONO_AVISO, ICONO_INFO = 0x10, 0x30, 0x40
_JOB = None  # Windows: "job" que cierra el servidor si el lanzador termina


class ErrorLanzador(Exception):
    """Error con un mensaje listo para mostrar al usuario."""


# ---------------------------------------------------------------------- utilidades
def mensaje(texto: str, icono: int = ICONO_ERROR) -> None:
    if ES_WINDOWS:
        ctypes.windll.user32.MessageBoxW(None, texto, TITULO, icono | 0x10000 | 0x40000)  # primer plano
    elif sys.stderr:
        print(texto, file=sys.stderr)


def cola(ruta: Path, lineas: int = 15) -> str:
    try:
        texto = ruta.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return "\n".join(texto[-lineas:])[-1500:]


def entorno_limpio() -> dict[str, str]:
    """Variables de entorno sin restos del .exe (PyInstaller) ni de otras instalaciones de Python."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("_PYI", "_MEI", "PYTHON", "TCL_", "TK_"))}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"  # los mensajes de app.py llegan al log de inmediato
    env["PYTHONPYCACHEPREFIX"] = str(LOCAL / "pycache")  # no escribe __pycache__ en la carpeta compartida
    return env


def ejecutar(comando: list[str], log, tiempo: int) -> int:
    log.write(f"\n> {' '.join(comando)}\n")
    log.flush()
    try:
        return subprocess.run(comando, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                              env=entorno_limpio(), cwd=str(LOCAL), timeout=tiempo,
                              creationflags=SIN_VENTANA).returncode
    except (OSError, subprocess.SubprocessError) as e:
        log.write(f"{e}\n")
        return -1


def instancia_unica():
    """Evita dos arranques a la vez (p. ej. doble clic repetido durante la instalación).

    El mutex solo se posee mientras se arranca (ver liberar_instancia): si dos lanzadores se abren seguidos,
    solo uno reinicia el formulario y el otro avisa que ya se está abriendo.
    """
    if not ES_WINDOWS:
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    k32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    k32.WaitForSingleObject.restype = ctypes.c_uint32
    manejador = k32.CreateMutexW(None, False, "Local\\FormularioApp_lanzador")
    if not manejador:
        return True  # sin mutex se arranca igual
    if k32.WaitForSingleObject(manejador, 0) in (0, 0x80):  # WAIT_OBJECT_0 / WAIT_ABANDONED (otro se cerró)
        return manejador
    return None


def liberar_instancia(manejador) -> None:
    """Termina el arranque: otro lanzador ya puede reiniciar el formulario."""
    if ES_WINDOWS and manejador not in (None, True):
        k32 = ctypes.WinDLL("kernel32")
        k32.ReleaseMutex.argtypes = (ctypes.c_void_p,)
        k32.ReleaseMutex(manejador)


# ---------------------------------------------------------------------- configuración
def leer_config() -> dict:
    archivo = RAIZ / "config" / "config.ini"
    for requerido in (RAIZ / "app.py", RAIZ / "requirements.txt", archivo):
        if not requerido.is_file():
            raise ErrorLanzador(f"No se encontró:\n{requerido}\n\n"
                                "El lanzador (.pyw o .exe) debe estar en la carpeta del formulario, junto a app.py.")
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.BOOLEAN_STATES = {**cp.BOOLEAN_STATES, "si": True, "sí": True, "no": False}
    try:
        cp.read(archivo, encoding="utf-8-sig")  # -sig: acepta el archivo guardado con BOM (Bloc de notas)
        host = cp.get("servidor", "host", fallback="127.0.0.1").strip()
        ruta = cp.get("excel", "ruta", fallback="").strip().strip('"')
        if not ES_WINDOWS:  # igual que formulario/config.py (pruebas fuera de Windows)
            ruta = ruta.replace("\\", "/")
        cfg = {
            "host": "127.0.0.1" if host in ("0.0.0.0", "") else host,
            "puerto": cp.getint("servidor", "puerto", fallback=8501),
            "abrir_navegador": cp.getboolean("servidor", "abrir_navegador", fallback=True),
            "ruta_excel": (Path(ruta) if Path(ruta).is_absolute() else RAIZ / ruta) if ruta else None,
        }
    except (configparser.Error, ValueError) as e:
        raise ErrorLanzador(f"Error en {archivo}:\n{e}") from e
    cfg["archivo"] = archivo
    return cfg


def leer_estado() -> dict:
    try:
        return json.loads(ESTADO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------------- servidor
def responde(url: str) -> bool:
    try:
        with SIN_PROXY.open(url + "/salud", timeout=2) as r:
            return json.loads(r.read().decode()).get("app") == "formulario-app"
    except Exception:  # noqa: BLE001
        return False


def puerto_ocupado(host: str, puerto: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, puerto)) == 0


def puerto_libre(host: str, puerto: int) -> bool:
    """Libre = nadie escucha y se puede enlazar (detecta puertos reservados por Hyper-V/WSL)."""
    if puerto_ocupado(host, puerto):
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if not ES_WINDOWS:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, puerto))
            return True
        except OSError:
            return False


def pedir_apagado(url: str, token: str) -> None:
    peticion = urllib.request.Request(url + "/__apagar", data=b"", method="POST", headers={"X-Token": token})
    SIN_PROXY.open(peticion, timeout=5).close()


def detener(estado: dict, host: str, puerto: int, ventana: Ventana) -> None:
    """Pide al servidor anterior que se cierre (espera a que termine cualquier guardado en curso)."""
    ventana.estado("Cerrando el formulario que estaba abierto…")
    try:
        pedir_apagado(estado["url"], estado.get("token", ""))
    except urllib.error.HTTPError:
        return  # iniciado sin lanzador: se deja y se usa otro puerto
    except OSError:
        pass  # el servidor pudo cerrarse antes de responder
    limite = time.monotonic() + 300  # un guardado con Excel puede tardar hasta 180 s
    while puerto_ocupado(host, puerto):
        if time.monotonic() > limite:
            raise ErrorLanzador("No se pudo cerrar el formulario anterior porque un guardado sigue en curso.\n"
                                "Intente de nuevo en unos minutos.")
        ventana.estado("Cerrando el formulario que estaba abierto… (esperando que termine un guardado en curso)")
        time.sleep(0.5)


def atar_al_lanzador(proceso: subprocess.Popen) -> None:
    """Windows: el servidor queda en un "job" que se cierra con el lanzador; si el lanzador se detiene
    (o lo cierran desde el Administrador de tareas), el servidor se cierra también."""
    global _JOB
    if not ES_WINDOWS:
        return
    from ctypes import wintypes

    class Basica(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extendida(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basica), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    job = k32.CreateJobObjectW(None, None)
    info = Extendida()
    # KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK: el servidor se cierra con el lanzador, pero los procesos que él abre
    # (el navegador) quedan fuera del job; sin esto, al cerrar el lanzador se cerraba también el navegador.
    info.BasicLimitInformation.LimitFlags = 0x2000 | 0x1000
    if job and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) \
            and k32.AssignProcessToJobObject(job, int(proceso._handle)):  # noqa: SLF001
        _JOB = job  # el manejador queda abierto mientras viva el lanzador
    # si falla, el servidor igual se apaga solo al cerrar el navegador


def iniciar_servidor(vpy: Path, cfg: dict, ventana: Ventana) -> tuple[subprocess.Popen, str, str]:
    ventana.estado("Iniciando el formulario…")
    host = cfg["host"]
    puerto = next((p for p in range(cfg["puerto"], cfg["puerto"] + PUERTOS_ALTERNOS)
                   if puerto_libre(host, p)), None)
    if puerto is None:
        raise ErrorLanzador(f"No hay puertos libres entre {cfg['puerto']} y {cfg['puerto'] + PUERTOS_ALTERNOS - 1}.")
    url = f"http://{host}:{puerto}"
    token = secrets.token_urlsafe(32)
    env = entorno_limpio()
    env.update(FORMULARIO_PUERTO=str(puerto), FORMULARIO_TOKEN=token)
    with LOG_SERVIDOR.open("w", encoding="utf-8", errors="replace") as log:
        proceso = subprocess.Popen([str(vpy), str(RAIZ / "app.py")], stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, env=env, cwd=str(LOCAL), close_fds=True,
                                   creationflags=SIN_VENTANA)
    atar_al_lanzador(proceso)
    ESTADO.write_text(json.dumps({"url": url, "token": token, "pid": proceso.pid}), encoding="utf-8")
    limite = time.monotonic() + 120
    while time.monotonic() < limite:
        if responde(url):
            return proceso, url, token  # app.py abre el navegador
        if proceso.poll() == 0:  # lo cerró otro inicio del formulario (doble clic): no es un error
            return proceso, url, token
        if proceso.poll() is not None:
            detalle = cola(LOG_SERVIDOR)
            if "Falta una dependencia" in detalle:  # entorno dañado (antivirus, borrado): reinstalar al reabrir
                (vpy.parent.parent / "requisitos_instalados.txt").unlink(missing_ok=True)
                detalle += "\n\nVuelva a abrir el formulario para reinstalar los componentes."
            raise ErrorLanzador(f"El formulario no pudo iniciar.\n\n{detalle}\n\nDetalle: {LOG_SERVIDOR}")
        time.sleep(0.3)
    raise ErrorLanzador(f"El formulario tardó demasiado en iniciar.\n\nDetalle: {LOG_SERVIDOR}")


# ---------------------------------------------------------------------- entorno de Python
def python_del_venv(venv: Path) -> Path:
    return venv / "Scripts" / "python.exe" if ES_WINDOWS else venv / "bin" / "python"


def venv_valido(venv: Path) -> bool:
    """El venv existe y el Python con el que se creó sigue instalado."""
    try:
        for linea in (venv / "pyvenv.cfg").read_text(encoding="utf-8").splitlines():
            clave, _, valor = linea.partition("=")
            if clave.strip() == "home":
                return python_del_venv(venv).is_file() and Path(valor.strip()).is_dir()
    except OSError:
        pass
    return False


def entorno_listo() -> Path | None:
    """Venv ya instalado con el requirements.txt actual (compatible con el que creaba instalar.bat)."""
    requisitos = (RAIZ / "requirements.txt").read_bytes()

    def version(p: Path) -> tuple[int, ...]:
        try:
            return tuple(int(x) for x in p.name.split("-", 1)[1].split("."))
        except ValueError:
            return (0,)

    for venv in sorted(LOCAL.glob("venv-*"), key=version, reverse=True):
        marca = venv / "requisitos_instalados.txt"
        if marca.is_file() and marca.read_bytes() == requisitos and venv_valido(venv):
            return python_del_venv(venv)
    return None


def version_de(comando: list[str]) -> tuple[int, int, int] | None:
    try:
        r = subprocess.run(comando + ["-c", "import sys; print(*sys.version_info[:3])"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=20, env=entorno_limpio(),
                           creationflags=SIN_VENTANA)
        partes = r.stdout.split()
        if r.returncode == 0 and len(partes) == 3:
            return int(partes[0]), int(partes[1]), int(partes[2])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def pythons_del_lanzador_py() -> list[str]:
    """Rutas de los Python instalados según "py -0p" (solo lista: nunca descarga ni instala)."""
    py = shutil.which("py")
    if not py:
        return []
    try:
        r = subprocess.run([py, "-0p"], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                           errors="replace", timeout=20, env=entorno_limpio(), creationflags=SIN_VENTANA)
    except (OSError, subprocess.SubprocessError):
        return []
    rutas = []
    for linea in r.stdout.splitlines():
        etiqueta = linea.split()[0] if linea.split() else ""
        encontrada = re.search(r"([A-Za-z]:\\.*?\.exe)(?:\s+\*)?\s*$", linea)
        if encontrada and "/" not in etiqueta:
            rutas.append(encontrada.group(1))
    return rutas


def buscar_python() -> tuple[list[str], tuple[int, int, int]] | None:
    """Python más reciente entre 3.10 y 3.14 (si solo hay uno más nuevo, se usa ese)."""
    rutas: list[str] = []
    if not CONGELADO:  # el Python que ejecuta este .pyw
        base = Path(getattr(sys, "_base_executable", "") or sys.executable)
        rutas.append(str(base.with_name("python.exe") if base.name.lower() == "pythonw.exe" else base))
    rutas += pythons_del_lanzador_py()
    for carpeta in (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python",
                    Path(os.environ.get("ProgramFiles", r"C:\Program Files"))):
        rutas += [str(carpeta / f"Python{a}{b}" / "python.exe") for a, b in VERSIONES]
    rutas += [r for r in (shutil.which("python"), shutil.which("python3")) if r]

    encontrados = []
    for ruta in dict.fromkeys(rutas):  # sin repetidos, en orden
        if not ES_WINDOWS or Path(ruta).is_file() or "WindowsApps" in ruta:
            v = version_de([ruta])
            if v is not None and v[:2] >= (3, 10):
                encontrados.append(("WindowsApps" in ruta, v[:2] not in VERSIONES, [-x for x in v], [ruta], v))
    if not encontrados:
        return None
    # primero python.org (no Microsoft Store), versiones soportadas y la más reciente
    *_, comando, v = min(encontrados)
    return comando, v


def preparar_entorno(ventana: Ventana) -> Path:
    ventana.estado("Preparando el formulario por primera vez en este equipo…")
    encontrado = buscar_python()
    if encontrado is None:
        raise ErrorLanzador("No se encontró Python 3.10 a 3.14 en este equipo.\n\n"
                            "Instálelo desde python.org (marque \"Add python.exe to PATH\") "
                            "y vuelva a abrir el formulario.")
    comando, v = encontrado
    venv = LOCAL / f"venv-{v[0]}.{v[1]}"
    vpy = python_del_venv(venv)
    with LOG_INSTALACION.open("w", encoding="utf-8", errors="replace") as log:
        log.write(f"Python {'.'.join(map(str, v))}: {' '.join(comando)}\nEntorno: {venv}\n")
        if venv.exists() and not (venv_valido(venv) and ejecutar([str(vpy), "-m", "pip", "--version"], log, 120) == 0):
            shutil.rmtree(venv, ignore_errors=True)  # incompleto (sin pip) o de un Python desinstalado
        if not vpy.is_file():
            ventana.estado(f"Creando el entorno de Python {v[0]}.{v[1]}…")
            if ejecutar(comando + ["-m", "venv", str(venv)], log, 600) != 0 or not vpy.is_file():
                shutil.rmtree(venv, ignore_errors=True)  # no dejar un entorno a medias
                raise ErrorLanzador(f"No se pudo crear el entorno de Python en:\n{venv}\n\n"
                                    "Si usa el Python de Microsoft Store, instale Python desde python.org.\n\n"
                                    f"Detalle: {LOG_INSTALACION}")
        ventana.estado("Instalando componentes (solo la primera vez; puede tardar unos minutos)…")
        if ejecutar([str(vpy), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
                     "-r", str(RAIZ / "requirements.txt")], log, 1800) != 0:
            detalle = cola(LOG_INSTALACION, 8)
            causa = "Revise la conexión a internet o el proxy corporativo."
            if "CERTIFICATE_VERIFY_FAILED" in detalle or "ProxyError" in detalle:
                causa = ("El proxy corporativo bloqueó la descarga. Use Python 3.12 o superior "
                         "(usa los certificados de Windows) o pida a TI configurar pip (proxy/cert en pip.ini).")
            raise ErrorLanzador(f"No se pudieron instalar los componentes. {causa}\n\n{detalle}\n\n"
                                f"Detalle: {LOG_INSTALACION}")
    shutil.copyfile(RAIZ / "requirements.txt", venv / "requisitos_instalados.txt")
    return vpy


# ---------------------------------------------------------------------- ventana de progreso
class Ventana:
    """Ventana pequeña de progreso; aparece solo si la tarea tarda más de un momento."""

    def __init__(self) -> None:
        self.texto = "Iniciando el formulario…"
        self.fin = threading.Event()

    def estado(self, texto: str) -> None:
        self.texto = texto

    def correr(self, tarea) -> None:
        def envoltura():
            try:
                tarea()
            finally:
                self.fin.set()

        hilo = threading.Thread(target=envoltura, daemon=True)
        try:
            import tkinter as tk
            from tkinter import ttk
            if ES_WINDOWS:
                try:
                    ctypes.windll.shcore.SetProcessDpiAwareness(1)
                except Exception:  # noqa: BLE001
                    pass
            raiz = tk.Tk()
        except Exception:  # noqa: BLE001 - sin tkinter o sin pantalla: se trabaja sin ventana
            hilo.start()
            hilo.join()
            return
        raiz.withdraw()
        raiz.title(TITULO)
        raiz.resizable(False, False)
        raiz.attributes("-topmost", True)
        raiz.protocol("WM_DELETE_WINDOW", lambda: None)  # no se cierra a mitad de la instalación
        marco = ttk.Frame(raiz, padding=18)
        marco.pack()
        etiqueta = ttk.Label(marco, text=self.texto, wraplength=440)
        etiqueta.pack(anchor="w")
        barra = ttk.Progressbar(marco, mode="indeterminate", length=440)
        barra.pack(pady=(12, 0))
        barra.start(12)
        raiz.update_idletasks()
        raiz.geometry(f"+{(raiz.winfo_screenwidth() - raiz.winfo_reqwidth()) // 2}"
                      f"+{(raiz.winfo_screenheight() - raiz.winfo_reqheight()) // 3}")

        def refrescar():
            if self.fin.is_set():
                raiz.destroy()
                return
            etiqueta.configure(text=self.texto)
            raiz.after(150, refrescar)

        raiz.after(700, lambda: self.fin.is_set() or raiz.deiconify())
        raiz.after(150, refrescar)
        hilo.start()
        raiz.mainloop()
        hilo.join()


# ---------------------------------------------------------------------- principal

def abrir_formulario(
    ventana: Ventana,
    avisos: list[str]
) -> tuple[subprocess.Popen, str, str]:

    LOCAL.mkdir(parents=True, exist_ok=True)

    cfg = leer_config()

    try:
        excel_disponible = cfg["ruta_excel"] is not None and cfg["ruta_excel"].is_file()
    except OSError:  # red/VPN caída o sin permiso
        excel_disponible = False
    if not excel_disponible:
        avisos.append(
            "No fue posible encontrar el archivo de Excel configurado para el formulario.\n\n"
            "Este inconveniente puede presentarse por alguna de las siguientes razones:\n\n"
            "    - Verifique que tenga una conexión estable a Internet.\n"
            "    - Verifique que esté conectado a la VPN corporativa.\n"
            "    - Confirme que el archivo de Excel se encuentre disponible en la ubicación configurada.\n\n"
            "Si el problema persiste, comuníquese con el equipo de soporte "
            "para recibir asistencia.\n\n"
            f"Archivo de configuración:\n{cfg['archivo']}\n\n"
            "Verifique y corrija la ruta correspondiente al parámetro [excel] "
            "en el archivo de configuración y vuelva a abrir el formulario."
        )

    estado = leer_estado()

    if estado.get("url") and responde(estado["url"]):
        anterior = urllib.parse.urlsplit(estado["url"])
        detener(
            estado,
            anterior.hostname,
            anterior.port,
            ventana
        )

    vpy = entorno_listo() or preparar_entorno(ventana)

    return iniciar_servidor(vpy, cfg, ventana)



def esperar_servidor(proceso: subprocess.Popen, url: str, token: str) -> None:
    """El lanzador queda abierto mientras se usa el formulario y termina cuando el servidor se apaga."""
    try:
        while proceso.poll() is None:
            time.sleep(1)
    except KeyboardInterrupt:  # Ctrl+C en una consola: cierre ordenado (sin cortar un guardado)
        try:
            pedir_apagado(url, token)
            proceso.wait(timeout=300)
        except Exception:  # noqa: BLE001 - al salir, el "job" cierra el servidor
            pass


def main() -> None:
    if CONGELADO and ES_WINDOWS:
        try:  # antes de quitar la carpeta temporal del .exe de la búsqueda de DLL (la ventana de progreso las usa)
            import tkinter  # noqa: F401
            import tkinter.ttk  # noqa: F401
        except Exception:  # noqa: BLE001
            pass
        ctypes.windll.kernel32.SetDllDirectoryW(None)  # los procesos hijos no heredan la carpeta temporal del .exe
    instancia = instancia_unica()
    if instancia is None:  # otro lanzador está arrancando el formulario en este momento
        mensaje("El formulario ya se está abriendo. Espere un momento.", ICONO_INFO)
        return
    # si el formulario ya estaba en uso, abrir_formulario lo cierra y lo abre de nuevo (pide iniciar sesión)
    ventana = Ventana()
    avisos: list[str] = []
    errores: list[str] = []
    servidor: list[tuple[subprocess.Popen, str, str]] = []

    def tarea():
        try:
            servidor.append(abrir_formulario(ventana, avisos))
        except ErrorLanzador as e:
            errores.append(str(e))
        except Exception as e:  # noqa: BLE001
            errores.append(f"Error inesperado: {e!r}")

    try:
        ventana.correr(tarea)
    except KeyboardInterrupt:  # Ctrl+C durante el arranque (consola): al salir, el "job" cierra el servidor
        return
    finally:
        liberar_instancia(instancia)
    for texto in avisos:
        mensaje(texto, ICONO_AVISO)
    for texto in errores:
        mensaje(texto, ICONO_ERROR)
    if servidor:
        esperar_servidor(*servidor[0])


if __name__ == "__main__":
    main()

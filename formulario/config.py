"""Carga y valida la configuración (config/config.ini y config/secretos.ini).

Las rutas relativas se resuelven desde la carpeta raíz de la aplicación,
nunca desde el directorio de trabajo, para que la app funcione igual
sin importar desde dónde se ejecute.
"""
from __future__ import annotations

import configparser
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARCHIVO_CONFIG = RAIZ / "config" / "config.ini"
ARCHIVO_SECRETOS = RAIZ / "config" / "secretos.ini"

MOTORES_VALIDOS = ("xlwings", "openpyxl_pruebas")
PROTECCION_VALIDA = ("conservar", "siempre")


class ErrorConfiguracion(Exception):
    """Configuración ausente o inválida."""


@dataclass(frozen=True)
class Area:
    nombre: str
    hoja: str | None
    tabla_conceptos: str
    solo_consulta: bool


@dataclass(frozen=True)
class Config:
    raiz: Path
    host: str
    puerto: int
    abrir_navegador: bool
    ruta_excel: Path
    motor_excel: str
    hoja_parametros: str
    tabla_especificaciones: str
    tabla_ciudades: str
    proteccion_hoja: str
    carpeta_respaldos: Path
    espera_bloqueo_seg: int
    archivo_usuarios: Path
    intentos_maximos: int
    bloqueo_minutos: int
    sesion_horas: int
    carpeta_logs: Path
    areas: dict[str, Area]
    clave_hoja: str
    clave_sesion: str


def _ruta(valor: str, raiz: Path) -> Path:
    valor = valor.strip().strip('"')
    if os.name != "nt":  # permite usar la misma config (con "\") en pruebas fuera de Windows
        valor = valor.replace("\\", "/")
    ruta = Path(valor)
    return ruta if ruta.is_absolute() else (raiz / ruta)


def _asegurar_secretos(ruta: Path) -> configparser.ConfigParser:
    """Crea secretos.ini con una clave de sesión aleatoria si no existe."""
    secretos = configparser.ConfigParser(interpolation=None)
    if ruta.exists():
        secretos.read(ruta, encoding="utf-8-sig")  # -sig: acepta archivos guardados con BOM (Bloc de notas)
    cambios = False
    if not secretos.has_section("secretos"):
        secretos.add_section("secretos")
        cambios = True
    if not secretos.get("secretos", "clave_sesion", fallback="").strip():
        secretos.set("secretos", "clave_sesion", secrets.token_hex(32))
        cambios = True
    if not secretos.has_option("secretos", "clave_hoja"):
        secretos.set("secretos", "clave_hoja", "")
        cambios = True
    if cambios:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        with ruta.open("w", encoding="utf-8") as f:
            f.write("; Archivo privado: NO subir a git ni compartir.\n")
            secretos.write(f)
    return secretos


def cargar_config(archivo: Path = ARCHIVO_CONFIG, archivo_secretos: Path = ARCHIVO_SECRETOS,
                  raiz: Path = RAIZ) -> Config:
    if not archivo.exists():
        raise ErrorConfiguracion(f"No existe el archivo de configuración: {archivo}")

    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str  # conservar mayúsculas/tildes en claves
    cp.BOOLEAN_STATES = {**cp.BOOLEAN_STATES, "si": True, "sí": True, "no": False}
    try:
        cp.read(archivo, encoding="utf-8-sig")  # -sig: acepta archivos guardados con BOM (Bloc de notas)
    except UnicodeDecodeError as e:
        raise ErrorConfiguracion(f"{archivo.name} debe guardarse con codificación UTF-8: {e}") from e
    except configparser.Error as e:  # p. ej. una clave repetida al quitar el ";" de una línea alternativa
        raise ErrorConfiguracion(f"Error en {archivo.name}: {e}") from e
    try:
        secretos = _asegurar_secretos(archivo_secretos)
    except (configparser.Error, UnicodeDecodeError, OSError) as e:
        raise ErrorConfiguracion(f"No se pudo leer ni crear {archivo_secretos}: {e}") from e

    try:
        motor = cp.get("excel", "motor").strip()
        proteccion = cp.get("excel", "proteccion_hoja", fallback="conservar").strip()
        if motor not in MOTORES_VALIDOS:
            raise ErrorConfiguracion(f"[excel] motor debe ser uno de {MOTORES_VALIDOS}; valor: {motor!r}")
        if proteccion not in PROTECCION_VALIDA:
            raise ErrorConfiguracion(f"[excel] proteccion_hoja debe ser uno de {PROTECCION_VALIDA}")

        areas: dict[str, Area] = {}
        for seccion in cp.sections():
            if not seccion.startswith("area:"):
                continue
            nombre = seccion.split(":", 1)[1].strip()
            hoja = cp.get(seccion, "hoja", fallback="").strip() or None
            areas[nombre] = Area(
                nombre=nombre,
                hoja=hoja,
                tabla_conceptos=cp.get(seccion, "tabla_conceptos").strip(),
                solo_consulta=cp.getboolean(seccion, "solo_consulta", fallback=False) or hoja is None,
            )
        if not areas:
            raise ErrorConfiguracion("No hay secciones [area:...] en la configuración")

        if not cp.get("excel", "ruta").strip().strip('"'):
            raise ErrorConfiguracion("[excel] ruta está vacía: escriba la ruta completa del libro de Excel.")
        ruta_excel = _ruta(cp.get("excel", "ruta"), raiz)
        # Archivo ÚNICO de usuarios para todas las copias: vacío = usuarios.json junto al libro de Excel.
        usuarios = cp.get("seguridad", "archivo_usuarios", fallback="").strip().strip('"')
        archivo_usuarios = _ruta(usuarios, raiz) if usuarios else ruta_excel.with_name("usuarios.json")
        try:
            if archivo_usuarios.is_dir():  # se indicó la carpeta en vez del archivo
                archivo_usuarios = archivo_usuarios / "usuarios.json"
        except OSError:  # carpeta compartida no disponible: se informa al iniciar sesión
            pass

        return Config(
            raiz=raiz,
            host=cp.get("servidor", "host", fallback="127.0.0.1").strip(),
            puerto=cp.getint("servidor", "puerto", fallback=8501),
            abrir_navegador=cp.getboolean("servidor", "abrir_navegador", fallback=True),
            ruta_excel=ruta_excel,
            motor_excel=motor,
            hoja_parametros=cp.get("excel", "hoja_parametros", fallback="Parámetros").strip(),
            tabla_especificaciones=cp.get("parametros", "tabla_especificaciones").strip(),
            tabla_ciudades=cp.get("parametros", "tabla_ciudades").strip(),
            proteccion_hoja=proteccion,
            carpeta_respaldos=_ruta(cp.get("excel", "carpeta_respaldos", fallback="respaldos"), raiz),
            espera_bloqueo_seg=cp.getint("excel", "espera_bloqueo_seg", fallback=60),
            archivo_usuarios=archivo_usuarios,
            intentos_maximos=cp.getint("seguridad", "intentos_maximos", fallback=5),
            bloqueo_minutos=cp.getint("seguridad", "bloqueo_minutos", fallback=5),
            sesion_horas=cp.getint("seguridad", "sesion_horas", fallback=8),
            carpeta_logs=_ruta(cp.get("registro", "carpeta_logs", fallback="logs"), raiz),
            areas=areas,
            clave_hoja=os.environ.get("SHEET_PASSWORD") or secretos.get("secretos", "clave_hoja", fallback=""),
            clave_sesion=os.environ.get("SESSION_SECRET") or secretos.get("secretos", "clave_sesion"),
        )
    except (configparser.Error, ValueError) as e:
        raise ErrorConfiguracion(f"Error en {archivo.name}: {e}") from e

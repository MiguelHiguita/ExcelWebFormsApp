"""Usuarios, verificación de PIN (PBKDF2) y límite de intentos fallidos."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import socket
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from filelock import FileLock, Timeout

ITERACIONES = 200_000
_PREFIJO = "pbkdf2_sha256"
USUARIO_VALIDO = re.compile(r"[a-z0-9][a-z0-9._-]{1,39}")

log = logging.getLogger(__name__)


class ErrorUsuarios(Exception):
    """Archivo de usuarios no disponible o cambio no permitido (mensaje apto para mostrar)."""


@dataclass(frozen=True)
class Usuario:
    usuario: str
    nombre: str
    area: str
    pin_hash: str
    activo: bool = True
    admin: bool = False


def huella(usuario: Usuario) -> str:
    """Identifica la credencial vigente: cambia si se restablece el PIN o si el usuario se elimina y se recrea."""
    return hashlib.sha256(usuario.pin_hash.encode("utf-8")).hexdigest()[:16]


def hash_pin(pin: str, iteraciones: int = ITERACIONES) -> str:
    sal = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), sal, iteraciones)
    return f"{_PREFIJO}${iteraciones}${base64.b64encode(sal).decode()}${base64.b64encode(dk).decode()}"


def verificar_pin(pin: str, pin_hash: str) -> bool:
    try:
        prefijo, iteraciones, sal_b64, dk_b64 = pin_hash.split("$")
        if prefijo != _PREFIJO:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), base64.b64decode(sal_b64), int(iteraciones))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


def cargar_usuarios(ruta: Path) -> dict[str, Usuario]:
    if not ruta.exists():
        raise FileNotFoundError(f"No existe el archivo de usuarios: {ruta}")
    datos = json.loads(ruta.read_text(encoding="utf-8-sig"))  # -sig: acepta el archivo editado con BOM
    usuarios = {}
    for u in datos.get("usuarios", []):
        usuarios[u["usuario"]] = Usuario(
            usuario=u["usuario"], nombre=u["nombre"], area=u["area"],
            pin_hash=u["pin_hash"], activo=bool(u.get("activo", True)), admin=u.get("admin") is True,
        )
    return usuarios


def _atributos_ocultos(ruta: Path) -> int:
    if os.name != "nt":
        return 0
    try:
        atributos = ctypes.windll.kernel32.GetFileAttributesW(str(ruta)) & 0xFFFFFFFF
        if atributos == 0xFFFFFFFF:
            return 0
        return atributos & (0x2 | 0x4)
    except Exception:
        log.warning("No se pudo leer el atributo Oculto de %s", ruta, exc_info=True)
        return 0


def _ocultar(ruta: Path, atributos_ocultos: int) -> None:
    if os.name != "nt":
        return
    try:
        atributos = ctypes.windll.kernel32.GetFileAttributesW(str(ruta)) & 0xFFFFFFFF
        if atributos == 0xFFFFFFFF:
            log.warning("No se pudo leer los atributos de %s para volver a ocultarlo", ruta)
            return
        if not ctypes.windll.kernel32.SetFileAttributesW(str(ruta), atributos | atributos_ocultos):
            log.warning("No se pudo volver a ocultar %s", ruta)
    except Exception:
        log.warning("No se pudo volver a ocultar %s", ruta, exc_info=True)


def guardar_usuarios(ruta: Path, usuarios: dict[str, Usuario]) -> None:
    """Escritura atómica (archivo temporal + reemplazo)."""
    datos = {"usuarios": [u.__dict__ for u in usuarios.values()]}
    tmp = ruta.with_suffix(ruta.suffix + ".tmp")
    tmp.unlink(missing_ok=True)
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    atributos_ocultos = _atributos_ocultos(ruta)
    os.replace(tmp, ruta)
    if atributos_ocultos:
        _ocultar(ruta, atributos_ocultos)


def validar_pin(pin: str) -> str | None:
    """Motivo por el que el PIN no se acepta (débil o inválido); None si es aceptable."""
    if len(pin) < 4:
        return "El PIN debe tener mínimo 4 caracteres."
    if len(pin) > 64:
        return "El PIN no puede tener más de 64 caracteres."
    if len(set(pin)) == 1:
        return "El PIN no puede repetir un solo carácter (p. ej. 0000)."
    if pin.isdigit():
        if pin in "01234567890123456789" or pin in "98765432109876543210":
            return "El PIN no puede ser una secuencia (p. ej. 1234 o 4321)."
        if len(pin) == 4 and 1900 <= int(pin) <= 2099:
            return "El PIN no puede ser un año."
    return None


def generar_pin(digitos: int = 6) -> str:
    """PIN numérico aleatorio (criptográficamente seguro) que cumple validar_pin."""
    while True:
        pin = "".join(secrets.choice("0123456789") for _ in range(digitos))
        if validar_pin(pin) is None:
            return pin


class LimitadorIntentos:
    """Bloquea temporalmente un usuario tras N intentos fallidos (en memoria)."""

    def __init__(self, maximo: int, bloqueo_seg: int):
        self.maximo = maximo
        self.bloqueo_seg = bloqueo_seg
        self._fallos: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def segundos_bloqueo(self, clave: str) -> int:
        with self._lock:
            fallos, hasta = self._fallos.get(clave, (0, 0.0))
            restante = hasta - time.monotonic()
            return int(restante) + 1 if restante > 0 else 0

    def registrar_fallo(self, clave: str) -> None:
        with self._lock:
            fallos, hasta = self._fallos.get(clave, (0, 0.0))
            fallos += 1
            if fallos >= self.maximo:
                self._fallos[clave] = (0, time.monotonic() + self.bloqueo_seg)
            else:
                self._fallos[clave] = (fallos, hasta)

    def registrar_exito(self, clave: str) -> None:
        with self._lock:
            self._fallos.pop(clave, None)


def _equipo() -> str:
    """PC y usuario de Windows que hace el cambio (para la auditoría)."""
    pc = os.environ.get("COMPUTERNAME") or socket.gethostname()
    return f"{pc}\\{os.environ.get('USERNAME') or os.environ.get('USER') or '?'}"


class RepositorioUsuarios:
    """Usuarios desde el archivo ÚNICO compartido por todas las copias del formulario.

    - Relee el archivo como máximo cada REVISION_SEG (con forzar=True, siempre). Se lee el contenido (pocos KB),
      no la fecha: en Windows la caché de metadatos SMB puede mostrar una fecha vieja.
    - La lectura se hace sin retener el candado: si la carpeta no responde, las demás peticiones siguen con la
      versión en memoria. Si no se puede leer o está dañado, se conserva la última versión válida.
    - Los cambios se hacen bajo bloqueo entre PCs (<archivo>.lock) y sobre la versión más reciente del
      archivo (no se pisan cambios de otro administrador; el actor debe seguir siendo administrador en ella),
      con copia previa <archivo>.bak, escritura atómica y una línea en <nombre>_auditoria.log (nunca el PIN).
    """

    REVISION_SEG = 10
    ESPERA_BLOQUEO_SEG = 15

    def __init__(self, ruta: Path):
        self.ruta = ruta
        self._usuarios: dict[str, Usuario] | None = None
        self._revisado = 0.0
        self._releyendo = False
        self._generacion = 0  # cambia con cada escritura propia: descarta lecturas iniciadas antes
        self._lock = threading.Lock()

    @property
    def ruta_bloqueo(self) -> Path:
        return self.ruta.with_name(self.ruta.name + ".lock")

    @property
    def ruta_respaldo(self) -> Path:
        return self.ruta.with_name(self.ruta.name + ".bak")

    @property
    def ruta_auditoria(self) -> Path:
        return self.ruta.with_name(self.ruta.stem + "_auditoria.log")

    # ------------------------------------------------------------------ lectura
    def _leer(self) -> dict[str, Usuario]:
        for intento in range(3):  # en Windows el archivo puede quedar bloqueado un instante mientras se reemplaza
            try:
                return cargar_usuarios(self.ruta)
            except PermissionError:
                if intento == 2:
                    raise
                time.sleep(0.2)
        raise AssertionError("inalcanzable")

    def _mensaje_error(self, e: Exception) -> str:
        if isinstance(e, FileNotFoundError):
            return (f"No se encuentra el archivo de usuarios: {self.ruta}. "
                    "Verifique la conexión a la carpeta compartida.")
        if isinstance(e, PermissionError):
            return f"Sin permiso para usar el archivo de usuarios en {self.ruta.parent}."
        if isinstance(e, OSError):
            return f"No se pudo acceder al archivo de usuarios ({e.strerror or e})."
        return f"El archivo de usuarios está dañado ({e}). Restaure {self.ruta_respaldo.name}."

    def obtener(self, forzar: bool = False) -> dict[str, Usuario]:
        with self._lock:
            vigente = time.monotonic() - self._revisado < self.REVISION_SEG
            if self._usuarios is not None and not forzar and (vigente or self._releyendo):
                return self._usuarios
            self._releyendo = True
            generacion = self._generacion
        try:
            datos = self._leer()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            with self._lock:
                self._releyendo = False
                self._revisado = time.monotonic()
                if self._usuarios is None:
                    raise ErrorUsuarios(self._mensaje_error(e)) from e
                log.warning("No se pudo releer %s (%s); se usa la última versión leída", self.ruta, e)
                return self._usuarios
        with self._lock:
            self._releyendo = False
            if generacion == self._generacion:
                self._usuarios, self._revisado = datos, time.monotonic()
            return self._usuarios if self._usuarios is not None else datos

    def buscar(self, usuario: str) -> Usuario | None:
        try:
            return self.obtener().get(usuario)
        except ErrorUsuarios:
            return None

    # ------------------------------------------------------------------ cambios
    def _modificar(self, actor: str, accion: str, detalle: str, cambio) -> None:
        """Aplica cambio(usuarios) sobre la versión más reciente del archivo, bajo bloqueo entre PCs."""
        try:
            with FileLock(str(self.ruta_bloqueo), timeout=self.ESPERA_BLOQUEO_SEG):
                try:
                    usuarios = self._leer()
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                    raise ErrorUsuarios(self._mensaje_error(e)) from e
                quien = usuarios.get(actor)
                if quien is None or not quien.activo or not quien.admin:
                    raise ErrorUsuarios("Su usuario ya no tiene permisos de administrador. Ingrese de nuevo.")
                admins_antes = sum(u.activo and u.admin for u in usuarios.values())
                cambio(usuarios)
                if admins_antes and not any(u.activo and u.admin for u in usuarios.values()):
                    raise ErrorUsuarios("Debe quedar al menos un administrador activo.")
                respaldo_tmp = self.ruta_respaldo.with_name(self.ruta_respaldo.name + ".tmp")
                respaldo_tmp.unlink(missing_ok=True)
                shutil.copy2(self.ruta, respaldo_tmp)
                respaldo_ocultos = _atributos_ocultos(self.ruta_respaldo)
                os.replace(respaldo_tmp, self.ruta_respaldo)
                if respaldo_ocultos:
                    _ocultar(self.ruta_respaldo, respaldo_ocultos)
                for intento in range(10):  # un lector puede tener el archivo abierto un instante
                    try:
                        guardar_usuarios(self.ruta, usuarios)
                        break
                    except PermissionError:
                        if intento == 9:
                            self.ruta.with_suffix(self.ruta.suffix + ".tmp").unlink(missing_ok=True)
                            raise
                        time.sleep(0.2)
                self._auditar(actor, accion, detalle)
        except Timeout as e:
            log.exception("Tiempo de espera del bloqueo al modificar usuarios en %s", self.ruta)
            if not self._puede_escribir():  # en Windows, sin permiso de escritura el bloqueo parece "ocupado"
                raise ErrorUsuarios(f"No tiene permiso para modificar los usuarios en {self.ruta.parent}. "
                                    "Pida a TI permiso de escritura en esa carpeta.") from e
            raise ErrorUsuarios("Otro administrador está guardando cambios. Intente de nuevo en unos segundos.") from e
        except PermissionError as e:
            log.exception("Sin permiso al modificar usuarios en %s", self.ruta)
            raise ErrorUsuarios(f"No tiene permiso para modificar los usuarios en {self.ruta.parent}. "
                                "Pida a TI permiso de escritura en esa carpeta.") from e
        except OSError as e:
            log.exception("Error de archivo al modificar usuarios en %s", self.ruta)
            raise ErrorUsuarios(self._mensaje_error(e)) from e
        with self._lock:
            self._usuarios, self._revisado = usuarios, time.monotonic()
            self._generacion += 1
        log.info("Usuarios: %s %s (por %s)", accion, detalle, actor)

    def _puede_escribir(self) -> bool:
        prueba = self.ruta.with_name(f".prueba_escritura_{secrets.token_hex(4)}.tmp")
        try:
            prueba.write_bytes(b"")
            prueba.unlink()
            return True
        except OSError:
            return False

    def _auditar(self, actor: str, accion: str, detalle: str) -> None:
        linea = "\t".join((datetime.now().strftime("%Y-%m-%d %H:%M:%S"), actor, accion, detalle, _equipo()))
        try:
            with self.ruta_auditoria.open("a", encoding="utf-8") as f:
                f.write(linea + "\n")
        except OSError as e:
            log.warning("No se pudo escribir la auditoría de usuarios (%s): %s", self.ruta_auditoria, e)

    @staticmethod
    def _existente(usuarios: dict[str, Usuario], usuario: str) -> Usuario:
        if usuario not in usuarios:
            raise ErrorUsuarios(f'El usuario "{usuario}" no existe (quizá otro administrador lo eliminó).')
        return usuarios[usuario]

    @staticmethod
    def _propio(actor: str, usuario: str, que: str) -> None:
        if actor == usuario:
            raise ErrorUsuarios(f"No puede {que} su propio usuario.")

    @staticmethod
    def _nombre(nombre: str) -> str:
        nombre = " ".join(str(nombre).split())
        if not nombre or len(nombre) > 80:
            raise ErrorUsuarios("Escriba el nombre (máximo 80 caracteres).")
        return nombre

    @staticmethod
    def _hash_valido(pin: str) -> str:
        motivo = validar_pin(pin)
        if motivo:
            raise ErrorUsuarios(motivo)
        return hash_pin(pin)

    def crear(self, actor: str, usuario: str, nombre: str, area: str, admin: bool, pin: str) -> Usuario:
        usuario = str(usuario).strip().lower()
        if not USUARIO_VALIDO.fullmatch(usuario):
            raise ErrorUsuarios("El usuario solo puede tener minúsculas sin tilde, números, punto, guion o guion "
                                "bajo, sin espacios (2 a 40 caracteres).")
        nuevo = Usuario(usuario=usuario, nombre=self._nombre(nombre), area=area,
                        pin_hash=self._hash_valido(pin), activo=True, admin=bool(admin))

        def cambio(usuarios):
            if usuario in {u.lower() for u in usuarios}:
                raise ErrorUsuarios(f'El usuario "{usuario}" ya existe.')
            usuarios[usuario] = nuevo

        self._modificar(actor, "crear", f"{usuario} ({area}{', admin' if nuevo.admin else ''})", cambio)
        return nuevo

    def editar(self, actor: str, usuario: str, nombre: str, area: str) -> None:
        nombre = self._nombre(nombre)

        def cambio(usuarios):
            usuarios[usuario] = replace(self._existente(usuarios, usuario), nombre=nombre, area=area)

        self._modificar(actor, "editar", f"{usuario} ({nombre}, {area})", cambio)

    def cambiar_pin(self, actor: str, usuario: str, pin: str) -> None:
        pin_hash = self._hash_valido(pin)

        def cambio(usuarios):
            usuarios[usuario] = replace(self._existente(usuarios, usuario), pin_hash=pin_hash)

        self._modificar(actor, "restablecer PIN", usuario, cambio)

    def cambiar_estado(self, actor: str, usuario: str, activo: bool) -> None:
        if not activo:
            self._propio(actor, usuario, "desactivar")

        def cambio(usuarios):
            usuarios[usuario] = replace(self._existente(usuarios, usuario), activo=bool(activo))

        self._modificar(actor, "activar" if activo else "desactivar", usuario, cambio)

    def cambiar_admin(self, actor: str, usuario: str, admin: bool) -> None:
        if not admin:
            self._propio(actor, usuario, "quitar el rol de administrador a")

        def cambio(usuarios):
            usuarios[usuario] = replace(self._existente(usuarios, usuario), admin=bool(admin))

        self._modificar(actor, "dar admin" if admin else "quitar admin", usuario, cambio)

    def eliminar(self, actor: str, usuario: str) -> None:
        self._propio(actor, usuario, "eliminar")

        def cambio(usuarios):
            self._existente(usuarios, usuario)
            del usuarios[usuario]

        self._modificar(actor, "eliminar", usuario, cambio)

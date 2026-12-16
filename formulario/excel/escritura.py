"""Escritura segura de registros en las tablas Fact_* del libro.

Secuencia de guardado (todo bajo un bloqueo entre usuarios/PCs):
  1. Planificar: validar estructura de la hoja, calcular filas destino,
     comprobar capacidad de la tabla y detectar duplicados.
  2. Respaldar: copia con fecha/hora exactamente del contenido planificado.
  3. Aplicar: abrir el libro en Excel (que lo bloquea para los demás), comprobar
     que nadie lo modificó desde la lectura, escribir solo las celdas literales de
     las filas nuevas (Año, Mes, Concepto Anterior, Especificación, Ciudad, Valor)
     y guardar.
  4. Verificar (con el libro aún bloqueado): releer el archivo desde disco; las
     filas nuevas deben coincidir y el resto del libro debe estar intacto. Si no,
     o si el guardado se interrumpe, se restaura el respaldo.
El respaldo solo se restaura si ESTA aplicación llegó a guardar y nadie modificó el
archivo después: nunca se sobrescriben cambios hechos por otras personas.
"""
from __future__ import annotations

import gc
import logging
import os
import re
import shutil
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from filelock import FileLock, Timeout

from .libro import (ArchivoNoEncontrado, ErrorLibro, EstructuraInvalida, abrir_libro, es_formula, firma,
                    huella_libro, leer_bytes, leer_tablas)

log = logging.getLogger(__name__)

# Encabezados esperados en la fila 1 de cada hoja de área (tablas Fact_*).
CAMPOS_ESCRITURA = {
    "anio": "Año",
    "mes": "Mes",
    "concepto_anterior": "Concepto Anterior",
    "especificacion": "Especificación",
    "ciudad": "Ciudad",
    "valor": "Valor",
}
CAMPOS_FORMULA = ("Ultimodía_mes", "Concepto Nuevo", "Tipo", "Unidad")
LARGO_MAXIMO_EXCEL = 218  # Excel no abre archivos cuya ruta completa supere este largo
FORMATO_PORCENTAJE = "#,##0.00"  # mismo formato de las filas históricas de porcentaje (fracción: 0,69)


class ArchivoEnUso(ErrorLibro):
    pass


class TablaLlena(ErrorLibro):
    pass


class ConflictoEscritura(ErrorLibro):
    pass


class VerificacionFallida(ErrorLibro):
    pass


@dataclass(frozen=True)
class Registro:
    anio: int
    mes: str
    concepto_nuevo: str
    concepto_anterior: str
    especificacion: str
    ciudad: str
    valor: int | float
    unidad: str

    def clave(self) -> tuple:
        return (_anio(self.anio), _norm(self.mes), _norm(self.concepto_anterior), _norm(self.especificacion), _norm(self.ciudad))


@dataclass
class Plan:
    ruta: Path
    hoja: str
    tabla: str
    columnas: dict[str, int]          # campo -> columna (base 1) a escribir
    columnas_formula: dict[str, int]  # encabezado -> columna con fórmula
    encabezados: list[str]
    fila_inicial: int
    fin_tabla: int
    registros: list[Registro]
    duplicados_libro: list[tuple[Registro, int]] = field(default_factory=list)  # (registro, fila existente)
    duplicados_lote: list[Registro] = field(default_factory=list)
    firma_base: str = ""              # huella del archivo usado para planificar
    firma_guardado: str = ""          # huella del archivo que ESTA app guardó (al verificar)
    guardado_intentado: bool = False  # True desde el momento en que se ordena guardar

    @property
    def fila_final(self) -> int:
        return self.fila_inicial + len(self.registros) - 1


@dataclass
class Resultado:
    fila_inicial: int
    fila_final: int
    respaldo: Path
    advertencias: list[str]


def _norm(v) -> str:
    return unicodedata.normalize("NFC", str(v)).strip().casefold() if v is not None else ""


def _anio(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return _norm(v)


_TEXTO_AMBIGUO = re.compile(r"^\s*([=+\-@]|[\d\s.,:/%$()\-eE]+$|(true|false|verdadero|falso)\s*$)", re.IGNORECASE)


def texto_seguro(valor):
    """Evita que Excel convierta un texto en número, fecha, lógico o fórmula ("001", "1/2", "1-2", "TRUE", "=x")."""
    if isinstance(valor, str) and _TEXTO_AMBIGUO.match(valor):
        return "'" + valor
    return valor


def _valor_excel(valor):
    """Valor a escribir por COM: textos protegidos y enteros fuera de 32 bits como decimal (Excel guarda decimales)."""
    if isinstance(valor, int) and not isinstance(valor, bool) and not -2**31 <= valor < 2**31:
        return float(valor)
    return texto_seguro(valor)


def _ruta_larga(ruta: Path) -> Path:
    """En Windows, antepone \\\\?\\ para superar el límite de 260 caracteres (MAX_PATH)."""
    texto = os.path.abspath(str(ruta))
    if os.name != "nt" or len(texto) < 240 or texto.startswith("\\\\?\\"):
        return ruta
    return Path("\\\\?\\UNC\\" + texto[2:] if texto.startswith("\\\\") else "\\\\?\\" + texto)


def dueno_archivo_excel(ruta: Path) -> str | None:
    """Si Excel tiene el libro abierto, existe '~$<nombre>'. Devuelve el usuario si se puede leer."""
    propietario = ruta.with_name("~$" + ruta.name)
    if not propietario.exists():
        return None
    try:
        datos = propietario.read_bytes()
        largo = datos[0]
        nombre = datos[1:1 + largo].decode("cp1252", errors="ignore").strip()
        return nombre or "otro usuario"
    except (OSError, IndexError):
        return "otro usuario"


# --------------------------------------------------------------------------- planificación

def planificar(ruta: Path, hoja: str, registros: list[Registro], datos: bytes | None = None) -> Plan:
    if not registros:
        raise ErrorLibro("No hay registros para guardar.")
    datos = datos if datos is not None else leer_bytes(ruta)

    tablas = [t for t in leer_tablas(datos).values() if t.hoja == hoja]
    libro = abrir_libro(datos, solo_valores=False)
    try:
        if hoja not in libro.sheetnames:
            raise EstructuraInvalida(f'La hoja "{hoja}" no existe en el libro.')
        ws = libro[hoja]
        # La tabla de hechos es la que empieza en la fila 1 de la hoja.
        tabla = next((t for t in tablas if t.limites[1] == 1), None)
        if tabla is None:
            raise EstructuraInvalida(f'La hoja "{hoja}" no tiene una tabla de Excel iniciando en la fila 1.')
        c1, _, c2, fin_tabla = tabla.limites

        max_fila = fin_tabla  # lo que haya debajo de la tabla (notas sueltas) no cuenta como datos
        filas = list(ws.iter_rows(min_row=1, max_row=max_fila, min_col=1, max_col=c2, values_only=True))
        encabezados = [str(v).strip() if v is not None else "" for v in filas[0]]
        indice = {nombre: i + 1 for i, nombre in enumerate(encabezados) if nombre}

        faltan = [n for n in list(CAMPOS_ESCRITURA.values()) + list(CAMPOS_FORMULA) if n not in indice]
        if faltan:
            raise EstructuraInvalida(f'La hoja "{hoja}" no tiene las columnas esperadas: {", ".join(faltan)}.')
        columnas = {campo: indice[nombre] for campo, nombre in CAMPOS_ESCRITURA.items()}
        columnas_formula = {nombre: indice[nombre] for nombre in CAMPOS_FORMULA}

        # Última fila con datos en cualquiera de las columnas que escribe la app.
        ultima = 1
        existentes: dict[tuple, int] = {}
        for n_fila, valores in enumerate(filas[1:], start=2):
            literales = {c: valores[i - 1] if i - 1 < len(valores) else None for c, i in columnas.items()}
            if any(v not in (None, "") for v in literales.values()):
                ultima = n_fila
                clave = (_anio(literales["anio"]), _norm(literales["mes"]), _norm(literales["concepto_anterior"]),
                         _norm(literales["especificacion"]), _norm(literales["ciudad"]))
                existentes.setdefault(clave, n_fila)

        fila_inicial = ultima + 1
        fila_final = ultima + len(registros)
        if fila_final > fin_tabla:
            raise TablaLlena(
                f'La tabla "{tabla.nombre}" (hoja "{hoja}") solo llega hasta la fila {fin_tabla} y se '
                f"necesitan filas hasta la {fila_final}. Amplíe la tabla en Excel antes de continuar.")

        # Las filas destino deben ser filas preparadas de la tabla (con fórmulas).
        for n_fila in range(fila_inicial, fila_final + 1):
            valores = filas[n_fila - 1] if n_fila - 1 < len(filas) else ()
            for nombre, col in columnas_formula.items():
                v = valores[col - 1] if col - 1 < len(valores) else None
                if not es_formula(v):
                    raise EstructuraInvalida(
                        f'La fila {n_fila} de "{hoja}" no tiene la fórmula de la columna "{nombre}". '
                        "Revise la tabla en Excel antes de continuar.")
    finally:
        libro.close()

    plan = Plan(ruta=ruta, hoja=hoja, tabla=tabla.nombre, columnas=columnas, columnas_formula=columnas_formula,
                encabezados=encabezados, fila_inicial=fila_inicial, fin_tabla=fin_tabla, registros=list(registros))
    vistos: set[tuple] = set()
    for r in registros:
        if r.clave() in existentes:
            plan.duplicados_libro.append((r, existentes[r.clave()]))
        if r.clave() in vistos:
            plan.duplicados_lote.append(r)
        vistos.add(r.clave())
    return plan


# --------------------------------------------------------------------------- motores

PROTECCION_ATRIBUTOS = ("AllowFormattingCells", "AllowFormattingColumns", "AllowFormattingRows",
                        "AllowInsertingColumns", "AllowInsertingRows", "AllowInsertingHyperlinks",
                        "AllowDeletingColumns", "AllowDeletingRows", "AllowSorting", "AllowFiltering",
                        "AllowUsingPivotTables")


def _proceso_activo(pid: int) -> bool:
    import win32api  # noqa: import tardío (Windows)
    import win32process
    try:
        h = win32api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    except Exception:  # noqa: BLE001 - el proceso ya no existe
        return False
    try:
        return win32process.GetExitCodeProcess(h) == 259  # STILL_ACTIVE
    finally:
        win32api.CloseHandle(h)


def _terminar_proceso(pid: int) -> None:
    """Termina SOLO la instancia de Excel creada por esta aplicación."""
    import win32api
    try:
        h = win32api.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        win32api.TerminateProcess(h, 1)
        win32api.CloseHandle(h)
        log.warning("Se forzó el cierre de la instancia de Excel (pid %s)", pid)
    except Exception:  # noqa: BLE001
        pass


class MotorXlwings:
    """Escribe con Excel (COM). Excel recalcula y guarda el libro conservando todo su contenido."""

    nombre = "xlwings"

    def __init__(self, limite_seg: int = 180):
        self.limite_seg = limite_seg  # si Excel se queda colgado (diálogo oculto), se termina esa instancia

    def aplicar(self, plan: Plan, clave_hoja: str, proteccion: str, verificar) -> list[str]:
        largo = len(os.path.abspath(str(plan.ruta)))
        if largo > LARGO_MAXIMO_EXCEL:
            raise ErrorLibro(f"La ruta del archivo de Excel es demasiado larga para Excel ({largo} caracteres; máximo "
                             f"{LARGO_MAXIMO_EXCEL}). Muévalo a una carpeta con una ruta más corta.")
        import pythoncom  # noqa: import tardío: solo existe en Windows
        import xlwings as xw

        pythoncom.CoInitialize()
        app = libro = ws = None
        pid = None
        vigilante = None
        try:
            app = xw.App(visible=False, add_book=False)
            pid = app.pid
            # más tiempo para envíos grandes (Excel escribe celda por celda)
            vigilante = threading.Timer(self.limite_seg + len(plan.registros), _terminar_proceso, (pid,))
            vigilante.daemon = True
            vigilante.start()
            app.display_alerts = False
            app.screen_updating = False
            app.api.EnableEvents = False  # la macro de validación mostraría ventanas ocultas
            try:
                app.api.AskToUpdateLinks = False
            except Exception:  # noqa: BLE001 - propiedad opcional según versión de Excel
                pass
            libro = app.books.open(str(plan.ruta), update_links=False, read_only=False,
                                   ignore_read_only_recommended=True, notify=False)
            if libro.api.ReadOnly:
                dueno = dueno_archivo_excel(plan.ruta)
                if dueno is None:  # nadie lo tiene abierto: es un problema de permisos o atributo de solo lectura
                    raise ErrorLibro("Excel abrió el archivo como solo lectura. Verifique que tenga permiso de escritura "
                                     "en la carpeta y que el archivo no esté marcado como de solo lectura.")
                raise ArchivoEnUso(f"El archivo está abierto por {dueno}. Pídale que lo cierre e intente de nuevo.")
            # Desde aquí nuestro Excel tiene el libro bloqueado: nadie más puede guardarlo.
            if firma(leer_bytes(plan.ruta)) != plan.firma_base:
                raise ConflictoEscritura("El archivo cambió mientras se preparaba el guardado. Intente de nuevo.")
            ws = libro.sheets[plan.hoja]

            actuales = ws.range((1, 1), (1, len(plan.encabezados))).value
            actuales = [str(v).strip() if v is not None else "" for v in (actuales if isinstance(actuales, list) else [actuales])]
            if actuales != plan.encabezados:
                raise ConflictoEscritura("La estructura de la hoja cambió mientras se preparaba el guardado. Intente de nuevo.")
            for fila in range(plan.fila_inicial, plan.fila_final + 1):
                for col in plan.columnas.values():
                    if ws.range((fila, col)).value not in (None, ""):
                        raise ConflictoEscritura(f"La fila {fila} ya tiene datos. Intente de nuevo.")

            opciones = None
            if ws.api.ProtectContents:
                opciones = {"DrawingObjects": bool(ws.api.ProtectDrawingObjects), "Contents": True,
                            "Scenarios": bool(ws.api.ProtectScenarios)}
                opciones.update({a: bool(getattr(ws.api.Protection, a)) for a in PROTECCION_ATRIBUTOS})
                seleccion = ws.api.EnableSelection
                try:
                    ws.api.Unprotect(Password=clave_hoja)
                except Exception as e:  # noqa: BLE001
                    raise ErrorLibro("No fue posible desproteger la hoja. Verifique clave_hoja en config/secretos.ini.") from e
            try:
                for i, reg in enumerate(plan.registros):
                    fila = plan.fila_inicial + i
                    for campo, col in plan.columnas.items():
                        ws.range((fila, col)).value = _valor_excel(getattr(reg, campo))
                    if reg.unidad == "Porcentaje":  # la fila preparada no muestra decimales (0,69 se vería 1)
                        ws.range((fila, plan.columnas["valor"])).number_format = FORMATO_PORCENTAJE
            finally:
                if opciones is not None:  # misma protección y mismas opciones que tenía
                    ws.api.Protect(clave_hoja, *[opciones[k] for k in ("DrawingObjects", "Contents", "Scenarios")],
                                   False, *[opciones[a] for a in PROTECCION_ATRIBUTOS])
                    ws.api.EnableSelection = seleccion
                elif proteccion == "siempre":
                    ws.api.Protect(Password=clave_hoja)

            plan.guardado_intentado = True
            libro.save()
            try:
                guardado = leer_bytes(plan.ruta)  # el libro sigue abierto (bloqueado) en nuestro Excel
            except ErrorLibro:
                guardado = None  # si la red no permite leerlo abierto, se verifica al cerrarlo
            if guardado is not None:
                return verificar(guardado)
        finally:
            ws = None
            if libro is not None:
                try:
                    libro.close()  # si no se guardó, cierra sin guardar (no hay escrituras parciales)
                except Exception:  # noqa: BLE001
                    log.exception("No se pudo cerrar el libro en Excel")
            libro = None
            if app is not None:
                try:
                    # Quit() directo: app.quit() de xlwings además fuerza el cierre de OTROS Excel sin ventana.
                    app.api.Quit()
                except Exception:  # noqa: BLE001
                    log.exception("Excel no respondió a Quit()")
            if vigilante is not None:  # se cancela después de cerrar: un diálogo oculto al cerrar también se corta
                vigilante.cancel()
            app = None
            gc.collect()  # liberar los objetos COM antes de CoUninitialize
            pythoncom.CoUninitialize()
            if pid is not None:
                for _ in range(50):
                    if not _proceso_activo(pid):
                        break
                    threading.Event().wait(0.2)
                else:
                    _terminar_proceso(pid)
        return verificar(leer_bytes(plan.ruta))


class MotorOpenpyxlPruebas:
    """SOLO PRUEBAS (sin Excel). Conserva VBA, tablas y protección, pero al guardar
    elimina los valores calculados en caché de todas las fórmulas del libro."""

    nombre = "openpyxl_pruebas"

    def aplicar(self, plan: Plan, clave_hoja: str, proteccion: str, verificar) -> list[str]:
        import warnings

        from openpyxl import load_workbook

        if dueno_archivo_excel(plan.ruta):
            raise ArchivoEnUso(f"El archivo está abierto en Excel por {dueno_archivo_excel(plan.ruta)}.")
        if plan.firma_base and firma(leer_bytes(plan.ruta)) != plan.firma_base:
            raise ConflictoEscritura("El archivo cambió mientras se preparaba el guardado. Intente de nuevo.")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            libro = load_workbook(plan.ruta, keep_vba=True)
        ws = libro[plan.hoja]
        actuales = [str(c.value).strip() if c.value is not None else "" for c in ws[1][:len(plan.encabezados)]]
        if actuales != plan.encabezados:
            raise ConflictoEscritura("La estructura de la hoja cambió mientras se preparaba el guardado.")
        for fila in range(plan.fila_inicial, plan.fila_final + 1):
            for col in plan.columnas.values():
                if ws.cell(fila, col).value not in (None, ""):
                    raise ConflictoEscritura(f"La fila {fila} ya tiene datos.")
        for i, reg in enumerate(plan.registros):
            for campo, col in plan.columnas.items():
                ws.cell(plan.fila_inicial + i, col).value = getattr(reg, campo)
            if reg.unidad == "Porcentaje":
                ws.cell(plan.fila_inicial + i, plan.columnas["valor"]).number_format = FORMATO_PORCENTAJE
        if proteccion == "siempre" and not ws.protection.sheet:
            ws.protection.set_password(clave_hoja)
            ws.protection.sheet = True
        tmp = plan.ruta.with_name(plan.ruta.name + ".tmp_guardado")
        try:
            libro.save(tmp)
            plan.guardado_intentado = True
            os.replace(tmp, plan.ruta)
        except PermissionError as e:
            raise ArchivoEnUso("El archivo está en uso por otro programa. Ciérrelo e intente de nuevo.") from e
        finally:
            if tmp.exists():
                tmp.unlink()
        return verificar(leer_bytes(plan.ruta))


MOTORES = {"xlwings": MotorXlwings, "openpyxl_pruebas": MotorOpenpyxlPruebas}


# --------------------------------------------------------------------------- orquestación

class EscritorExcel:
    def __init__(self, ruta: Path, motor: str, carpeta_respaldos: Path, espera_bloqueo_seg: int,
                 clave_hoja: str, proteccion: str):
        self.ruta = ruta
        self.motor = MOTORES[motor]()
        self.carpeta_respaldos = carpeta_respaldos
        self.espera = espera_bloqueo_seg
        self.clave_hoja = clave_hoja
        self.proteccion = proteccion
        self._lock_local = threading.Lock()

    @property
    def ruta_bloqueo(self) -> Path:
        return self.ruta.with_name(self.ruta.name + ".lock")

    def previsualizar(self, hoja: str, registros: list[Registro]) -> Plan:
        return planificar(self.ruta, hoja, registros)

    def _ocupado(self) -> ArchivoEnUso:
        return ArchivoEnUso(f"Otro usuario está guardando en este momento (esperé {self.espera} s). Intente de nuevo.")

    def guardar(self, hoja: str, registros: list[Registro], usuario: str) -> Resultado:
        if not self.ruta.exists():
            raise ArchivoNoEncontrado(f"No se encontró el archivo de Excel: {self.ruta}")
        if not self._lock_local.acquire(timeout=self.espera):
            raise self._ocupado()
        try:
            with FileLock(str(self.ruta_bloqueo), timeout=self.espera):
                return self._guardar_bloqueado(hoja, registros, usuario)
        except Timeout as e:
            raise self._ocupado() from e
        finally:
            self._lock_local.release()

    def _guardar_bloqueado(self, hoja: str, registros: list[Registro], usuario: str) -> Resultado:
        datos = leer_bytes(self.ruta)
        plan = planificar(self.ruta, hoja, registros, datos)
        plan.firma_base = firma(datos)
        huella_antes = huella_libro(datos, excluir=(hoja, plan.fila_inicial, plan.fila_final))
        respaldo = self._respaldar(usuario, datos)
        log.info("Guardando %d registro(s) en '%s' filas %d-%d (usuario=%s, motor=%s, respaldo=%s)",
                 len(registros), hoja, plan.fila_inicial, plan.fila_final, usuario, self.motor.nombre, respaldo.name)

        def verificar(datos_guardados: bytes) -> list[str]:
            plan.firma_guardado = firma(datos_guardados)
            try:
                return self._verificar(plan, datos_guardados, huella_antes)
            except VerificacionFallida:
                raise
            except Exception as e:  # noqa: BLE001 - cualquier fallo al verificar = no confirmado
                log.exception("Error al verificar el guardado")
                raise VerificacionFallida("No se pudo verificar el guardado.") from e

        try:
            advertencias = self.motor.aplicar(plan, self.clave_hoja, self.proteccion, verificar)
        except Exception as e:
            # Solo se restaura si ESTA app llegó a guardar y el archivo cambió (y no por otra persona).
            if plan.guardado_intentado and self._restaurar(respaldo, plan):
                if isinstance(e, VerificacionFallida):
                    raise VerificacionFallida(
                        "La verificación posterior al guardado falló y se restauró la copia de seguridad. "
                        "No se guardó ningún registro. Detalle en el log.") from e
                raise ErrorLibro("El guardado se interrumpió y se restauró la copia de seguridad. "
                                 "No se guardó ningún registro. Intente de nuevo.") from e
            raise
        log.info("Guardado verificado: '%s' filas %d-%d", hoja, plan.fila_inicial, plan.fila_final)
        return Resultado(plan.fila_inicial, plan.fila_final, respaldo, advertencias)

    def _respaldar(self, usuario: str, datos: bytes) -> Path:
        """Guarda exactamente el contenido planificado (no una copia posterior del archivo)."""
        marca = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        destino = self.carpeta_respaldos / f"{self.ruta.stem}_{marca}_{usuario}{self.ruta.suffix}"
        try:
            self.carpeta_respaldos.mkdir(parents=True, exist_ok=True)
            _ruta_larga(destino).write_bytes(datos)
            copia = _ruta_larga(destino).read_bytes()
        except OSError as e:
            raise ErrorLibro(f"No se pudo crear la copia de seguridad en {self.carpeta_respaldos} "
                             f"({e.strerror or e}). No se guardó nada.") from e
        if copia != datos:
            raise ErrorLibro("El respaldo no se creó correctamente; no se guardó nada.")
        return destino

    def _restaurar(self, respaldo: Path, plan: Plan) -> bool:
        """Reemplazo atómico: copia temporal junto al libro y luego os.replace.

        Devuelve False si no hace falta (el archivo sigue igual que antes de guardar). No restaura si el archivo
        ya no es el que guardó ESTA app (otra persona lo modificó después): eso borraría sus cambios.
        """
        try:
            actual = firma(leer_bytes(self.ruta))
        except ErrorLibro:
            actual = None  # ausente o ilegible (guardado interrumpido): se intenta restaurar
        if actual == plan.firma_base:
            return False
        if actual is not None and plan.firma_guardado and actual != plan.firma_guardado:
            log.error("No se restauró %s: el archivo fue modificado por otra persona después del guardado", respaldo)
            raise ErrorLibro("El guardado no se pudo confirmar y el archivo fue modificado después por otra persona, "
                             "por eso no se restauró la copia de seguridad. Avise al administrador del formulario "
                             f"(respaldo: {respaldo.name}).")
        tmp = self.ruta.with_name(self.ruta.name + ".tmp_restaurar")
        try:
            shutil.copyfile(_ruta_larga(respaldo), tmp)
            os.replace(tmp, self.ruta)
            log.error("Se restauró el respaldo %s", respaldo)
            return True
        except OSError as e:
            log.exception("No se pudo restaurar el respaldo")
            raise ErrorLibro("El guardado falló y no se pudo restaurar automáticamente la copia de seguridad. "
                             f"Avise al administrador del formulario (respaldo: {respaldo}).") from e
        finally:
            if tmp.exists():
                tmp.unlink()

    def _verificar(self, plan: Plan, datos: bytes, huella_antes: dict[str, str]) -> list[str]:
        problemas: list[str] = []
        max_col = max(plan.columnas.values())
        libro = abrir_libro(datos, solo_valores=False)
        try:
            filas = list(libro[plan.hoja].iter_rows(min_row=plan.fila_inicial, max_row=plan.fila_final,
                                                    min_col=1, max_col=max_col, values_only=True))
            for i, reg in enumerate(plan.registros):
                fila = plan.fila_inicial + i
                valores = filas[i] if i < len(filas) else ()
                for campo, col in plan.columnas.items():
                    real = valores[col - 1] if col - 1 < len(valores) else None
                    esperado = getattr(reg, campo)
                    iguales = (abs(float(real) - float(esperado)) < 1e-9) if isinstance(esperado, (int, float)) \
                        and isinstance(real, (int, float)) else real == esperado
                    if not iguales:
                        problemas.append(f"fila {fila}, {CAMPOS_ESCRITURA[campo]}: esperado {esperado!r}, quedó {real!r}")
        finally:
            libro.close()

        huella_despues = huella_libro(datos, excluir=(plan.hoja, plan.fila_inicial, plan.fila_final))
        alteradas = [h for h in huella_antes if huella_antes[h] != huella_despues.get(h)]
        if alteradas:
            problemas.append(f"datos existentes alterados en: {', '.join(alteradas)}")
        if problemas:
            log.error("Verificación fallida: %s", "; ".join(problemas))
            raise VerificacionFallida("; ".join(problemas))

        advertencias: list[str] = []
        if self.motor.nombre == "xlwings":  # Excel recalculó: las fórmulas deben resolver el concepto
            libro = abrir_libro(datos, solo_valores=True)
            try:
                col_nuevo = plan.columnas_formula["Concepto Nuevo"]
                filas = list(libro[plan.hoja].iter_rows(min_row=plan.fila_inicial, max_row=plan.fila_final,
                                                        min_col=col_nuevo, max_col=col_nuevo, values_only=True))
                for i, reg in enumerate(plan.registros):
                    calculado = filas[i][0] if i < len(filas) and filas[i] else None
                    if _norm(calculado) != _norm(reg.concepto_nuevo):
                        advertencias.append(
                            f"Fila {plan.fila_inicial + i}: la fórmula 'Concepto Nuevo' devolvió {calculado!r}.")
            finally:
                libro.close()
            for a in advertencias:
                log.warning(a)
        return advertencias

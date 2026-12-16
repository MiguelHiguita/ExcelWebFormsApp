"""Lectura del libro sin modificarlo.

El archivo se lee completo a memoria y se procesa desde allí: así el archivo
en la unidad de red queda abierto el menor tiempo posible y nunca se bloquea.
"""
from __future__ import annotations

import hashlib
import io
import posixpath
import warnings
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}


class ErrorLibro(Exception):
    """Error con mensaje apto para mostrar al usuario."""


class ArchivoNoEncontrado(ErrorLibro):
    pass


class EstructuraInvalida(ErrorLibro):
    pass


@dataclass(frozen=True)
class InfoTabla:
    nombre: str
    hoja: str
    ref: str

    @property
    def limites(self) -> tuple[int, int, int, int]:
        """(col_min, fila_min, col_max, fila_max), base 1."""
        return range_boundaries(self.ref)


def leer_bytes(ruta: Path) -> bytes:
    try:
        return ruta.read_bytes()
    except FileNotFoundError as e:
        raise ArchivoNoEncontrado(f"No se encontró el archivo de Excel: {ruta}") from e
    except PermissionError as e:
        if getattr(e, "winerror", None) in (32, 33):  # otro programa lo tiene abierto en este instante
            raise ErrorLibro("El archivo de Excel está siendo usado por otro programa. Intente de nuevo.") from e
        raise ErrorLibro(f"Sin permiso para leer el archivo de Excel: {ruta}") from e
    except OSError as e:  # red/VPN caída u otro error de acceso
        raise ErrorLibro(f"No se pudo leer el archivo de Excel (verifique la conexión a la red o VPN): {ruta}") from e


_ERRORES_LECTURA = (zipfile.BadZipFile, KeyError, ET.ParseError, ValueError, EOFError)


def _libro_ilegible(e: Exception) -> ErrorLibro:
    return ErrorLibro("El archivo de Excel no se pudo leer (puede estar guardándose en este momento o estar dañado). "
                      f"Intente de nuevo en unos segundos. Detalle: {type(e).__name__}")


def firma(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def abrir_libro(datos: bytes, solo_valores: bool):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # avisos de openpyxl sobre extensiones no soportadas
        try:
            return load_workbook(io.BytesIO(datos), read_only=True, data_only=solo_valores, keep_links=False)
        except _ERRORES_LECTURA as e:
            raise _libro_ilegible(e) from e


def _resolver(base: str, destino: str) -> str:
    """Ruta de una parte del paquete; los destinos absolutos ("/xl/...") parten de la raíz."""
    if destino.startswith("/"):
        return destino.lstrip("/")
    return posixpath.normpath(posixpath.join(base, destino))


def leer_tablas(datos: bytes) -> dict[str, InfoTabla]:
    """Lee las tablas de Excel (ListObjects) y la hoja a la que pertenecen, desde el XML."""
    tablas: dict[str, InfoTabla] = {}
    try:
        return _leer_tablas(datos, tablas)
    except (*_ERRORES_LECTURA, AttributeError, TypeError) as e:
        raise _libro_ilegible(e) from e


def _leer_tablas(datos: bytes, tablas: dict[str, InfoTabla]) -> dict[str, InfoTabla]:
    with zipfile.ZipFile(io.BytesIO(datos)) as z:
        libro = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        destino = {r.get("Id"): r.get("Target") for r in rels.findall("rel:Relationship", NS)}
        for hoja in libro.find("m:sheets", NS).findall("m:sheet", NS):
            nombre_hoja = hoja.get("name")
            ruta_hoja = _resolver("xl", destino[hoja.get(f"{{{NS['r']}}}id")])
            ruta_rels = posixpath.join(posixpath.dirname(ruta_hoja), "_rels", posixpath.basename(ruta_hoja) + ".rels")
            if ruta_rels not in z.namelist():
                continue
            for r in ET.fromstring(z.read(ruta_rels)).findall("rel:Relationship", NS):
                if not r.get("Type", "").endswith("/table"):
                    continue
                ruta_tabla = _resolver(posixpath.dirname(ruta_hoja), r.get("Target"))
                t = ET.fromstring(z.read(ruta_tabla))
                tablas[t.get("name")] = InfoTabla(nombre=t.get("name"), hoja=nombre_hoja, ref=t.get("ref"))
    return tablas


def leer_tabla(libro, info: InfoTabla) -> list[dict]:
    """Filas de una tabla como diccionarios {encabezado: valor}."""
    c1, f1, c2, f2 = info.limites
    ws = libro[info.hoja]
    filas = list(ws.iter_rows(min_row=f1, max_row=f2, min_col=c1, max_col=c2, values_only=True))
    if not filas:
        return []
    encabezados = [str(h).strip() if h is not None else "" for h in filas[0]]
    return [dict(zip(encabezados, fila)) for fila in filas[1:]]


def es_formula(valor) -> bool:
    return (isinstance(valor, str) and valor.startswith("=")) or isinstance(valor, (ArrayFormula, DataTableFormula))


def huella_libro(datos: bytes, excluir: tuple[str, int, int] | None = None) -> dict[str, str]:
    """Huella por hoja de todos los datos del libro.

    - Celdas con valor literal: se incluye el valor exacto.
    - Celdas con fórmula: se incluye solo la marca "fórmula" (Excel puede
      reescribir el texto de una fórmula al guardar sin cambiar su contenido).
    `excluir` = (hoja, fila_inicial, fila_final): filas que se van a escribir.
    Sirve para comprobar que la escritura no alteró ningún otro dato.
    """
    resultado: dict[str, str] = {}
    libro = abrir_libro(datos, solo_valores=False)
    try:
        for ws in libro.worksheets:
            h = hashlib.sha256()
            for fila in ws.iter_rows():
                for celda in fila:
                    valor = getattr(celda, "value", None)
                    if valor is None or not hasattr(celda, "row"):
                        continue
                    if excluir and ws.title == excluir[0] and excluir[1] <= celda.row <= excluir[2]:
                        continue
                    token = "=F" if es_formula(valor) else repr(valor)
                    h.update(f"{celda.coordinate}\x1f{token}\x1e".encode())
            resultado[ws.title] = h.hexdigest()
    finally:
        libro.close()
    return resultado

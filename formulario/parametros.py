"""Parámetros del formulario leídos de la hoja "Parámetros" del libro.

Se usan las tablas con nombre de Excel (no posiciones de columna), así que
insertar o mover columnas en la hoja no rompe la aplicación. Los datos se
recargan automáticamente cuando el archivo cambia.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .excel.libro import EstructuraInvalida, abrir_libro, leer_bytes, leer_tabla, leer_tablas

log = logging.getLogger(__name__)

MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio",
         "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
UNIDADES = ("Cantidad", "Pesos", "Porcentaje", "Toneladas")
NO_APLICA = "No aplica"


@dataclass(frozen=True)
class Concepto:
    nuevo: str      # nombre que ve el usuario
    anterior: str   # clave que usan las fórmulas BUSCARV (columna D)
    unidad: str


@dataclass(frozen=True)
class ParametrosArea:
    conceptos: list[Concepto]
    especificaciones: list[str]
    ciudades: list[str]

    def concepto(self, nombre: str) -> Concepto | None:
        return next((c for c in self.conceptos if c.nuevo == nombre), None)


def _lista_unica(valores) -> list:
    vistos, salida = set(), []
    for v in valores:
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        if v not in vistos:
            vistos.add(v)
            salida.append(v)
    return salida


def _no_aplica_primero(valores: list) -> list:
    return sorted(valores, key=lambda x: x != NO_APLICA)  # orden estable, igual que la versión anterior


class RepositorioParametros:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._cache: dict[str, ParametrosArea] = {}
        self._marca: tuple[float, int] | None = None
        self._lock = threading.Lock()

    def _marca_archivo(self) -> tuple[float, int]:
        st = self.cfg.ruta_excel.stat()
        return (st.st_mtime, st.st_size)

    def obtener(self, area: str) -> ParametrosArea:
        with self._lock:
            try:
                marca = self._marca_archivo()
            except FileNotFoundError:
                marca = None
            if marca is None or marca != self._marca or not self._cache:
                self._cache = self._cargar()
                self._marca = marca
            if area not in self._cache:
                raise EstructuraInvalida(f'El área "{area}" no está configurada.')
            return self._cache[area]

    def _cargar(self) -> dict[str, ParametrosArea]:
        datos = leer_bytes(self.cfg.ruta_excel)
        tablas = leer_tablas(datos)
        libro = abrir_libro(datos, solo_valores=True)
        try:
            def tabla(nombre: str) -> list[dict]:
                if nombre not in tablas:
                    raise EstructuraInvalida(f'No existe la tabla "{nombre}" en el libro de Excel.')
                return leer_tabla(libro, tablas[nombre])

            def columna(nombre_tabla: str) -> list:
                filas = tabla(nombre_tabla)
                return [next(iter(f.values())) for f in filas] if filas else []

            especificaciones = _no_aplica_primero(_lista_unica(columna(self.cfg.tabla_especificaciones)))
            ciudades = _no_aplica_primero(_lista_unica(columna(self.cfg.tabla_ciudades)))

            resultado: dict[str, ParametrosArea] = {}
            for area in self.cfg.areas.values():
                conceptos: list[Concepto] = []
                vistos: set[str] = set()
                for fila in tabla(area.tabla_conceptos):
                    nuevo, anterior, unidad = fila.get("Concepto Nuevo"), fila.get("Concepto Anterior"), fila.get("Unidad")
                    if nuevo is None or (isinstance(nuevo, str) and not nuevo.strip()):
                        continue
                    if nuevo in vistos:
                        previo = next(c for c in conceptos if c.nuevo == nuevo)
                        if previo.unidad != unidad:
                            log.warning('Concepto "%s" (%s) tiene unidades distintas en Parámetros: %s / %s',
                                        nuevo, area.nombre, previo.unidad, unidad)
                        continue
                    vistos.add(nuevo)
                    conceptos.append(Concepto(nuevo=str(nuevo), anterior=str(anterior if anterior is not None else nuevo),
                                              unidad=str(unidad or "")))
                resultado[area.nombre] = ParametrosArea(conceptos, especificaciones, ciudades)
            return resultado
        finally:
            libro.close()

def anios_disponibles(anio_actual: int) -> list[int]:
    return [anio_actual - 2, anio_actual - 1, anio_actual]

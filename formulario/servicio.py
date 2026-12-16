"""Reglas de negocio: validación de filas del formulario y armado de registros."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date

from .excel.escritura import Registro
from .parametros import MESES, UNIDADES, ParametrosArea, anios_disponibles

MAX_FILAS_POR_ENVIO = 300
UNIDADES_ENTERAS = ("Cantidad", "Pesos")
VALOR_MAXIMO = 1e15                         # más allá Excel pierde precisión (15 dígitos)
_NUMERO = re.compile(r"-?\d+(?:\.\d+)?")    # mismo formato que acepta el navegador (coma o punto decimal)


@dataclass
class ErrorValidacion:
    fila: int          # 1 = primera fila del formulario
    mensaje: str


def _numero(valor, unidad: str) -> int | float:
    if isinstance(valor, bool) or valor is None:
        raise ValueError("Ingrese un valor numérico")
    if isinstance(valor, str):
        texto = valor.strip().replace(" ", "")
        if not texto:
            raise ValueError("Ingrese un valor numérico")
        texto = texto.replace(",", ".")
        if not _NUMERO.fullmatch(texto):  # rechaza "1e3", "1_000", "inf", "1.000.000"
            raise ValueError("Ingrese un valor numérico")
        numero = float(texto)
    elif isinstance(valor, (int, float)):
        numero = float(valor)
    else:
        raise ValueError("Ingrese un valor numérico")
    if math.isnan(numero) or math.isinf(numero):
        raise ValueError("Ingrese un valor numérico")
    if abs(numero) >= VALOR_MAXIMO:
        raise ValueError("Ingrese un valor numérico menor a 1.000.000.000.000.000")
    if unidad in UNIDADES_ENTERAS:
        if not numero.is_integer():
            raise ValueError(f"Solo se permiten números enteros para {unidad}")
        return int(numero)
    return numero


def validar_filas(filas: list[dict], params: ParametrosArea, hoy: date | None = None
                  ) -> tuple[list[Registro], list[ErrorValidacion]]:
    """Convierte las filas enviadas por el navegador en registros válidos (validación del servidor)."""
    hoy = hoy or date.today()
    errores: list[ErrorValidacion] = []
    registros: list[Registro] = []
    if not isinstance(filas, list) or not filas:
        return [], [ErrorValidacion(0, "Seleccione al menos un concepto.")]
    if len(filas) > MAX_FILAS_POR_ENVIO:
        return [], [ErrorValidacion(0, f"Máximo {MAX_FILAS_POR_ENVIO} registros por envío.")]

    anios = anios_disponibles(hoy.year)
    for n, fila in enumerate(filas, start=1):
        if not isinstance(fila, dict):
            errores.append(ErrorValidacion(n, "Fila inválida"))
            continue
        concepto = params.concepto(str(fila.get("concepto", "")))
        if concepto is None:
            errores.append(ErrorValidacion(n, "Concepto no válido para su área"))
            continue
        if concepto.unidad not in UNIDADES:
            errores.append(ErrorValidacion(n, f'El concepto "{concepto.nuevo}" no tiene una unidad reconocida '
                                              f'({concepto.unidad or "vacía"}). Revise la hoja Parámetros.'))
            continue
        anio = fila.get("anio")
        try:  # solo enteros exactos: 2025.9 o True no son años válidos
            anio = int(str(anio).strip()) if not isinstance(anio, bool) else None
        except ValueError:
            anio = None
        if anio not in anios:
            errores.append(ErrorValidacion(n, "Año no válido"))
            continue
        mes = fila.get("mes")
        if mes not in MESES:
            errores.append(ErrorValidacion(n, "Mes no válido"))
            continue
        especificacion = fila.get("especificacion")
        if especificacion not in params.especificaciones:
            errores.append(ErrorValidacion(n, "Especificación no válida"))
            continue
        ciudad = fila.get("ciudad")
        if ciudad not in params.ciudades:
            errores.append(ErrorValidacion(n, "Ciudad no válida"))
            continue
        try:
            valor = _numero(fila.get("valor"), concepto.unidad)
        except ValueError as e:
            msg = str(e) if "entero" in str(e) or "Ingrese" in str(e) else "Ingrese un valor numérico"
            errores.append(ErrorValidacion(n, msg))
            continue
        if concepto.unidad == "Porcentaje":  # el libro guarda fracciones (68,5 % -> 0,685), como el histórico
            valor = round(valor / 100, 12)
        registros.append(Registro(anio=anio, mes=mes.lower(),  # el libro usa "enero", "febrero"...
                                  concepto_nuevo=concepto.nuevo,
                                  concepto_anterior=concepto.anterior, especificacion=especificacion,
                                  ciudad=ciudad, valor=valor, unidad=concepto.unidad))
    return registros, errores

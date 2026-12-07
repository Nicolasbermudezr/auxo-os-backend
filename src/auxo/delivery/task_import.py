"""Lectura de tareas desde una hoja de cálculo (Excel o Google Sheets) para cargarlas al tablero.

Acepta el texto de un CSV exportado (separado por coma o punto y coma, como lo guarda Excel en español) o las
celdas copiadas y pegadas desde la hoja (separadas por tabulador). Funciones puras: no tocan la base de datos;
la validación contra el proyecto (responsables, funcionalidades) está en `services.import_tasks`.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from auxo.delivery.models import Feature, Task

MAX_IMPORT_ROWS = 200
MAX_IMPORT_CHARS = 200_000

# Columnas de la plantilla, en orden. La primera fila de la hoja debe traer estos encabezados (o un alias).
TEMPLATE_COLUMNS = ["Título", "Descripción", "Responsable", "Prioridad", "Fecha límite", "Estado", "Funcionalidad"]

_ALIASES: dict[str, str] = {
    "titulo": "title",
    "tarea": "title",
    "title": "title",
    "nombre": "title",
    "descripcion": "description",
    "detalle": "description",
    "description": "description",
    "responsable": "assignee",
    "asignado": "assignee",
    "asignadoa": "assignee",
    "correoresponsable": "assignee",
    "correo": "assignee",
    "email": "assignee",
    "assignee": "assignee",
    "prioridad": "priority",
    "priority": "priority",
    "fechalimite": "due_date",
    "fechadeentrega": "due_date",
    "vence": "due_date",
    "vencimiento": "due_date",
    "duedate": "due_date",
    "estado": "status",
    "columna": "status",
    "status": "status",
    "funcionalidad": "feature",
    "feature": "feature",
}


def normalize(value: str) -> str:
    """Minúsculas, sin tildes ni signos: «Fecha límite» → «fechalimite»."""
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", plain.lower())


def _choices(model_choices: list[tuple[str, str]], extra: dict[str, str]) -> dict[str, str]:
    table = {normalize(code): code for code, _ in model_choices}
    table.update({normalize(label): code for code, label in model_choices})
    table.update(extra)
    return table


_PRIORITIES = _choices(Feature.Priority.choices, {"normal": "MEDIUM", "critica": "URGENT"})
_STATUSES = _choices(Task.Status.choices, {"pendiente": "TODO", "enprogreso": "IN_PROGRESS", "terminada": "DONE"})

_DATE_PATTERNS = [
    (re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$"), ("y", "m", "d")),
    (re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$"), ("d", "m", "y")),  # Formato colombiano: día/mes/año.
]


@dataclass
class ParsedRow:
    line: int  # Fila de la hoja (1 = encabezados), para que el usuario la encuentre.
    title: str = ""
    description: str = ""
    assignee_text: str = ""
    priority: str = Feature.Priority.MEDIUM
    due_date: date | None = None
    status: str = Task.Status.TODO
    feature_text: str = ""
    errors: list[str] = field(default_factory=list)


class SheetError(ValueError):
    """La hoja completa no se puede leer (no es un problema de una fila)."""


def _delimiter(header: str) -> str:
    if "\t" in header:
        return "\t"
    return ";" if header.count(";") > header.count(",") else ","


def parse_date(raw: str) -> date | None:
    """Acepta AAAA-MM-DD y DD/MM/AAAA. Lanza ValueError si el texto no es una fecha."""
    for pattern, order in _DATE_PATTERNS:
        match = pattern.match(raw)
        if match:
            parts = dict(zip(order, (int(g) for g in match.groups()), strict=True))
            return date(parts["y"], parts["m"], parts["d"])
    raise ValueError(raw)


def parse_sheet(text: str) -> list[ParsedRow]:
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise SheetError("La hoja está vacía.")
    if len(text) > MAX_IMPORT_CHARS:
        raise SheetError("La hoja es demasiado grande (máx. 200.000 caracteres).")
    text = text.lstrip("\n")
    header_line, _, rest = text.partition("\n")
    delimiter = _delimiter(header_line)
    offset = 0
    if normalize(header_line).startswith("sep") and len(header_line.strip()) == 5:
        # Línea «sep=;» que algunos Excel agregan para fijar el separador.
        delimiter, text, offset = header_line.strip()[4], rest, 1
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = next(reader)
    except (StopIteration, csv.Error) as exc:
        raise SheetError("No se pudo leer la fila de encabezados.") from exc

    columns: dict[int, str] = {}
    unknown: list[str] = []
    for index, name in enumerate(header):
        key = _ALIASES.get(normalize(name))
        if key is None:
            if name.strip():
                unknown.append(name.strip())
            continue
        if key in columns.values():
            raise SheetError(f"La columna «{name.strip()}» está repetida.")
        columns[index] = key
    if "title" not in columns.values():
        raise SheetError(
            "Falta la columna «Título». La primera fila debe traer los encabezados de la plantilla: "
            + ", ".join(TEMPLATE_COLUMNS)
            + (f". Columnas no reconocidas: {', '.join(unknown)}." if unknown else ".")
        )

    rows: list[ParsedRow] = []
    try:
        for cells in reader:
            line = reader.line_num + offset
            if not any(c.strip() for c in cells):
                continue  # Las filas vacías (frecuentes al final de la hoja) se ignoran.
            if len(rows) == MAX_IMPORT_ROWS:
                raise SheetError(f"Máximo {MAX_IMPORT_ROWS} tareas por carga; divide la hoja.")
            row = ParsedRow(line=line)
            for index, key in columns.items():
                _apply(row, key, cells[index].strip() if index < len(cells) else "")
            rows.append(row)
    except csv.Error as exc:
        raise SheetError(f"Formato inválido cerca de la fila {reader.line_num}: revisa las comillas.") from exc
    if not rows:
        raise SheetError("La hoja solo tiene encabezados; agrega al menos una tarea.")
    return rows


def _apply(row: ParsedRow, key: str, value: str) -> None:
    if key == "title":
        row.title = " ".join(value.split())
        if len(row.title) < 2:
            row.errors.append("El título es obligatorio (mín. 2 caracteres).")
        elif len(row.title) > 200:
            row.errors.append("El título supera 200 caracteres.")
    elif key == "description":
        row.description = value
        if len(value) > 5000:
            row.errors.append("La descripción supera 5.000 caracteres.")
    elif key == "assignee":
        row.assignee_text = value
    elif key == "priority" and value:
        code = _PRIORITIES.get(normalize(value))
        if code is None:
            row.errors.append(f"Prioridad «{value}» no válida (Baja, Media, Alta o Urgente).")
        else:
            row.priority = code
    elif key == "due_date" and value:
        try:
            row.due_date = parse_date(value)
        except ValueError:
            row.errors.append(f"Fecha «{value}» no válida (usa DD/MM/AAAA o AAAA-MM-DD).")
    elif key == "status" and value:
        code = _STATUSES.get(normalize(value))
        if code is None:
            row.errors.append(f"Estado «{value}» no válido (Por hacer, En curso, En revisión o Hecho).")
        else:
            row.status = code
    elif key == "feature":
        row.feature_text = value


def feature_number(raw: str) -> int:
    """«3», «#3» o «F3» → 3. Lanza ValueError si no es un número de funcionalidad."""
    match = re.fullmatch(r"(?:#|f|F)?\s*(\d{1,6})", raw)
    if match is None:
        raise ValueError(raw)
    return int(match.group(1))

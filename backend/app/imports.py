import csv
import io
import os
from pathlib import PureWindowsPath

import simplejson
from fastapi import HTTPException

LIMIT = int(os.getenv("MAX_IMPORT_MB", "5"))
if not 1 <= LIMIT <= 20:
    raise ValueError("MAX_IMPORT_MB must be between 1 and 20")
MAX_BYTES = LIMIT * 1024**2
csv.field_size_limit(MAX_BYTES)


def invalid(message):
    raise HTTPException(422, message)


def validate_columns(columns):
    if not columns or any(not key.strip() for key in columns):
        invalid("У каждого столбца должно быть название.")
    if len(set(columns)) != len(columns):
        invalid("Названия столбцов не должны повторяться.")


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        invalid("В JSON повторяется название поля.")
    return result


def parse_json(text):
    try:
        rows = simplejson.loads(text, object_pairs_hook=unique_object, use_decimal=True,
                                allow_nan=False)
    except (ValueError, RecursionError, ArithmeticError):
        invalid("Некорректный JSON. Проверьте кавычки, числа и скобки.")
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        invalid("Ожидается непустой массив JSON-объектов.")
    columns = list(rows[0])
    validate_columns(columns)
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.keys() != rows[0].keys():
            invalid(f"Объект №{index} должен содержать те же поля, что и первый.")
    return columns, rows


def parse_csv(text):
    quoted = False
    commas = semicolons = 0
    for char in text:
        if char == '"':
            quoted = not quoted
        elif not quoted:
            if char in "\r\n":
                break
            commas += char == ","
            semicolons += char == ";"
    delimiter = ";" if semicolons > commas else ","
    quoted = False
    previous = "\n"
    for char in text:
        if char == '"':
            if not quoted and previous not in (delimiter, "\n", "\r", '"'):
                invalid("Кавычки внутри поля CSV нужно экранировать.")
            quoted = not quoted
        previous = char
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        columns = next(reader, [])
        validate_columns(columns)
        rows = []
        for values in reader:
            if len(values) != len(columns):
                invalid(f"Строка {reader.line_num}. Ожидалось полей — {len(columns)}, получено — {len(values)}.")
            rows.append(dict(zip(columns, values)))
    except csv.Error:
        invalid(f"Некорректный CSV около строки {reader.line_num}. Проверьте кавычки.")
    if not rows:
        invalid("После заголовка CSV нет строк данных.")
    return columns, rows


def parse_file(filename, content, name, description):
    path = PureWindowsPath(filename)
    kind = path.suffix.lower().lstrip(".")
    if kind not in ("csv", "json"):
        raise HTTPException(415, "Выберите файл CSV или JSON.")
    if len(content) > MAX_BYTES:
        raise HTTPException(413, f"Размер файла превышает {LIMIT} МиБ.")
    title = name.strip() or path.stem.strip()
    if not title or len(title) > 255:
        invalid("Название должно содержать от 1 до 255 символов.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        invalid("Сохраните файл в кодировке UTF-8.")
    if not text.strip():
        invalid("Файл пуст.")
    if "\x00" in text + title + description + path.name:
        invalid("Файл или описание содержит нулевой символ.")
    columns, rows = parse_csv(text) if kind == "csv" else parse_json(text)
    details = dict(operation="import", filename=path.name, format=kind,
                   rows=len(rows), columns=len(columns))
    return title, columns, rows, details

from datetime import datetime
from uuid import UUID

import psycopg
import simplejson
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from app.database import save_version
from app.imports import LIMIT, MAX_BYTES, invalid, parse_file, unique_object

router = APIRouter(prefix="/api/datasets", tags=["Наборы данных"],
                   responses={503: {"description": "База данных недоступна"}})


class Dataset(BaseModel):
    id: UUID
    name: str
    description: str
    columns: list[str]
    created_at: datetime
    updated_at: datetime
    row_count: int
    column_count: int
    version_count: int
    revision: str


class Row(BaseModel):
    row_id: UUID
    row_position: int
    data: dict
    revision: str
    json_values: dict[str, str]


class Page(BaseModel):
    items: list[Row]
    page: int
    page_size: int
    total: int


METADATA = """
    SELECT d.*, encode(sha256(uuid_send(d.id) || timestamptz_send(d.updated_at)), 'hex') AS revision,
           jsonb_array_length(d.columns) AS column_count,
           (SELECT count(*) FROM dataset_rows r WHERE r.dataset_id=d.id) AS row_count,
           (SELECT count(*) FROM versions v WHERE v.dataset_id=d.id AND v.sealed_at IS NOT NULL) AS version_count
    FROM datasets d
"""


def connect():
    return psycopg.connect(connect_timeout=3, row_factory=dict_row)


def metadata(db, dataset_id):
    dataset = db.execute(METADATA + " WHERE d.id=%s", (dataset_id,)).fetchone()
    if not dataset:
        raise HTTPException(404, "Набор данных не найден.")
    return dataset


async def check_form(request: Request):
    form = await request.form()
    if len(form.multi_items()) != len(form):
        invalid("Передайте один файл и не повторяйте поля формы.")
    if set(form) - {"file", "name", "description"} or request.query_params:
        invalid("Лишние поля при импорте. Разрешены только файл, название и описание.")


@router.post("/import", dependencies=[Depends(check_form)], status_code=201, response_model=Dataset,
             summary="Импортировать таблицу CSV или JSON",
             response_description="Набор сохранён вместе со строками, версией v1 (Snapshot) и записями журнала",
             responses={413: {"description": "Превышен размер файла"},
                        415: {"description": "Формат не поддерживается"},
                        422: {"description": "Ошибка структуры или параметров"},
                        500: {"description": "Не удалось сохранить исходную версию набора"}})
def import_dataset(
    file: UploadFile = File(description=f"CSV или массив объектов JSON в UTF-8, до {LIMIT} МиБ"),
    name: str = Form("", description="По умолчанию имя файла без расширения"),
    description: str = Form("", description="Описание набора"),
):
    title, columns, rows, details = parse_file(
        file.filename or "", file.file.read(MAX_BYTES + 1), name, description
    )
    try:
        with connect() as db:
            key = db.execute(
                "SELECT public.auver_import(%s,%s,%s,%s,%s,%s) AS id",
                (title, description, Jsonb(columns), Jsonb(rows, dumps=simplejson.dumps),
                 details["filename"], details["format"]),
            ).fetchone()["id"]
            try:
                initial = save_version(db, key, "Исходный импорт", "snapshot")
            except psycopg.IntegrityError:
                raise HTTPException(500, "Нарушена целостность исходной версии набора.")
            if initial is None:
                raise HTTPException(500, "Не удалось сохранить исходную версию набора.")
            return metadata(db, key)
    except (psycopg.DataError, psycopg.IntegrityError, psycopg.errors.ProgramLimitExceeded,
            UnicodeError, RecursionError, ValueError):
        raise HTTPException(422, "Не удалось сохранить данные. Проверьте числа, символы и структуру файла.")


@router.get("", response_model=list[Dataset], summary="Список наборов по дате изменения",
            response_description="Метаданные без содержимого строк")
def list_datasets():
    with connect() as db:
        return db.execute(METADATA + " ORDER BY d.updated_at DESC, d.id").fetchall()


@router.get("/{dataset_id}", response_model=Dataset, summary="Метаданные набора по UUID",
            responses={404: {"description": "Набор не найден"}})
def get_dataset(dataset_id: UUID):
    with connect() as db:
        return metadata(db, dataset_id)


REVISION = "encode(sha256(uuid_send(row_id) || timestamptz_send(updated_at)), 'hex')"


@router.get("/{dataset_id}/rows", response_model=Page, summary="Страница строк в исходном порядке",
            responses={404: {"description": "Набор не найден"}},
            response_description="Строки, номер страницы, размер страницы и общее количество строк")
def get_rows(dataset_id: UUID, page: int = Query(1, ge=1, le=2147483647, description="Номер страницы"),
             page_size: int = Query(25, ge=1, le=100, description="Число строк на странице")):
    with connect() as db:
        total = metadata(db, dataset_id)["row_count"]
        rows = db.execute(f"""
            SELECT coalesce(json_agg(r ORDER BY row_position), '[]'::json)::text AS items
            FROM (SELECT row_id,row_position,data,{REVISION} AS revision,
                         (SELECT jsonb_object_agg(key,value::text) FROM jsonb_each(data)) AS json_values
                  FROM dataset_rows
                  WHERE dataset_id=%s ORDER BY row_position LIMIT %s OFFSET %s) r
        """, (dataset_id, page_size, (page - 1) * page_size)).fetchone()
        body = (f'{{"page":{page},"page_size":{page_size},"total":{total},'
                f'"items":{rows["items"]}}}')
        return Response(body, media_type="application/json")


class Result(BaseModel):
    row_id: UUID
    changed: bool
    row_count: int
    updated_at: datetime


BODY = {"requestBody": {"required": True, "content": {"application/json": {"schema": {
    "type": "object", "required": ["data"], "additionalProperties": False,
    "properties": {"data": {"type": "object", "minProperties": 1, "additionalProperties": True,
                            "description": "Значения по точным именам столбцов"}},
}, "example": {"data": {"Код": "0007"}}}}}}
ERRORS = {404: {"description": "Набор или строка не найдены"},
          409: {"description": "Строка изменилась в другой вкладке"},
          422: {"description": "Некорректные поля, значения или параметры"}}
TOKEN = Header(alias="X-Row-Revision", pattern="^[0-9a-f]{64}$",
               description="revision из последнего GET строк, без преобразований")


async def row_body(request: Request):
    if request.query_params or request.headers.get("content-type", "").split(";")[0] != "application/json":
        invalid("Передайте только тело application/json без параметров запроса.")
    try:
        body = simplejson.loads((await request.body()).decode("utf-8"), use_decimal=True,
                                allow_nan=False, object_pairs_hook=unique_object)
    except (ValueError, RecursionError, ArithmeticError):
        invalid("Некорректный JSON. Проверьте числа, кавычки и скобки.")
    if not isinstance(body, dict) or set(body) != {"data"}:
        invalid("Разрешено только поле data. Служебные поля изменять нельзя.")
    if not isinstance(body["data"], dict) or not body["data"]:
        invalid("Передайте непустой объект со значениями столбцов.")
    return body["data"]


async def check_delete(request: Request):
    if request.query_params or await request.body():
        invalid("Удаление не принимает тело или параметры запроса.")


def write_row(dataset_id, row_id=None, revision=None, data=None):
    try:
        with connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(dataset_id),))
            columns = set(metadata(db, dataset_id)["columns"])
            changed = True
            if data is not None:
                if set(data) - columns:
                    invalid("Обнаружен неизвестный столбец.")
                values = Jsonb(data, dumps=simplejson.dumps)
            if row_id is None:
                if set(data) != columns:
                    invalid("Для новой строки заполните все столбцы. Допускаются пустые значения.")
                row_id = db.execute("""
                    INSERT INTO dataset_rows(dataset_id,row_position,data)
                    SELECT %s, coalesce(max(row_position),-1)+1, %s
                    FROM dataset_rows WHERE dataset_id=%s RETURNING row_id
                """, (dataset_id, values, dataset_id)).fetchone()["row_id"]
            else:
                key = (dataset_id, row_id)
                row = db.execute(f"""
                    SELECT {REVISION} AS revision FROM dataset_rows
                    WHERE dataset_id=%s AND row_id=%s FOR UPDATE
                """, key).fetchone()
                if not row:
                    raise HTTPException(404, "Строка не найдена в этом наборе.")
                if row["revision"] != revision:
                    raise HTTPException(409, "Строка уже изменена. Обновите таблицу и повторите правку.")
                if data is None:
                    db.execute("DELETE FROM dataset_rows WHERE dataset_id=%s AND row_id=%s", key)
                else:
                    mismatch = db.execute("""
                        SELECT 1 FROM dataset_rows r, jsonb_each(%s::jsonb) v
                        WHERE dataset_id=%s AND row_id=%s
                        AND jsonb_typeof(r.data -> v.key) NOT IN ('null', jsonb_typeof(v.value))
                        AND jsonb_typeof(v.value) <> 'null' LIMIT 1
                    """, (values, *key)).fetchone()
                    if mismatch:
                        invalid("Сохраните исходный тип значения или выберите null.")
                    changed = bool(db.execute("""
                        UPDATE dataset_rows SET data=data || %s
                        WHERE dataset_id=%s AND row_id=%s
                    """, (values, *key)).rowcount)
            meta = metadata(db, dataset_id)
            return Result(row_id=row_id, changed=changed, row_count=meta["row_count"],
                          updated_at=meta["updated_at"])
    except (psycopg.DataError, psycopg.IntegrityError, psycopg.errors.ProgramLimitExceeded,
            UnicodeError, RecursionError, ValueError, ArithmeticError):
        invalid("Не удалось сохранить строку. Проверьте значения, числа и специальные символы.")


@router.post("/{dataset_id}/rows", status_code=201, summary="Добавить строку в конец таблицы",
             description="Передайте все столбцы набора в data.", openapi_extra=BODY, responses=ERRORS)
def add_row(dataset_id: UUID, data: dict = Depends(row_body)) -> Result:
    return write_row(dataset_id, data=data)


@router.patch("/{dataset_id}/rows/{row_id}", summary="Изменить ячейки строки",
              description="В data укажите только изменяемые столбцы. При равенстве JSONB changed=false.",
              openapi_extra=BODY, responses=ERRORS)
def edit_row(dataset_id: UUID, row_id: UUID, revision: str = TOKEN,
             data: dict = Depends(row_body)) -> Result:
    return write_row(dataset_id, row_id, revision, data)


@router.delete("/{dataset_id}/rows/{row_id}", summary="Удалить строку по UUID",
               dependencies=[Depends(check_delete)], responses=ERRORS)
def delete_row(dataset_id: UUID, row_id: UUID, revision: str = TOKEN) -> Result:
    return write_row(dataset_id, row_id, revision)

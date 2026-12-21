import csv
from io import StringIO
import json
import re
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from app.datasets import connect


async def no_body(request: Request):
    if await request.body():
        raise HTTPException(422, "Операция не принимает тело запроса.")
    if request.method == "POST" and request.query_params:
        raise HTTPException(422, "Восстановление не принимает параметры в адресе запроса.")


router = APIRouter(prefix="/api/datasets/{dataset_id}/versions/{version_id}", tags=["Версии"],
                   dependencies=[Depends(no_body)],
                   responses={404: {"description": "Версия в этом наборе не найдена"},
                              503: {"description": "Ошибка базы данных"}})
NOT_FOUND = "Сохранённая версия не найдена в этом наборе."


class RestoreResult(BaseModel):
    changed: bool


@router.post("/restore", summary="Восстановить рабочую таблицу из версии Snapshot, Delta или Hybrid",
             description="История сохраняется. Новая версия не создаётся. При совпадении changed=false.",
             responses={403: {"description": "Запрос с другого сайта"},
                        409: {"description": "Рабочая таблица изменилась"},
                        500: {"description": "Восстановление отменено"}})
def restore(dataset_id: UUID, version_id: UUID,
            revision: Annotated[str | None, Header(alias="X-Dataset-Revision", pattern="^[0-9a-f]{64}$",
                                                  description="revision из метаданных рабочего набора")] = None
            ) -> RestoreResult:
    try:
        with connect() as db:
            row = db.execute("SELECT public.auver_restore_snapshot(%s, %s, %s) AS changed",
                             (dataset_id, version_id, revision)).fetchone()
            return RestoreResult(**row)
    except psycopg.errors.NoDataFound:
        raise HTTPException(404, NOT_FOUND)
    except psycopg.errors.SerializationFailure:
        raise HTTPException(409, "Рабочая таблица изменилась. Обновите страницу и проверьте данные.")
    except psycopg.IntegrityError:
        raise HTTPException(500, "Ошибка при восстановлении. Все изменения отменены.")


class ExportQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["csv", "json"]


def disposition(name, number, extension):
    stem = re.sub(r"[^\w.-]+", "_", name).strip("._")[:55] or "dataset"
    suffix = f"_v{number}.{extension}"
    fallback = re.sub(r"[^a-zA-Z0-9_.-]", "_", stem).strip("._") or "dataset"
    return f"attachment; filename=\"{fallback}{suffix}\"; filename*=UTF-8''{quote(stem + suffix)}"


def csv_value(raw):
    if raw == "null":
        return ""
    return json.loads(raw) if raw.startswith('"') else raw


def serialize(rows, columns, extension):
    output = StringIO(newline="")
    if extension == "csv":
        writer = csv.writer(output)
        writer.writerow(columns)
        for row in rows:
            writer.writerow(csv_value(raw) for raw in row["cells"])
    else:
        keys = [json.dumps(k, ensure_ascii=False) for k in columns]
        output.write("[")
        for index, row in enumerate(rows):
            if index:
                output.write(",")
            output.write("{" + ",".join(k + ":" + v for k, v in zip(keys, row["cells"], strict=True)) + "}")
        output.write("]")
    return output.getvalue()


@router.get("/export", summary="Скачать сохранённую версию в CSV или JSON",
            response_class=Response,
            responses={200: {"description": "Файл UTF-8 в порядке столбцов и строк версии",
                             "content": {"text/csv": {"schema": {"type": "string"}},
                                         "application/json": {"schema": {"type": "array", "items": {"type": "object"}}}}}})
def export_snapshot(dataset_id: UUID, version_id: UUID, params: Annotated[ExportQuery, Query()]):
    with connect() as db:
        db.read_only = True
        snapshot = db.execute("""
            SELECT d.columns, d.name, v.version_number FROM public.versions v
            JOIN public.datasets d ON d.id = v.dataset_id
            WHERE v.dataset_id = %s AND v.id = %s AND v.sealed_at IS NOT NULL
              AND v.storage_method IN ('snapshot','delta')
        """, (dataset_id, version_id)).fetchone()
        if not snapshot:
            raise HTTPException(404, NOT_FOUND)
        with db.cursor(name="export_snapshot") as rows:
            rows.execute("""
                SELECT ARRAY(SELECT (r.data -> col)::text
                             FROM unnest(%s::text[]) WITH ORDINALITY AS c(col, ord) ORDER BY ord) AS cells
                FROM public.auver_version_rows(%s, %s) r ORDER BY r.row_position
            """, (snapshot["columns"], dataset_id, version_id))
            body = serialize(rows, snapshot["columns"], params.format)
    filename = disposition(snapshot["name"], snapshot["version_number"], params.format)
    return Response(body, media_type="text/csv" if params.format == "csv" else "application/json",
                    headers={"Content-Disposition": filename, "Cache-Control": "no-store",
                             "X-Content-Type-Options": "nosniff"})

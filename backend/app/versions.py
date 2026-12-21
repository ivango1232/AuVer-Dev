from datetime import datetime
import os
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.datasets import connect


def hybrid_limit():
    value = os.getenv("HYBRID_MAX_DELTAS", "4")
    if not (value.isascii() and value.isdecimal() and len(value) <= 4 and 1 <= int(value) <= 1000):
        raise ValueError("HYBRID_MAX_DELTAS must be an integer from 1 to 1000")
    return int(value)


HYBRID_MAX_DELTAS = hybrid_limit()
VersioningMethod = Literal["snapshot", "delta", "hybrid"]


async def validate_request(request: Request):
    if request.method == "POST":
        if request.query_params:
            raise HTTPException(422, "Передайте описание и метод хранения в теле запроса.")
    elif await request.body():
        raise HTTPException(422, "Получение версии не принимает тело запроса.")


router = APIRouter(prefix="/api/datasets/{dataset_id}/versions", tags=["Версии"],
                   dependencies=[Depends(validate_request)],
                   responses={404: {"description": "Набор или версия не найдены"},
                              503: {"description": "Ошибка базы данных"}})


class VersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=500, pattern=r"^[^\x00]+$",
                         description="Краткое описание изменений")
    versioning_method: VersioningMethod = Field(
        "snapshot", validation_alias=AliasChoices("versioning_method", "storage_method"),
        description="Выбранный метод. Для первой версии доступны snapshot и hybrid.",
    )


class DeltaStats(BaseModel):
    records: int = Field(description="Количество сохранённых записей изменений")
    added: int
    deleted: int
    updated: int
    moved: int = Field(description="Включает строки с одновременным изменением значений")


class VersionMetadata(BaseModel):
    id: UUID
    dataset_id: UUID
    version_number: int
    parent_version_id: UUID | None
    message: str
    created_at: datetime
    sealed_at: datetime
    versioning_method: VersioningMethod = Field(description="Метод, выбранный пользователем")
    storage_method: Literal["snapshot", "delta"] = Field(description="Физическое хранение версии")
    chain_length: int = Field(description="Число последовательных Delta от последнего полного снимка")
    stored_records: int = Field(description="Число записей, сохранённых для этой версии")
    row_count: int
    checksum_sha256: str
    delta_stats: DeltaStats | None = None


class Version(VersionMetadata):
    columns: list[str]


class HistoryEntry(VersionMetadata):
    parent_version_number: int | None = Field(description="Номер родителя в этом наборе, для v1 — null")
    is_latest: bool = Field(description="Наибольший номер среди всех зафиксированных версий набора")


class HistoryPage(BaseModel):
    dataset_name: str
    total: int = Field(description="Всего зафиксированных версий, включая другие страницы")
    page: int
    page_size: int
    items: list[HistoryEntry]


class Pagination(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(1, ge=1, le=2147483647, description="Номер страницы")
    page_size: int = Field(25, ge=1, le=100, description="Размер страницы")

    @property
    def offset(self):
        return (self.page - 1) * self.page_size


class VersionQuery(Pagination):
    view: Literal["list", "history"] = Field(
        "list", description="list — прежний массив, history — страница истории с общим количеством"
    )


class SnapshotRow(BaseModel):
    row_id: UUID
    row_position: int
    data: dict
    json_values: dict[str, str]


class SnapshotPage(BaseModel):
    items: list[SnapshotRow]
    page: int
    page_size: int
    total: int


SELECT_VERSION = """
    SELECT v.*, d.columns
    FROM public.auver_version_metadata v
    JOIN public.datasets d ON v.dataset_id = d.id
    WHERE v.dataset_id = %s AND v.sealed_at IS NOT NULL
"""


def metadata(db, dataset_id, version_id):
    result = db.execute(SELECT_VERSION + " AND v.id = %s", (dataset_id, version_id)).fetchone()
    if not result:
        raise HTTPException(404, "Версия не найдена в этом наборе данных.")
    return result


def hybrid_storage(db, dataset_id: UUID):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s::text, 0))", (dataset_id,))
    previous = db.execute("""
        SELECT chain_length FROM public.auver_version_metadata WHERE dataset_id = %s
        ORDER BY version_number DESC LIMIT 1
    """, (dataset_id,)).fetchone()
    if previous is None or previous["chain_length"] >= HYBRID_MAX_DELTAS:
        return "snapshot"
    return "delta"


@router.post("", status_code=201, summary="Создать версию Snapshot, Delta или Hybrid",
             description=f"По умолчанию Snapshot. Hybrid создаёт полный снимок в начале истории и после "
                         f"{HYBRID_MAX_DELTAS} последовательных Delta. Учитываются ручные Delta. "
                         "Прежнее имя входного поля storage_method также поддерживается.",
             responses={409: {"description": "Нет изменений или отсутствует базовая версия"},
                        500: {"description": "Не удалось зафиксировать версию"}})
def create_version(dataset_id: UUID, body: VersionInput) -> Version:
    try:
        with connect() as db:
            hybrid = body.versioning_method == "hybrid"
            storage = hybrid_storage(db, dataset_id) if hybrid else body.versioning_method
            key = db.execute("SELECT public.auver_create_version(%s, %s, %s, %s) AS id",
                             (dataset_id, body.message, storage, hybrid)).fetchone()["id"]
            if key is None:
                raise HTTPException(409, "С момента создания последней версии данные не изменились")
            return Version(**metadata(db, dataset_id, key))
    except psycopg.errors.NoDataFound:
        raise HTTPException(404, "Набор данных не найден.")
    except psycopg.errors.ObjectNotInPrerequisiteState:
        raise HTTPException(409, "Для первой версии выберите Snapshot или Hybrid.")
    except psycopg.errors.InvalidParameterValue:
        raise HTTPException(422, "Введите описание от 1 до 500 символов.")
    except psycopg.IntegrityError:
        raise HTTPException(500, "Не удалось зафиксировать версию. Проверьте целостность предыдущей версии.")


def history_page(db, dataset_id, params):
    rows = db.execute("""
        SELECT d.name AS dataset_name, stats.total, v.*,
               parent.version_number AS parent_version_number,
               v.version_number = stats.latest AS is_latest
        FROM public.datasets d
        CROSS JOIN LATERAL (
            SELECT count(*) AS total, max(version_number) AS latest
            FROM public.versions WHERE dataset_id = d.id AND sealed_at IS NOT NULL
        ) stats
        LEFT JOIN LATERAL (
            SELECT * FROM public.auver_version_metadata WHERE dataset_id = d.id
            ORDER BY version_number DESC LIMIT %s OFFSET %s
        ) v ON true
        LEFT JOIN public.versions parent
          ON parent.dataset_id = v.dataset_id AND parent.id = v.parent_version_id
         AND parent.sealed_at IS NOT NULL
        WHERE d.id = %s
        ORDER BY v.version_number DESC
    """, (params.page_size, params.offset, dataset_id)).fetchall()
    if not rows:
        raise HTTPException(404, "Набор данных не найден.")
    return HistoryPage(dataset_name=rows[0]["dataset_name"], total=rows[0]["total"],
                       page=params.page, page_size=params.page_size,
                       items=[HistoryEntry(**row) for row in rows if row["id"] is not None])


@router.get("", summary="Получить список версий или страницу истории",
            description="Только зафиксированные версии по убыванию номера. "
                        "С view=history возвращаются метаданные, номер родителя, признак последней "
                        "версии и общее количество. Для пустой истории items пуст и total равен нулю.")
def list_versions(dataset_id: UUID, params: Annotated[VersionQuery, Query()]) -> list[Version] | HistoryPage:
    with connect() as db:
        if params.view == "history":
            return history_page(db, dataset_id, params)
        if not db.execute("SELECT 1 FROM datasets WHERE id=%s", (dataset_id,)).fetchone():
            raise HTTPException(404, "Набор данных не найден.")
        return db.execute(SELECT_VERSION + " ORDER BY v.version_number DESC LIMIT %s OFFSET %s",
                          (dataset_id, params.page_size, params.offset)).fetchall()


@router.get("/{version_id}", summary="Получить метаданные сохранённой версии")
def get_version(dataset_id: UUID, version_id: UUID, request: Request) -> Version:
    if request.query_params:
        raise HTTPException(422, "Параметры запроса не поддерживаются.")
    with connect() as db:
        return metadata(db, dataset_id, version_id)


@router.get("/{version_id}/rows", response_model=SnapshotPage,
            summary="Получить страницу строк версии в исходном порядке")
def snapshot_rows(dataset_id: UUID, version_id: UUID, params: Annotated[Pagination, Query()]):
    with connect() as db:
        version = metadata(db, dataset_id, version_id)
        result = db.execute("""
            SELECT json_build_object('items', coalesce(json_agg(r ORDER BY row_position), '[]'::json),
                                     'page', %s::int, 'page_size', %s::int, 'total', %s::bigint)::text AS body
            FROM (
                SELECT row_id, row_position, data,
                       (SELECT jsonb_object_agg(key,value::text) FROM jsonb_each(data)) AS json_values
                FROM public.auver_version_rows(%s, %s)
                ORDER BY row_position LIMIT %s OFFSET %s
            ) r
        """, (params.page, params.page_size, version["row_count"], dataset_id, version_id,
              params.page_size, params.offset)).fetchone()
        return Response(result["body"], media_type="application/json")


class IntegrityResult(BaseModel):
    version_id: UUID
    version_number: int
    versioning_method: VersioningMethod
    storage_method: Literal["snapshot", "delta"]
    stored_checksum_sha256: str
    computed_checksum_sha256: str | None
    expected_row_count: int
    actual_row_count: int | None
    checksum_matches: bool | None
    row_count_matches: bool | None
    status: Literal["verified", "mismatch", "unavailable"] = Field(
        description="verified — совпадение, mismatch — расхождение, unavailable — проверка недоступна"
    )
    checked_at: datetime = Field(description="Время начала проверки в PostgreSQL")


@router.get("/{version_id}/verify", summary="Проверить целостность сохранённой версии",
            description="Повторно вычисляет SHA-256 и число строк полного состояния Snapshot, Delta или Hybrid. "
                        "Если воспроизведение невозможно, возвращает unavailable. Рабочая таблица не изменяется.")
def verify_snapshot(dataset_id: UUID, version_id: UUID, request: Request, response: Response) -> IntegrityResult:
    if request.query_params:
        raise HTTPException(422, "Проверка целостности не принимает дополнительные параметры.")
    response.headers["Cache-Control"] = "no-store"
    with connect() as db:
        db.read_only = True
        result = db.execute("""
            SELECT h.*, v.versioning_method FROM public.auver_verify_snapshot(%s, %s) h
            JOIN public.auver_version_metadata v ON v.id = h.version_id
        """, (dataset_id, version_id)).fetchone()
    if not result:
        raise HTTPException(404, "Сохранённая версия не найдена в этом наборе данных.")
    return IntegrityResult(**result)

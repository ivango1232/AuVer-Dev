from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app.datasets import connect
from app.versions import Pagination, VersionMetadata


router = APIRouter(prefix="/api/datasets/{dataset_id}", tags=["Версии"])
COMPARE = Path(__file__).with_name("compare.sql").read_text(encoding="utf-8")
Status = Literal["added", "deleted", "modified", "unchanged"]
Filter = Literal["all", "changes", "added", "deleted", "modified", "unchanged"]


class ComparisonQuery(Pagination):
    from_version_id: UUID = Field(description="Исходная зафиксированная версия")
    to_version_id: UUID = Field(description="Целевая зафиксированная версия")
    status: Filter = Field("changes", description="changes — все изменения, all — все строки")


class DatasetInfo(BaseModel):
    id: UUID
    name: str


class Statistics(BaseModel):
    source_rows: int
    target_rows: int
    added: int
    deleted: int
    modified: int
    unchanged: int
    changed_cells: int


class CellChange(BaseModel):
    column: str
    old_value: Any
    new_value: Any
    old_json: str
    new_json: str


class ComparisonRow(BaseModel):
    row_id: UUID
    status: Status
    old_position: int | None
    new_position: int | None
    moved: bool
    data: dict = Field(description="Целевая строка или исходная для удалённой")
    json_values: dict[str, str] = Field(description="Точные JSON-значения для отображения без округления")
    changes: list[CellChange]


class ComparisonPage(BaseModel):
    dataset: DatasetInfo
    columns: list[str]
    from_version: VersionMetadata
    to_version: VersionMetadata
    stats: Statistics
    status: Filter
    page: int
    page_size: int
    total: int = Field(description="Число строк после фильтрации, до пагинации")
    items: list[ComparisonRow]


async def check_body(request: Request):
    if await request.body():
        raise HTTPException(422, "Передайте параметры сравнения в адресе запроса.")


@router.get("/compare", dependencies=[Depends(check_body)], summary="Сравнить две сохранённые версии набора", response_model=ComparisonPage,
            description="Строки сопоставляются по UUID. Статистика охватывает обе версии целиком. "
                        "Перемещение входит в modified один раз, даже при изменении ячеек.",
            responses={404: {"description": "Набор или зафиксированная версия в нём не найдены"},
                       503: {"description": "Ошибка базы данных"}})
def compare_versions(dataset_id: UUID, params: Annotated[ComparisonQuery, Query()]):
    with connect() as db:
        db.read_only = True
        result = db.execute(COMPARE, dict(params.model_dump(), dataset_id=dataset_id, offset=params.offset)).fetchone()
    if not result:
        raise HTTPException(404, "Набор или зафиксированная версия в этом наборе не найдены.")
    return Response(result["body"], media_type="application/json")

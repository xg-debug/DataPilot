from __future__ import annotations

from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class SourceKind(str, Enum):
    EXCEL = "EXCEL"
    CSV = "CSV"
    MYSQL = "MYSQL"


class CsvEncoding(str, Enum):
    AUTO = "AUTO"
    UTF8 = "UTF-8"
    UTF8_BOM = "UTF-8-BOM"
    GB18030 = "GB18030"


class DatasourceTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(default=3306, ge=1, le=65535)
    database: str = Field(..., min_length=1, max_length=128)
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


class DatasourceCreateRequest(DatasourceTestRequest):
    name: str = Field(..., min_length=1, max_length=120)


class DatasetCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    kind: SourceKind
    datasource_id: Optional[str] = None
    selected_tables: List[str] = Field(default_factory=list)
    csv_encoding: Optional[CsvEncoding] = None
    timezone: str = Field(default="Asia/Shanghai", min_length=1, max_length=64)


class AddMysqlTablesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selected_tables: List[str] = Field(min_length=1, max_length=100)

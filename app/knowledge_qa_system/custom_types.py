from typing import TypeAlias, TypedDict, Optional, List, Any
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

class TaskStatus(Enum):
    PENDING = 'PENDING'
    RUNNING = 'RUNNING'
    COMPLETED = 'COMPLETED'
    FAILED = 'FAILED'
    CANCELLED = 'CANCELLED'

@dataclass
class Task:
    id: str
    name: str
    status: TaskStatus
    created_at: str
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    progress: int = 0
    result: Any = None
    error: Optional[str] = None
    metadata: dict = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}

@dataclass
class Session:
    id: str
    source: str
    ts: str
    count: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

@dataclass
class KeywordRecord:
    id: int
    session_id: str
    keyword: str
    sort_order: int

@dataclass
class Combination:
    id: int
    keyword: str
    source: str
    ts: str
    created_at: Optional[str] = None

@dataclass
class ExtractionHistory:
    id: int
    domain: str
    keyword: str
    ts: str
    created_at: Optional[str] = None

class PaginationDict(TypedDict):
    total: int
    page: int
    page_size: int
    total_pages: int

class PageDict(TypedDict):
    items: List[Any]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_prev: bool
    has_next: bool

class APIResponseDict(TypedDict):
    ok: bool
    code: int
    message: str
    data: Optional[Any]
    errors: Optional[Any]

SessionList: TypeAlias = List[Session]
KeywordList: TypeAlias = List[KeywordRecord]
CombinationList: TypeAlias = List[Combination]
ExtractionList: TypeAlias = List[ExtractionHistory]

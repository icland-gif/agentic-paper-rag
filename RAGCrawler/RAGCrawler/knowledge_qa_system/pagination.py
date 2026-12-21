from dataclasses import dataclass
from typing import List, Any, Optional, Dict, Generic, TypeVar
from math import ceil

T = TypeVar('T')

@dataclass
class Page(Generic[T]):
    items: List[T]
    total: int
    page: int
    page_size: int
    total_pages: int

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.total_pages

    @property
    def prev_page(self) -> int:
        return max(1, self.page - 1)

    @property
    def next_page(self) -> int:
        return min(self.total_pages, self.page + 1)

    @property
    def is_first(self) -> bool:
        return self.page == 1

    @property
    def is_last(self) -> bool:
        return self.page == self.total_pages

    @property
    def start_index(self) -> int:
        if self.total == 0:
            return 0
        return (self.page - 1) * self.page_size + 1

    @property
    def end_index(self) -> int:
        return min(self.page * self.page_size, self.total)

    @property
    def page_range(self) -> range:
        return range(1, self.total_pages + 1)

    def to_dict(self) -> Dict:
        return {
            'items': self.items,
            'total': self.total,
            'page': self.page,
            'page_size': self.page_size,
            'total_pages': self.total_pages,
            'has_prev': self.has_prev,
            'has_next': self.has_next,
            'prev_page': self.prev_page,
            'next_page': self.next_page,
            'is_first': self.is_first,
            'is_last': self.is_last,
            'start_index': self.start_index,
            'end_index': self.end_index
        }

class Paginator:
    DEFAULT_PAGE_SIZE = 20
    MAX_PAGE_SIZE = 100
    MIN_PAGE_SIZE = 1

    def __init__(self, items: List[Any] = None, page: int = 1, page_size: int = 20):
        self._items = items or []
        self._total = len(self._items)
        self._page = max(1, page)
        self._page_size = self._validate_page_size(page_size)
        self._total_pages = ceil(self._total / self._page_size) if self._page_size > 0 else 1

        if self._page > self._total_pages and self._total_pages > 0:
            self._page = self._total_pages

    def _validate_page_size(self, page_size: int) -> int:
        if page_size < self.MIN_PAGE_SIZE:
            return self.DEFAULT_PAGE_SIZE
        if page_size > self.MAX_PAGE_SIZE:
            return self.MAX_PAGE_SIZE
        return page_size

    @property
    def items(self) -> List[Any]:
        start = (self._page - 1) * self._page_size
        end = start + self._page_size
        return self._items[start:end]

    @property
    def total(self) -> int:
        return self._total

    @property
    def page(self) -> int:
        return self._page

    @property
    def page_size(self) -> int:
        return self._page_size

    @property
    def total_pages(self) -> int:
        return self._total_pages

    @property
    def has_prev(self) -> bool:
        return self._page > 1

    @property
    def has_next(self) -> bool:
        return self._page < self._total_pages

    @property
    def prev_page(self) -> int:
        return max(1, self._page - 1)

    @property
    def next_page(self) -> int:
        return min(self._total_pages, self._page + 1)

    @property
    def is_first(self) -> bool:
        return self._page == 1

    @property
    def is_last(self) -> bool:
        return self._page == self._total_pages

    @property
    def start_index(self) -> int:
        if self._total == 0:
            return 0
        return (self._page - 1) * self._page_size + 1

    @property
    def end_index(self) -> int:
        return min(self._page * self._page_size, self._total)

    def page_for_index(self, index: int) -> int:
        if index < 0:
            index = 0
        if index >= self._total:
            index = self._total - 1
        return (index // self._page_size) + 1

    def get_page(self, page_num: int) -> 'Paginator':
        return Paginator(self._items, page_num, self._page_size)

    def paginate(self) -> Page:
        return Page(
            items=self.items,
            total=self.total,
            page=self.page,
            page_size=self.page_size,
            total_pages=self.total_pages
        )

def paginate(items: List[Any], page: int = 1, page_size: int = 20) -> Page:
    paginator = Paginator(items, page, page_size)
    return paginator.paginate()

def get_pagination_params(request_args: Dict, default_page: int = 1, default_size: int = 20) -> tuple:
    try:
        page = int(request_args.get('page', default_page))
        if page < 1:
            page = 1
    except (ValueError, TypeError):
        page = default_page

    try:
        page_size = int(request_args.get('page_size', default_size))
        if page_size < 1:
            page_size = default_size
        if page_size > Paginator.MAX_PAGE_SIZE:
            page_size = Paginator.MAX_PAGE_SIZE
    except (ValueError, TypeError):
        page_size = default_size

    return page, page_size

class CursorPaginator:
    def __init__(self, items: List[Any] = None, cursor: str = None, page_size: int = 20):
        self._items = items or []
        self._cursor = cursor
        self._page_size = min(100, max(1, page_size))

    @property
    def items(self) -> List[Any]:
        return self._items[:self._page_size]

    @property
    def next_cursor(self) -> Optional[str]:
        if len(self._items) > self._page_size:
            return self._items[self._page_size - 1].get('id')
        return None

    @property
    def has_more(self) -> bool:
        return len(self._items) > self._page_size

    def paginate(self) -> Dict:
        return {
            'items': self.items,
            'next_cursor': self.next_cursor,
            'has_more': self.has_more
        }

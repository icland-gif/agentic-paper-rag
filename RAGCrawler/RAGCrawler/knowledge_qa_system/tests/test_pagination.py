import pytest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pagination import (
    Page,
    Paginator,
    paginate,
    get_pagination_params,
    CursorPaginator
)

class TestPaginator:
    def test_paginator_basic(self):
        items = list(range(1, 101))
        paginator = Paginator(items, page=1, page_size=10)

        assert paginator.total == 100
        assert paginator.page == 1
        assert paginator.page_size == 10
        assert paginator.total_pages == 10
        assert len(paginator.items) == 10
        assert paginator.items[0] == 1

    def test_paginator_middle_page(self):
        items = list(range(1, 101))
        paginator = Paginator(items, page=5, page_size=10)

        assert paginator.page == 5
        assert paginator.items[0] == 41

    def test_paginator_last_page(self):
        items = list(range(1, 101))
        paginator = Paginator(items, page=10, page_size=10)

        assert paginator.page == 10
        assert paginator.is_last is True

    def test_paginator_has_prev_next(self):
        items = list(range(1, 101))
        paginator = Paginator(items, page=5, page_size=10)

        assert paginator.has_prev is True
        assert paginator.has_next is True
        assert paginator.prev_page == 4
        assert paginator.next_page == 6

    def test_paginator_first_page(self):
        items = list(range(1, 101))
        paginator = Paginator(items, page=1, page_size=10)

        assert paginator.has_prev is False
        assert paginator.is_first is True

    def test_paginator_page_size_limits(self):
        items = list(range(1, 101))

        paginator = Paginator(items, page=1, page_size=0)
        assert paginator.page_size == Paginator.DEFAULT_PAGE_SIZE

        paginator = Paginator(items, page=1, page_size=200)
        assert paginator.page_size == Paginator.MAX_PAGE_SIZE

    def test_paginator_start_end_index(self):
        items = list(range(1, 101))
        paginator = Paginator(items, page=3, page_size=10)

        assert paginator.start_index == 21
        assert paginator.end_index == 30

    def test_paginator_page_for_index(self):
        items = list(range(1, 101))
        paginator = Paginator(items, page=1, page_size=10)

        assert paginator.page_for_index(0) == 1
        assert paginator.page_for_index(45) == 5
        assert paginator.page_for_index(99) == 10

    def test_paginator_empty_items(self):
        items = []
        paginator = Paginator(items, page=1, page_size=10)

        assert paginator.total == 0
        assert len(paginator.items) == 0
        assert paginator.total_pages == 1

    def test_paginator_paginate_method(self):
        items = list(range(1, 21))
        paginator = Paginator(items, page=1, page_size=10)
        page = paginator.paginate()

        assert isinstance(page, Page)
        assert page.total == 20
        assert page.page == 1
        assert page.has_next is True
        assert page.has_prev is False

class TestPage:
    def test_page_properties(self):
        page = Page(
            items=[1, 2, 3],
            total=50,
            page=2,
            page_size=10,
            total_pages=5
        )

        assert page.has_prev is True
        assert page.has_next is True
        assert page.is_first is False
        assert page.is_last is False
        assert page.start_index == 11
        assert page.end_index == 20
        assert page.prev_page == 1
        assert page.next_page == 3

    def test_page_to_dict(self):
        page = Page(
            items=[1, 2, 3],
            total=50,
            page=2,
            page_size=10,
            total_pages=5
        )

        result = page.to_dict()

        assert result['total'] == 50
        assert result['page'] == 2
        assert result['has_prev'] is True
        assert result['has_next'] is True

class TestPaginate:
    def test_paginate_function(self):
        items = list(range(1, 51))
        result = paginate(items, page=2, page_size=10)

        assert result.page == 2
        assert result.total == 50
        assert len(result.items) == 10

class TestGetPaginationParams:
    def test_get_pagination_params_defaults(self):
        params = {}
        page, page_size = get_pagination_params(params)

        assert page == 1
        assert page_size == 20

    def test_get_pagination_params_custom(self):
        params = {'page': '3', 'page_size': '50'}
        page, page_size = get_pagination_params(params)

        assert page == 3
        assert page_size == 50

    def test_get_pagination_params_invalid(self):
        params = {'page': 'invalid', 'page_size': '-5'}
        page, page_size = get_pagination_params(params)

        assert page == 1
        assert page_size == 20

    def test_get_pagination_params_max_limit(self):
        params = {'page': '1', 'page_size': '500'}
        page, page_size = get_pagination_params(params)

        assert page_size == 100

class TestCursorPaginator:
    def test_cursor_paginator_basic(self):
        items = [{'id': str(i)} for i in range(1, 51)]
        cursor_paginator = CursorPaginator(items, page_size=10)

        assert len(cursor_paginator.items) == 10
        assert cursor_paginator.has_more is True
        assert cursor_paginator.next_cursor is not None

    def test_cursor_paginator_no_more(self):
        items = [{'id': str(i)} for i in range(1, 11)]
        cursor_paginator = CursorPaginator(items, page_size=10)

        assert len(cursor_paginator.items) == 10
        assert cursor_paginator.has_more is False
        assert cursor_paginator.next_cursor is None

    def test_cursor_paginator_paginate(self):
        items = [{'id': str(i)} for i in range(1, 51)]
        cursor_paginator = CursorPaginator(items, page_size=10)
        result = cursor_paginator.paginate()

        assert 'items' in result
        assert 'next_cursor' in result
        assert 'has_more' in result

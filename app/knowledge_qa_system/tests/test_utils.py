import pytest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import (
    escape_html,
    unescape_html,
    format_datetime,
    format_date,
    format_time,
    slugify,
    truncate,
    format_file_size,
    parse_file_size,
    get_badge_char,
    get_badge_color,
    clean_whitespace,
    split_lines,
    parse_keywords,
    mask_sensitive,
    is_valid_email,
    is_valid_url,
    is_valid_phone,
    normalize_path,
    join_paths
)

class TestEscapeHtml:
    def test_escape_html_normal(self):
        assert escape_html('hello') == 'hello'

    def test_escape_html_with_special_chars(self):
        assert escape_html('<script>') == '&lt;script&gt;'
        assert escape_html('a & b') == 'a &amp; b'
        assert escape_html('"quotes"') == '&quot;quotes&quot;'

    def test_escape_html_none(self):
        assert escape_html(None) == ''

    def test_escape_html_number(self):
        assert escape_html(123) == '123'

class TestFormatDatetime:
    def test_format_datetime_iso(self):
        result = format_datetime('2025-03-20T10:30:45')
        assert '2025' in result
        assert '10' in result

    def test_format_datetime_with_z(self):
        result = format_datetime('2025-03-20T10:30:45Z')
        assert '2025' in result

    def test_format_datetime_none(self):
        assert format_datetime(None) == '-'

class TestSlugify:
    def test_slugify_normal(self):
        assert slugify('Hello World') == 'hello-world'

    def test_slugify_special_chars(self):
        assert slugify('test<>file') == 'testfile'

    def test_slugify_empty(self):
        assert slugify('') == 'unknown'

    def test_slugify_max_length(self):
        result = slugify('a' * 100, max_length=30)
        assert len(result) == 30

class TestTruncate:
    def test_truncate_short_text(self):
        assert truncate('hello', 10) == 'hello'

    def test_truncate_long_text(self):
        result = truncate('hello world', 5)
        assert result == 'he...'
        assert len(result) == 5 + 3

    def test_truncate_empty(self):
        assert truncate('', 10) == ''

class TestFormatFileSize:
    def test_format_file_size_bytes(self):
        assert format_file_size(500) == '500 B'

    def test_format_file_size_kilobytes(self):
        assert format_file_size(1024) == '1.00 KB'

    def test_format_file_size_megabytes(self):
        assert format_file_size(1048576) == '1.00 MB'

    def test_format_file_size_none(self):
        assert format_file_size(None) == '-'

class TestParseFileSize:
    def test_parse_file_size_kb(self):
        assert parse_file_size('1KB') == 1024

    def test_parse_file_size_mb(self):
        assert parse_file_size('2.5MB') == int(2.5 * 1024 * 1024)

    def test_parse_file_size_invalid(self):
        assert parse_file_size('invalid') == 0

class TestGetBadgeChar:
    def test_get_badge_char_normal(self):
        assert get_badge_char('test') == 'T'

    def test_get_badge_char_empty(self):
        assert get_badge_char('') == '?'

    def test_get_badge_char_none(self):
        assert get_badge_char(None) == '?'

class TestGetBadgeColor:
    def test_get_badge_color_consistent(self):
        assert get_badge_color('test') == get_badge_color('test')

    def test_get_badge_color_different(self):
        assert get_badge_color('test') != get_badge_color('other')

    def test_get_badge_color_valid_hex(self):
        color = get_badge_color('test')
        assert color.startswith('#')
        assert len(color) == 7

class TestSplitLines:
    def test_split_lines_normal(self):
        result = split_lines('line1\nline2\nline3')
        assert result == ['line1', 'line2', 'line3']

    def test_split_lines_with_empty(self):
        result = split_lines('line1\n\nline2')
        assert result == ['line1', 'line2']

    def test_split_lines_strip(self):
        result = split_lines('  line1  \n  line2  ')
        assert result == ['line1', 'line2']

class TestParseKeywords:
    def test_parse_keywords_comma(self):
        result = parse_keywords('kw1,kw2,kw3')
        assert result == ['kw1', 'kw2', 'kw3']

    def test_parse_keywords_chinese(self):
        result = parse_keywords('关键词1，关键词2')
        assert len(result) == 2

    def test_parse_keywords_duplicates(self):
        result = parse_keywords('kw1,kw1,kw2')
        assert result == ['kw1', 'kw2']

class TestMaskSensitive:
    def test_mask_sensitive_normal(self):
        result = mask_sensitive('1234567890', start_chars=2, end_chars=2)
        assert result.startswith('12')
        assert result.endswith('90')
        assert '****' in result

    def test_mask_sensitive_short(self):
        result = mask_sensitive('1234')
        assert result == '1234'

class TestIsValidEmail:
    def test_valid_emails(self):
        assert is_valid_email('test@example.com') is True
        assert is_valid_email('user.name@domain.co.uk') is True

    def test_invalid_emails(self):
        assert is_valid_email('invalid') is False
        assert is_valid_email('@domain.com') is False
        assert is_valid_email('user@') is False

class TestIsValidPhone:
    def test_valid_phones(self):
        assert is_valid_phone('13812345678') is True
        assert is_valid_phone('19912345678') is True

    def test_invalid_phones(self):
        assert is_valid_phone('1234567890') is False
        assert is_valid_phone('123456789012') is False
        assert is_valid_phone('abc12345678') is False

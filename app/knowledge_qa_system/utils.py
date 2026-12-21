import re
import html
from datetime import datetime
from typing import Any, Optional, List, Union

def escape_html(value: Any) -> str:
    if value is None:
        return ''
    return html.escape(str(value), quote=True)

def unescape_html(value: str) -> str:
    if not value:
        return ''
    return html.unescape(value)

def format_datetime(value: Optional[str], format_str: str = '%Y-%m-%d %H:%M:%S') -> str:
    if not value:
        return '-'

    text = str(value).strip()
    text = text.replace('T', ' ')

    try:
        if 'Z' in text:
            text = text.replace('Z', '')
            dt = datetime.fromisoformat(text.replace(' ', 'T'))
        else:
            dt = datetime.fromisoformat(text)
        return dt.strftime(format_str)
    except (ValueError, TypeError):
        try:
            text = text[:19]
            return text
        except (ValueError, TypeError):
            return str(value)

def format_date(value: Optional[str]) -> str:
    return format_datetime(value, '%Y-%m-%d')

def format_time(value: Optional[str]) -> str:
    return format_datetime(value, '%H:%M:%S')

def format_timestamp(timestamp: Optional[Union[int, float]], format_str: str = '%Y-%m-%d %H:%M:%S') -> str:
    if not timestamp:
        return '-'

    try:
        dt = datetime.fromtimestamp(timestamp)
        return dt.strftime(format_str)
    except (ValueError, TypeError, OSError):
        return '-'

def slugify(text: str, max_length: int = 50) -> str:
    if not text:
        return 'unknown'

    text = str(text).strip().lower()

    text = re.sub(r'[^\w\s\-\.]', '', text)

    text = re.sub(r'[\s\-]+', '-', text)

    text = text.strip('-.')

    if len(text) > max_length:
        text = text[:max_length].rstrip('-.')

    return text or 'unknown'

def truncate(text: str, length: int = 50, suffix: str = '...') -> str:
    if not text:
        return ''
    text = str(text)
    if len(text) <= length:
        return text
    return text[:length - len(suffix)].rstrip() + suffix

def format_file_size(size: Union[int, float]) -> str:
    if not size and size != 0:
        return '-'

    units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
    size = float(size)
    unit_index = 0

    while size >= 1024 and unit_index < len(units) - 1:
        size /= 1024
        unit_index += 1

    if unit_index == 0:
        return f'{int(size)} {units[unit_index]}'
    return f'{size:.2f} {units[unit_index]}'

def parse_file_size(size_str: str) -> int:
    if not size_str:
        return 0

    size_str = str(size_str).strip().upper()

    match = re.match(r'^([\d.]+)\s*([BKMGTP]B?)$', size_str)
    if not match:
        try:
            return int(size_str)
        except ValueError:
            return 0

    value, unit = match.groups()
    value = float(value)

    multipliers = {
        'B': 1,
        'KB': 1024,
        'MB': 1024 ** 2,
        'GB': 1024 ** 3,
        'TB': 1024 ** 4,
        'PB': 1024 ** 5
    }

    return int(value * multipliers.get(unit, 1))

def get_badge_char(name: str) -> str:
    if not name:
        return '?'
    name = str(name).strip()
    return name[0].upper() if name else '?'

def get_badge_color(name: str) -> str:
    colors = [
        '#4f7cff', '#37c8ab', '#8b5cf6', '#f97316',
        '#10b981', '#f43f5e', '#0ea5e9', '#ec4899',
        '#14b8a6', '#f59e0b', '#6366f1', '#84cc16'
    ]

    if not name:
        return colors[0]

    hash_value = 0
    for char in str(name):
        hash_value = (hash_value * 31 + ord(char)) % 100000

    return colors[hash_value % len(colors)]

def clean_whitespace(text: str) -> str:
    if not text:
        return ''
    return re.sub(r'\s+', ' ', text).strip()

def split_lines(text: str, strip_empty: bool = True) -> List[str]:
    if not text:
        return []

    lines = text.splitlines()

    if strip_empty:
        lines = [line.strip() for line in lines if line.strip()]

    return lines

def parse_keywords(text: str) -> List[str]:
    if not text:
        return []

    parts = re.split(r'[，,;\n]+', text)

    keywords = [part.strip().lower() for part in parts if part.strip()]

    seen = set()
    unique = []
    for kw in keywords:
        if kw not in seen:
            seen.add(kw)
            unique.append(kw)

    return unique

def mask_sensitive(text: str, start_chars: int = 4, end_chars: int = 4, mask_char: str = '*') -> str:
    if not text or len(text) <= start_chars + end_chars:
        return text

    mask_length = len(text) - start_chars - end_chars
    return text[:start_chars] + mask_char * mask_length + text[-end_chars:]

def is_valid_email(email: str) -> bool:
    if not email:
        return False
    pattern = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    return bool(re.match(pattern, email))

def is_valid_url(url: str) -> bool:
    if not url:
        return False
    pattern = r'^https?://.+'
    return bool(re.match(pattern, url))

def is_valid_phone(phone: str) -> bool:
    if not phone:
        return False
    pattern = r'^1[3-9]\d{9}$'
    return bool(re.match(pattern, phone))

def normalize_path(path: str) -> str:
    if not path:
        return ''
    return path.replace('\\', '/').strip()

def join_paths(*paths: str) -> str:
    if not paths:
        return ''

    normalized = [normalize_path(p) for p in paths if p]
    result = '/'.join(normalized)

    result = re.sub(r'/+', '/', result)

    return result

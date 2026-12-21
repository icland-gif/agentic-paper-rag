import importlib.util
import os

_legacy_utils_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "utils.py")
_spec = importlib.util.spec_from_file_location("_legacy_utils_module", _legacy_utils_path)
if _spec is None or _spec.loader is None:
    raise RuntimeError("failed to load legacy utils module")
_legacy_utils = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_legacy_utils)

escape_html = _legacy_utils.escape_html
unescape_html = _legacy_utils.unescape_html
format_datetime = _legacy_utils.format_datetime
format_date = _legacy_utils.format_date
format_time = _legacy_utils.format_time
slugify = _legacy_utils.slugify
truncate = _legacy_utils.truncate
format_file_size = _legacy_utils.format_file_size
parse_file_size = _legacy_utils.parse_file_size
get_badge_char = _legacy_utils.get_badge_char
get_badge_color = _legacy_utils.get_badge_color
clean_whitespace = _legacy_utils.clean_whitespace
split_lines = _legacy_utils.split_lines
parse_keywords = _legacy_utils.parse_keywords
mask_sensitive = _legacy_utils.mask_sensitive
is_valid_email = _legacy_utils.is_valid_email
is_valid_url = _legacy_utils.is_valid_url
is_valid_phone = _legacy_utils.is_valid_phone
normalize_path = _legacy_utils.normalize_path
join_paths = _legacy_utils.join_paths

__all__ = [
    "escape_html",
    "unescape_html",
    "format_datetime",
    "format_date",
    "format_time",
    "slugify",
    "truncate",
    "format_file_size",
    "parse_file_size",
    "get_badge_char",
    "get_badge_color",
    "clean_whitespace",
    "split_lines",
    "parse_keywords",
    "mask_sensitive",
    "is_valid_email",
    "is_valid_url",
    "is_valid_phone",
    "normalize_path",
    "join_paths",
]

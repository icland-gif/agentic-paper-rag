import re
import time
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import requests


SEARCH_API = "https://ieeexplore.ieee.org/rest/search"
PDF_API = "https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber={arnumber}"
SEARCH_PAGE_URL = "https://ieeexplore.ieee.org/search/searchresult.jsp?newsearch=true&queryText={query}"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _normalize_search_query(query: str) -> str:
    text = str(query or "").strip()
    if not text:
        return ""
    text = re.sub(r"[，,]+", " OR ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _write_bytes_with_retry(file_path: Path, payload: bytes, min_size: int = 1024, attempts: int = 3) -> bool:
    min_size = max(1, int(min_size or 1))
    attempts = max(1, int(attempts or 1))
    data = payload if isinstance(payload, (bytes, bytearray)) else bytes(payload or b"")
    for attempt in range(attempts):
        temp_path = file_path.with_name(f"{file_path.name}.part")
        try:
            with temp_path.open("wb") as file:
                file.write(data)
                file.flush()
            if temp_path.exists() and temp_path.stat().st_size >= min_size:
                if file_path.exists():
                    file_path.unlink()
                temp_path.replace(file_path)
                return file_path.exists() and file_path.stat().st_size >= min_size
            if temp_path.exists():
                temp_path.unlink()
        except Exception:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass
        if attempt < attempts - 1:
            time.sleep(0.35 * (attempt + 1))
    if file_path.exists() and file_path.stat().st_size < min_size:
        try:
            file_path.unlink()
        except OSError:
            pass
    return False


def _normalize_filename(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    cleaned = re.sub(r"[\\\\/:*?\"<>|\x00-\x1f]+", "_", normalized.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        cleaned = "paper"
    return cleaned[:150].rstrip(" ._")


class DysarthriaMinerSpider:
    def __init__(self, enable_ieee_search=None):
        self.stop_download = False
        self._session: Optional[requests.Session] = None
        self.search_stats = {"request_attempted": 0, "success_pages": 0, "http_errors": 0, "records_seen": 0}
        self.runtime_headers: Dict[str, str] = {}
        self.runtime_proxy = ""
        self.stats: Dict[str, float] = {
            "target": 0.0,
            "processed": 0.0,
            "saved": 0.0,
            "skipped": 0.0,
            "failed": 0.0,
            "elapsed_seconds": 0.0,
            "papers_per_second": 0.0,
        }

    def stop(self):
        self.stop_download = True

    def set_runtime_config(self, request_headers: Optional[Dict[str, str]] = None, ip_address: str = ""):
        self.runtime_headers = dict(request_headers or {})
        self.runtime_proxy = str(ip_address or "").strip()

    def _build_session(self, query: str) -> requests.Session:
        session = requests.Session()
        referer = SEARCH_PAGE_URL.format(query=urllib.parse.quote(query, safe=""))
        session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Origin": "https://ieeexplore.ieee.org",
                "Referer": referer,
            }
        )
        if self.runtime_headers:
            session.headers.update(self.runtime_headers)
        if self.runtime_proxy:
            session.proxies.update({"http": self.runtime_proxy, "https": self.runtime_proxy})
        return session

    def _iter_open_access_records(
        self,
        query: str,
        rows_per_page: int,
        max_pages: int,
    ) -> Iterable[Dict]:
        if self._session is None:
            return
        for page in range(1, max_pages + 1):
            if self.stop_download:
                break
            payload = {
                "queryText": query,
                "highlight": True,
                "returnType": "SEARCH",
                "rowsPerPage": rows_per_page,
                "pageNumber": page,
            }
            self.search_stats["request_attempted"] += 1
            try:
                response = self._session.post(SEARCH_API, json=payload, timeout=20)
            except requests.RequestException:
                self.search_stats["http_errors"] += 1
                continue
            if response.status_code != 200:
                self.search_stats["http_errors"] += 1
                continue
            self.search_stats["success_pages"] += 1
            try:
                data = response.json()
            except Exception:
                continue
            records = data.get("records") or []
            if not records:
                break
            self.search_stats["records_seen"] += len(records)
            for record in records:
                access_type = (record.get("accessType") or {}).get("type")
                if access_type == "open-access":
                    yield record

    def _fetch_pdf_bytes(self, arnumber: str, retries: int = 3) -> Optional[bytes]:
        if self._session is None:
            return None
        headers = {"Referer": f"https://ieeexplore.ieee.org/document/{arnumber}/"}
        url = PDF_API.format(arnumber=arnumber)
        for attempt in range(retries):
            if self.stop_download:
                return None
            try:
                response = self._session.get(url, headers=headers, timeout=60, allow_redirects=True)
            except requests.RequestException:
                response = None
            if response and response.status_code == 200:
                content_type = response.headers.get("content-type", "").lower()
                if "application/pdf" in content_type and response.content.startswith(b"%PDF"):
                    return response.content
            time.sleep(1 + attempt)
        return None

    def run(self, key, max_papers, output_dir=None, progress_callback=None):
        start_time = time.perf_counter()
        target_dir = Path(output_dir) if output_dir else Path.cwd() / "downloads" / "ieee_open_access"
        target_dir.mkdir(parents=True, exist_ok=True)
        self.stop_download = False
        search_query = _normalize_search_query(str(key or ""))
        self._session = self._build_session(search_query)
        self.search_stats = {"request_attempted": 0, "success_pages": 0, "http_errors": 0, "records_seen": 0}
        self.stats = {
            "target": float(max_papers),
            "processed": 0.0,
            "saved": 0.0,
            "skipped": 0.0,
            "failed": 0.0,
            "elapsed_seconds": 0.0,
            "papers_per_second": 0.0,
        }
        downloaded_count = 0
        counted_papers = 0
        seen_arnumbers = set()
        existing_title_stems = set()
        for path in target_dir.glob("*.pdf"):
            try:
                if path.stat().st_size >= 1024:
                    existing_title_stems.add(path.stem.lower())
            except OSError:
                continue
        rows_per_page = 100
        max_pages = max(1, min(50, max(max_papers // 2, 5)))
        try:
            for record in self._iter_open_access_records(search_query, rows_per_page, max_pages):
                if self.stop_download or counted_papers >= max_papers:
                    break
                arnumber = str(record.get("articleNumber") or "").strip()
                if not arnumber or arnumber in seen_arnumbers:
                    continue
                seen_arnumbers.add(arnumber)
                title = (record.get("articleTitle") or record.get("title") or f"arnumber_{arnumber}").strip()
                self.stats["processed"] += 1
                title_stem = _normalize_filename(title)
                if title_stem.lower() in existing_title_stems:
                    self.stats["skipped"] += 1
                    counted_papers += 1
                    if progress_callback:
                        progress_callback(counted_papers, max_papers, title)
                    continue
                pdf_bytes = self._fetch_pdf_bytes(arnumber=arnumber)
                if not pdf_bytes:
                    self.stats["failed"] += 1
                    continue
                filename = f"{title_stem}.pdf"
                file_path = target_dir / filename
                if not _write_bytes_with_retry(file_path, pdf_bytes, min_size=1024, attempts=3):
                    self.stats["failed"] += 1
                    continue
                downloaded_count += 1
                counted_papers += 1
                existing_title_stems.add(title_stem.lower())
                self.stats["saved"] += 1
                if progress_callback:
                    progress_callback(counted_papers, max_papers, title)
        finally:
            if self._session:
                self._session.close()
                self._session = None
        elapsed = time.perf_counter() - start_time
        self.stats["elapsed_seconds"] = elapsed
        self.stats["papers_per_second"] = (self.stats["processed"] / elapsed) if elapsed > 0 else 0.0
        if downloaded_count == 0 and self.search_stats["request_attempted"] > 0 and self.search_stats["success_pages"] == 0:
            raise RuntimeError("IEEE 检索接口无可用响应，请检查网络或稍后重试。")
        return counted_papers

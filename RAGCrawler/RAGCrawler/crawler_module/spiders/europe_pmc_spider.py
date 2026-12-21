import tarfile
import threading
import time
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EBISEARCH_URL = "https://www.ebi.ac.uk/ebisearch/search"
OA_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi"
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
}


def _safe_file_stem(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    normalized = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", normalized)
    normalized = re.sub(r"_+", "_", normalized).strip(" ._")
    limited = normalized[:150].rstrip(" ._")
    return limited or "paper"


def _normalize_search_query(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"[，,]+", " OR ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _build_ebisearch_url(query: str) -> str:
    encoded_query = requests.utils.quote(query, safe="")
    return (
        f"{EBISEARCH_URL}?db=allebi&sortignorenull=true&query={encoded_query}"
        "&size=15&requestFrom=ebi_index"
    )


class EuropePmcSpider:
    def __init__(self, timeout: int = 60, max_workers: int = 6, base_interval: float = 0.0, max_interval: float = 8.0):
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)
        retry = Retry(
            total=3,
            connect=3,
            read=3,
            backoff_factor=0.4,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "HEAD"],
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.timeout = timeout
        self.max_workers = max(1, max_workers)
        self.base_interval = max(0.0, base_interval)
        self.max_interval = max(self.base_interval, max_interval)
        self.request_interval = self.base_interval
        self.rate_lock = threading.Lock()
        self.stop_download = False
        self.runtime_proxy = ""

    def stop(self):
        self.stop_download = True

    def set_runtime_config(self, request_headers: Optional[Dict[str, str]] = None, ip_address: str = ""):
        if request_headers:
            self.session.headers.update(request_headers)
        proxy_value = str(ip_address or "").strip()
        if proxy_value:
            self.runtime_proxy = proxy_value
            self.session.proxies.update({"http": proxy_value, "https": proxy_value})

    def _sleep_by_interval(self) -> None:
        with self.rate_lock:
            interval = self.request_interval
        if interval > 0:
            time.sleep(interval)

    def _slow_down(self) -> None:
        with self.rate_lock:
            self.request_interval = min(self.max_interval, max(0.5, self.request_interval * 1.8 + 0.2))

    def _speed_up(self) -> None:
        with self.rate_lock:
            next_interval = self.request_interval * 0.85 - 0.02
            self.request_interval = max(self.base_interval, next_interval)

    def request_get(
        self,
        url: str,
        params: Optional[Dict[str, object]] = None,
        stream: bool = False,
        timeout: Optional[int] = None,
    ) -> requests.Response:
        last_error: Optional[Exception] = None
        req_timeout = timeout if timeout is not None else self.timeout
        for _ in range(3):
            if self.stop_download:
                raise RuntimeError("stopped")
            self._sleep_by_interval()
            try:
                response = self.session.get(url, params=params, timeout=req_timeout, stream=stream)
            except requests.RequestException as exception:
                last_error = exception
                self._slow_down()
                continue
            if response.status_code == 403:
                response.close()
                self._slow_down()
                continue
            if 200 <= response.status_code < 300:
                self._speed_up()
                return response
            if response.status_code in {429, 500, 502, 503, 504}:
                response.close()
                self._slow_down()
                continue
            response.raise_for_status()
        if last_error is not None:
            raise last_error
        raise requests.HTTPError(f"request_failed_after_retries: {url}")

    def search_records(self, keyword: str, max_results: int, page_size: int) -> List[Tuple[str, str]]:
        records: List[Tuple[str, str]] = []
        seen = set()
        cursor = "*"
        query_text = _normalize_search_query(keyword)
        ebisearch_url = _build_ebisearch_url(query_text)
        self.session.headers["Referer"] = ebisearch_url
        try:
            response = self.request_get(ebisearch_url, timeout=self.timeout)
            response.close()
        except Exception:
            pass
        while len(records) < max_results and not self.stop_download:
            params = {
                "query": query_text,
                "resultType": "core",
                "format": "json",
                "pageSize": min(page_size, max_results - len(records)),
                "cursorMark": cursor,
            }
            response = self.request_get(SEARCH_URL, params=params, timeout=self.timeout)
            payload = response.json()
            response.close()
            result_list = payload.get("resultList", {}).get("result", [])
            if not result_list:
                break
            for item in result_list:
                pmcid = (item.get("pmcid") or "").strip()
                if not pmcid or pmcid in seen:
                    continue
                seen.add(pmcid)
                title = " ".join(str(item.get("title") or "").split()).strip() or pmcid
                records.append((pmcid, title))
                if len(records) >= max_results:
                    break
            next_cursor = payload.get("nextCursorMark")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return records

    def get_oa_links(self, pmcid: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        response = self.request_get(OA_URL, params={"id": pmcid}, timeout=self.timeout)
        root = ET.fromstring(response.text)
        response.close()
        error_node = root.find("error")
        if error_node is not None:
            return None, None, (error_node.text or "").strip()
        pdf_url = None
        tgz_url = None
        for link in root.findall(".//link"):
            fmt = (link.attrib.get("format") or "").lower()
            href = (link.attrib.get("href") or "").strip()
            if not href:
                continue
            if href.startswith("ftp://ftp.ncbi.nlm.nih.gov"):
                href = href.replace("ftp://ftp.ncbi.nlm.nih.gov", "https://ftp.ncbi.nlm.nih.gov", 1)
            if fmt == "pdf" and pdf_url is None:
                pdf_url = href
            elif fmt == "tgz" and tgz_url is None:
                tgz_url = href
        return pdf_url, tgz_url, None

    def is_real_pdf(self, file_path: Path) -> bool:
        if not file_path.exists() or file_path.stat().st_size < 5:
            return False
        with file_path.open("rb") as file:
            head = file.read(4)
            if head != b"%PDF":
                return False
            try:
                file.seek(max(0, file_path.stat().st_size - 4096))
            except OSError:
                file.seek(0)
            tail = file.read()
        return b"%%EOF" in tail

    def download_binary(self, url: str, target_path: Path) -> None:
        with self.request_get(url, timeout=self.timeout * 2, stream=True) as response:
            response.raise_for_status()
            with target_path.open("wb") as file:
                for chunk in response.iter_content(chunk_size=1024 * 128):
                    if self.stop_download:
                        raise RuntimeError("stopped")
                    if chunk:
                        file.write(chunk)

    def cleanup_non_pdf_artifacts(self, out_dir: Path) -> None:
        for pattern in ("extract_PMC*", "extract_pmc*"):
            for path in out_dir.glob(pattern):
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
        for pattern in ("*.tar.gz", "*.tgz", "*.nxml", "*.xml", "*.html", "*.htm"):
            for path in out_dir.rglob(pattern):
                if path.is_file():
                    try:
                        path.unlink()
                    except OSError:
                        pass

    def extract_pdf_from_tgz(self, tgz_path: Path, out_pdf_path: Path) -> bool:
        with tarfile.open(tgz_path, "r:gz") as archive:
            members = [m for m in archive.getmembers() if m.isfile() and m.name.lower().endswith(".pdf")]
            if not members:
                return False
            members.sort(key=lambda m: m.size, reverse=True)
            selected = members[0]
            extracted = archive.extractfile(selected)
            if extracted is None:
                return False
            payload = extracted.read()
            if not payload.startswith(b"%PDF"):
                return False
            out_pdf_path.write_bytes(payload)
        if not out_pdf_path.exists():
            return False
        return True

    def download_one(self, pmcid: str, title_stem: str, out_dir: Path, keep_temp: bool) -> Optional[str]:
        if self.stop_download:
            return None
        file_name = f"{title_stem}.pdf"
        pdf_path = out_dir / file_name
        try:
            pdf_url, tgz_url, error = self.get_oa_links(pmcid)
        except Exception:
            return None
        if error:
            return None
        if pdf_url:
            temp_pdf_path = out_dir / f"{title_stem}.download"
            try:
                self.download_binary(pdf_url, temp_pdf_path)
                if self.is_real_pdf(temp_pdf_path):
                    if pdf_path.exists():
                        pdf_path.unlink()
                    temp_pdf_path.replace(pdf_path)
                    return str(pdf_path.resolve())
            except Exception:
                if pdf_path.exists():
                    pdf_path.unlink()
                if temp_pdf_path.exists():
                    temp_pdf_path.unlink()
            else:
                if temp_pdf_path.exists():
                    temp_pdf_path.unlink()
                if pdf_path.exists():
                    pdf_path.unlink()
        if tgz_url:
            tmp_handle = tempfile.NamedTemporaryFile(prefix=f"{pmcid}_", suffix=".tar.gz", delete=False)
            tmp_handle.close()
            tgz_path = Path(tmp_handle.name)
            try:
                self.download_binary(tgz_url, tgz_path)
                ok = self.extract_pdf_from_tgz(tgz_path, pdf_path)
                if ok and self.is_real_pdf(pdf_path):
                    if keep_temp:
                        debug_tgz_path = out_dir / f"{pmcid}.tar.gz"
                        if debug_tgz_path.exists():
                            debug_tgz_path.unlink()
                        tgz_path.replace(debug_tgz_path)
                    return str(pdf_path.resolve())
                if pdf_path.exists():
                    pdf_path.unlink()
            except Exception:
                if pdf_path.exists():
                    pdf_path.unlink()
            if tgz_path.exists():
                tgz_path.unlink()
        return None

    def run(
        self,
        keyword: str,
        out_dir: str,
        max_results: int,
        page_size: int = 100,
        keep_temp: bool = False,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[str]:
        target_dir = Path(out_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        self.cleanup_non_pdf_artifacts(target_dir)
        if progress_callback:
            progress_callback(0, max(1, max_results), "正在检索EuropePMC候选论文...")
        records = self.search_records(keyword=keyword, max_results=max_results, page_size=page_size)
        downloaded_files: List[str] = []
        existing_title_stems = {path.stem.lower() for path in target_dir.glob("*.pdf")}
        total = min(max_results, len(records)) if records else max_results
        processed_count = 0
        for pmcid, title in records:
            if self.stop_download:
                break
            if processed_count >= max_results:
                break
            processed_count += 1
            title_stem = _safe_file_stem(title)
            if title_stem.lower() in existing_title_stems:
                if progress_callback:
                    progress_callback(processed_count, max(total, 1), title)
                continue
            try:
                file_path = self.download_one(pmcid=pmcid, title_stem=title_stem, out_dir=target_dir, keep_temp=keep_temp)
            except Exception:
                file_path = None
            if file_path:
                downloaded_files.append(file_path)
                existing_title_stems.add(title_stem.lower())
            if progress_callback:
                progress_callback(processed_count, max(total, 1), title)
        self.cleanup_non_pdf_artifacts(target_dir)
        downloaded_files.sort()
        return downloaded_files

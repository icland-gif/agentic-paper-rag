import re
import time
import urllib.parse
import unicodedata
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options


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


def _safe_file_stem(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    normalized = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", normalized)
    normalized = re.sub(r"_+", "_", normalized).strip(" ._")
    limited = normalized[:150].rstrip(" ._")
    return limited or "nature_paper"


def _normalize_search_query(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"[，,]+", " OR ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _build_nature_search_url(query: str, page: Optional[int] = None) -> str:
    encoded_query = urllib.parse.quote_plus(query)
    base_url = f"https://www.nature.com/search?q={encoded_query}&journal="
    if page is None:
        return base_url
    return f"{base_url}&page={page}"


class NatureSpider:
    def __init__(self, min_pdf_size: int = 50000):
        self.min_pdf_size = max(1024, int(min_pdf_size))
        self.stop_download = False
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

    def _build_driver(self):
        options = Options()
        options.add_argument("--headless=new")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1920,1080")
        if self.runtime_proxy:
            options.add_argument(f"--proxy-server={self.runtime_proxy}")
        return webdriver.Chrome(options=options)

    def _collect_article_links(self, keyword: str, max_count: int, session: requests.Session) -> List[str]:
        links: List[str] = []
        seen = set()
        pages = max(2, min(20, (max_count // 10) + 6))
        query_text = _normalize_search_query(keyword)
        driver = self._build_driver()
        try:
            for page in range(1, pages + 1):
                if self.stop_download:
                    break
                page_url = _build_nature_search_url(query_text, page=page)
                driver.get(page_url)
                time.sleep(7 if page == 1 else 4)
                for cookie in driver.get_cookies():
                    session.cookies.set(cookie.get("name"), cookie.get("value"), domain=cookie.get("domain"))
                soup = BeautifulSoup(driver.page_source, "html.parser")
                page_added = 0
                for anchor in soup.select("a[href]"):
                    href = (anchor.get("href") or "").strip()
                    if "/articles/" not in href:
                        continue
                    if href.startswith("/"):
                        href = "https://www.nature.com" + href
                    if not href.startswith("https://www.nature.com/articles/"):
                        continue
                    href = href.split("?")[0].split("#")[0]
                    if href in seen:
                        continue
                    seen.add(href)
                    links.append(href)
                    page_added += 1
                    if len(links) >= max(max_count * 5, 80):
                        break
                if len(links) >= max(max_count * 5, 80):
                    break
                if page_added == 0 and page > 2:
                    break
        finally:
            driver.quit()
        return links

    def _collect_article_links_http(self, keyword: str, max_count: int, session: requests.Session, headers: dict) -> List[str]:
        links: List[str] = []
        seen = set()
        pages = max(2, min(20, (max_count // 10) + 6))
        query_text = _normalize_search_query(keyword)
        for page in range(1, pages + 1):
            if self.stop_download:
                break
            page_url = _build_nature_search_url(query_text, page=page)
            try:
                response = session.get(page_url, headers=headers, timeout=30)
            except Exception:
                continue
            soup = BeautifulSoup(response.text, "html.parser")
            page_added = 0
            for anchor in soup.select("a[href]"):
                href = (anchor.get("href") or "").strip()
                if "/articles/" not in href:
                    continue
                if href.startswith("/"):
                    href = "https://www.nature.com" + href
                if not href.startswith("https://www.nature.com/articles/"):
                    continue
                href = href.split("?")[0].split("#")[0]
                if href in seen:
                    continue
                seen.add(href)
                links.append(href)
                page_added += 1
                if len(links) >= max(max_count * 5, 80):
                    break
            if len(links) >= max(max_count * 5, 80):
                break
            if page_added == 0 and page > 2:
                break
            time.sleep(0.8)
        return links

    def _extract_title(self, soup: BeautifulSoup) -> str:
        og = soup.find("meta", attrs={"property": "og:title"})
        if og and og.get("content"):
            return og.get("content").strip()
        title = soup.find("title")
        if title:
            return title.get_text(strip=True)
        return ""

    def _build_pdf_candidates(self, soup: BeautifulSoup, article_url: str) -> List[str]:
        doi = article_url.rstrip("/").split("/")[-1]
        candidates: List[str] = []
        for meta in soup.find_all("meta"):
            name = (meta.get("name") or "").lower()
            prop = (meta.get("property") or "").lower()
            if name == "citation_pdf_url" or prop == "citation_pdf_url":
                value = (meta.get("content") or "").strip()
                if value:
                    candidates.append(value)
        for anchor in soup.select("a[href]"):
            href = (anchor.get("href") or "").strip()
            if "pdf" not in href.lower():
                continue
            candidates.append(href)
        candidates.extend(
            [
                f"https://www.nature.com/articles/{doi}.pdf",
                f"https://www.nature.com/articles/{doi}/pdf",
                f"https://www.nature.com/articles/{doi}?pdf=1",
                f"https://www.nature.com/articles/{doi}.pdf?download=true",
                f"https://www.nature.com/articles/{doi}.pdf?download=1",
            ]
        )
        normalized: List[str] = []
        seen = set()
        for value in candidates:
            if not value:
                continue
            value = value.strip().replace("&amp;", "&")
            if value.startswith("//"):
                value = "https:" + value
            if value.startswith("/"):
                value = "https://www.nature.com" + value
            if not value.startswith("http"):
                continue
            value = value.split("#")[0]
            if value in seen:
                continue
            seen.add(value)
            normalized.append(value)

        def score(url: str) -> int:
            text = url.lower()
            rank = 0
            if "_reference.pdf" in text or "references" in text:
                rank += 20
            if "mediaobjects" in text:
                rank += 10
            if ".epdf" in text:
                rank += 8
            if ".pdf" in text:
                rank -= 1
            return rank

        return sorted(normalized, key=score)

    def _pick_pdf(
        self,
        session: requests.Session,
        headers: dict,
        candidates: List[str],
    ) -> Tuple[Optional[str], Optional[requests.Response]]:
        for pdf_url in candidates:
            if self.stop_download:
                break
            try:
                response = session.get(
                    pdf_url,
                    headers={**headers, "Accept": "application/pdf,*/*"},
                    timeout=45,
                    allow_redirects=True,
                )
            except Exception:
                continue
            content_type = (response.headers.get("Content-Type") or "").lower()
            is_pdf = "application/pdf" in content_type or response.content[:4] == b"%PDF"
            if response.status_code == 200 and is_pdf and len(response.content) >= self.min_pdf_size:
                return pdf_url, response
        return None, None

    def _collect_existing_title_stems(self, target_dir: Path) -> set:
        stems = set()
        for file_path in target_dir.glob("*.pdf"):
            try:
                if file_path.stat().st_size >= self.min_pdf_size:
                    stems.add(file_path.stem.lower())
            except OSError:
                continue
        return stems

    def run(
        self,
        keyword: str,
        max_papers: int,
        output_dir: str,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[str]:
        start_time = time.perf_counter()
        target_dir = Path(output_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        self.stop_download = False
        self.stats = {
            "target": float(max_papers),
            "processed": 0.0,
            "saved": 0.0,
            "skipped": 0.0,
            "failed": 0.0,
            "elapsed_seconds": 0.0,
            "papers_per_second": 0.0,
        }
        session = requests.Session()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if self.runtime_headers:
            headers.update(self.runtime_headers)
        if self.runtime_proxy:
            session.proxies.update({"http": self.runtime_proxy, "https": self.runtime_proxy})
        try:
            article_links = self._collect_article_links(keyword, max_papers, session)
        except Exception:
            article_links = self._collect_article_links_http(keyword, max_papers, session, headers)
        downloaded_files: List[str] = []
        existing_title_stems = self._collect_existing_title_stems(target_dir)
        total_target = min(max_papers, len(article_links)) if article_links else max_papers
        for article_url in article_links:
            if self.stop_download or int(self.stats["processed"]) >= max_papers:
                break
            try:
                article_response = session.get(article_url, headers=headers, timeout=30)
            except Exception:
                self.stats["failed"] += 1
                continue
            doi = article_url.rstrip("/").split("/")[-1]
            article_soup = BeautifulSoup(article_response.text, "html.parser")
            title = self._extract_title(article_soup) or doi
            safe_stem = _safe_file_stem(title)
            self.stats["processed"] += 1
            if safe_stem.lower() in existing_title_stems:
                self.stats["skipped"] += 1
                article_response.close()
                if progress_callback:
                    progress_callback(int(self.stats["saved"]), max(total_target, 1), f"跳过已存在：{title}")
                continue
            candidates = self._build_pdf_candidates(article_soup, article_url)
            pdf_url, pdf_response = self._pick_pdf(session, headers, candidates)
            article_response.close()
            if not pdf_url or not pdf_response:
                self.stats["failed"] += 1
                continue
            file_name = safe_stem + ".pdf"
            file_path = target_dir / file_name
            write_ok = _write_bytes_with_retry(
                file_path,
                pdf_response.content,
                min_size=self.min_pdf_size,
                attempts=3,
            )
            pdf_response.close()
            if not write_ok:
                self.stats["failed"] += 1
                continue
            downloaded_files.append(str(file_path.resolve()))
            existing_title_stems.add(safe_stem.lower())
            self.stats["saved"] += 1
            if progress_callback:
                progress_callback(int(self.stats["saved"]), max(total_target, 1), title)
        elapsed = time.perf_counter() - start_time
        self.stats["elapsed_seconds"] = elapsed
        self.stats["papers_per_second"] = (self.stats["processed"] / elapsed) if elapsed > 0 else 0.0
        return downloaded_files

import re
import random
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By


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
    stem = re.sub(r"\s+", " ", str(value or "").strip())
    stem = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", stem)
    stem = stem.strip(" .")
    if len(stem) > 120:
        stem = stem[:120].rstrip(" ._")
    return stem or "rsc_paper"


def _normalize_query_for_search(keyword: str) -> str:
    text = str(keyword or "").strip()
    if not text:
        return ""
    text = re.sub(r"[，,]+", " OR ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


class RscSpider:
    def __init__(self, min_pdf_size: int = 50000, max_pages: int = 80):
        self.min_pdf_size = max(1024, int(min_pdf_size))
        self.max_pages = max(1, int(max_pages))
        self.stop_download = False
        self.base_delay = 0.35
        self.max_delay = 6.0
        self.current_delay = self.base_delay
        self.forbidden_streak = 0
        self.success_streak = 0
        self.runtime_headers: Dict[str, str] = {}
        self.runtime_proxy = ""

    def stop(self):
        self.stop_download = True

    def set_runtime_config(self, request_headers: Optional[Dict[str, str]] = None, ip_address: str = ""):
        self.runtime_headers = dict(request_headers or {})
        self.runtime_proxy = str(ip_address or "").strip()

    def _on_rate_event(self, anti_crawl: bool):
        if anti_crawl:
            self.forbidden_streak += 1
            self.success_streak = 0
            grow = 1.8 + min(self.forbidden_streak, 4) * 0.15
            self.current_delay = min(self.max_delay, self.current_delay * grow + random.uniform(0.2, 0.8))
            return
        self.forbidden_streak = 0
        self.success_streak += 1
        if self.success_streak >= 3:
            self.current_delay = max(self.base_delay, self.current_delay * 0.82)

    def _adaptive_sleep(self, scale: float = 1.0):
        sleep_seconds = max(0.0, self.current_delay * max(0.1, scale) + random.uniform(0.05, 0.35))
        time.sleep(sleep_seconds)

    def _build_driver(self):
        options = Options()
        options.add_argument("--headless=new")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1920,1080")
        if self.runtime_proxy:
            options.add_argument(f"--proxy-server={self.runtime_proxy}")
        return webdriver.Chrome(options=options)

    def _sync_cookies(self, driver, session: requests.Session):
        for cookie in driver.get_cookies():
            session.cookies.set(cookie.get("name"), cookie.get("value"), domain=cookie.get("domain"))

    def _extract_title(self, html_text: str) -> str:
        soup = BeautifulSoup(html_text, "html.parser")
        og = soup.find("meta", attrs={"property": "og:title"})
        if og and og.get("content"):
            return og.get("content").strip()
        title = soup.find("title")
        if title:
            return title.get_text(strip=True)
        return ""

    def _extract_code(self, pdf_url: str) -> str:
        match = re.search(r"/articlepdf/\d+/[a-z]+/([a-z0-9]+)", pdf_url.lower())
        if match:
            return match.group(1)
        return str(int(time.time() * 1000))

    def _normalize_search_keyword(self, keyword: str) -> str:
        text = str(keyword or "").strip()
        if not text:
            return ""
        text = re.sub(r"\b(AND|OR|NOT)\b", " ", text, flags=re.IGNORECASE)
        text = text.replace("(", " ").replace(")", " ")
        text = text.replace("\"", " ").replace("“", " ").replace("”", " ")
        text = re.sub(r"\s+", " ", text).strip()
        return text

    def _collect_pdf_entries(
        self,
        keyword: str,
        max_count: int,
        session: requests.Session,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[Dict[str, str]]:
        query_text = _normalize_query_for_search(keyword)
        encoded = urllib.parse.quote(query_text, safe="")
        search_url = f"https://pubs.rsc.org/en/results?searchtext={encoded}"
        entries: List[Dict[str, str]] = []
        seen = set()
        driver = self._build_driver()
        try:
            if progress_callback:
                progress_callback(0, max(1, max_count), f"RSC检索中：{query_text}")
            driver.get(search_url)
            self._adaptive_sleep(3.0)
            self._sync_cookies(driver, session)
            for page_idx in range(self.max_pages):
                if self.stop_download:
                    break
                soup = BeautifulSoup(driver.page_source, "html.parser")
                for anchor in soup.select("a[href]"):
                    href = (anchor.get("href") or "").strip()
                    href_lower = href.lower()
                    if "/articlepdf/" not in href_lower:
                        continue
                    pdf_url = href if href.startswith("http") else "https://pubs.rsc.org" + href
                    key = pdf_url.split("?")[0]
                    if key in seen:
                        continue
                    seen.add(key)
                    article_url = pdf_url.replace("/articlepdf/", "/articlelanding/").split("?")[0]
                    entries.append({"article_url": article_url, "pdf_url": pdf_url, "title": ""})
                    if len(entries) >= max(max_count * 8, 40):
                        break
                if progress_callback:
                    progress_callback(0, max(1, max_count), f"RSC已发现候选 {len(entries)} 篇（第{page_idx + 1}页）")
                if len(entries) >= max(max_count * 8, 40):
                    break
                next_buttons = driver.find_elements(By.CSS_SELECTOR, "a.paging__btn--next")
                enabled = [button for button in next_buttons if button.get_attribute("aria-disabled") == "false"]
                if not enabled:
                    break
                marker_before = ""
                marker_nodes = driver.find_elements(By.CSS_SELECTOR, "#a11y-announcer")
                if marker_nodes:
                    marker_before = marker_nodes[0].text
                driver.execute_script("arguments[0].click();", enabled[0])
                self._adaptive_sleep(1.4)
                for _ in range(8):
                    marker_after = ""
                    marker_nodes = driver.find_elements(By.CSS_SELECTOR, "#a11y-announcer")
                    if marker_nodes:
                        marker_after = marker_nodes[0].text
                    if marker_after and marker_after != marker_before:
                        break
                    self._adaptive_sleep(0.35)
                self._sync_cookies(driver, session)
        finally:
            driver.quit()
        return entries

    def _collect_pdf_entries_http(
        self,
        keyword: str,
        max_count: int,
        session: requests.Session,
        headers: dict,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[Dict[str, str]]:
        query_text = _normalize_query_for_search(keyword)
        encoded = urllib.parse.quote(query_text, safe="")
        entries: List[Dict[str, str]] = []
        seen = set()
        max_pages = min(self.max_pages, max(3, (max_count // 10) + 6))
        if progress_callback:
            progress_callback(0, max(1, max_count), f"RSC检索中（HTTP）：{query_text}")
        for page_idx in range(1, max_pages + 1):
            if self.stop_download:
                break
            page_url = f"https://pubs.rsc.org/en/results?searchtext={encoded}&page={page_idx}"
            try:
                response = session.get(page_url, headers=headers, timeout=30)
            except Exception:
                continue
            soup = BeautifulSoup(response.text, "html.parser")
            page_added = 0
            for anchor in soup.select("a[href]"):
                href = (anchor.get("href") or "").strip()
                href_lower = href.lower()
                if "/articlepdf/" not in href_lower:
                    continue
                pdf_url = href if href.startswith("http") else "https://pubs.rsc.org" + href
                key = pdf_url.split("?")[0]
                if key in seen:
                    continue
                seen.add(key)
                article_url = pdf_url.replace("/articlepdf/", "/articlelanding/").split("?")[0]
                entries.append({"article_url": article_url, "pdf_url": pdf_url, "title": ""})
                page_added += 1
                if len(entries) >= max(max_count * 8, 40):
                    break
            response.close()
            if progress_callback:
                progress_callback(0, max(1, max_count), f"RSC已发现候选 {len(entries)} 篇（HTTP第{page_idx}页）")
            if len(entries) >= max(max_count * 8, 40):
                break
            if page_added == 0 and page_idx >= 2:
                break
            self._adaptive_sleep(0.6)
        return entries

    def _collect_with_fallback_query(
        self,
        keyword: str,
        max_count: int,
        session: requests.Session,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[Dict[str, str]]:
        primary_keyword = str(keyword or "").strip()
        entries = self._collect_pdf_entries(primary_keyword, max_count, session, progress_callback=progress_callback)
        if entries:
            return entries
        normalized_keyword = self._normalize_search_keyword(primary_keyword)
        if not normalized_keyword or normalized_keyword == primary_keyword:
            return entries
        if progress_callback:
            progress_callback(0, max(1, max_count), f"RSC切换简化关键词重试：{normalized_keyword}")
        entries = self._collect_pdf_entries(normalized_keyword, max_count, session, progress_callback=progress_callback)
        return entries

    def _pick_pdf(self, session: requests.Session, headers: dict, pdf_url: str) -> Optional[requests.Response]:
        try:
            response = session.get(
                pdf_url,
                headers={**headers, "Accept": "application/pdf,*/*"},
                timeout=30,
                allow_redirects=True,
            )
        except Exception:
            return None
        content_type = (response.headers.get("Content-Type") or "").lower()
        if response.status_code == 403:
            self._on_rate_event(True)
            response.close()
            self._adaptive_sleep(1.8)
            return None
        is_pdf = "application/pdf" in content_type or response.content[:4] == b"%PDF"
        if response.status_code == 200 and is_pdf and len(response.content) >= self.min_pdf_size:
            self._on_rate_event(False)
            return response
        response.close()
        return None

    def _fetch_title(self, session: requests.Session, headers: dict, article_url: str) -> str:
        try:
            response = session.get(article_url, headers=headers, timeout=30)
        except Exception:
            return ""
        try:
            return self._extract_title(response.text)
        finally:
            response.close()

    def run(
        self,
        keyword: str,
        max_papers: int,
        output_dir: str,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[str]:
        target_dir = Path(output_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        self.stop_download = False
        self.current_delay = self.base_delay
        self.forbidden_streak = 0
        self.success_streak = 0
        session = requests.Session()
        session.trust_env = False
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if self.runtime_headers:
            headers.update(self.runtime_headers)
        if self.runtime_proxy:
            session.proxies.update({"http": self.runtime_proxy, "https": self.runtime_proxy})
        try:
            entries = self._collect_with_fallback_query(keyword, max_papers, session, progress_callback=progress_callback)
        except Exception:
            entries = self._collect_pdf_entries_http(
                keyword,
                max_papers,
                session,
                headers,
                progress_callback=progress_callback,
            )
        if not entries:
            simplified_keyword = self._normalize_search_keyword(keyword)
            if simplified_keyword and simplified_keyword != str(keyword or "").strip():
                entries = self._collect_pdf_entries_http(
                    simplified_keyword,
                    max_papers,
                    session,
                    headers,
                    progress_callback=progress_callback,
                )
        downloaded_files: List[str] = []
        existing_paths = {}
        for pdf_path in target_dir.glob("*.pdf"):
            try:
                if pdf_path.stat().st_size >= self.min_pdf_size:
                    existing_paths[pdf_path.stem.lower()] = str(pdf_path.resolve())
            except OSError:
                continue
        total_target = min(max_papers, len(entries)) if entries else max_papers
        if progress_callback:
            progress_callback(0, max(total_target, 1), f"RSC候选完成，准备下载（候选 {len(entries)}）")
        used_codes = set()
        used_file_stems = set()
        for entry in entries:
            if self.stop_download or len(downloaded_files) >= max_papers:
                break
            article_url = entry.get("article_url") or ""
            pdf_url = entry.get("pdf_url") or ""
            if not pdf_url:
                continue
            if progress_callback:
                progress_callback(len(downloaded_files), max(total_target, 1), f"RSC请求：{pdf_url}")
            code = self._extract_code(pdf_url)
            if code in used_codes:
                code = f"{code}_{len(downloaded_files) + 1}"
            title = self._fetch_title(session, headers, article_url) or code
            base_stem = _safe_file_stem(title)
            if not base_stem:
                base_stem = f"rsc_paper_{len(downloaded_files) + 1}"
            existing_file = existing_paths.get(base_stem.lower())
            if existing_file:
                if existing_file not in downloaded_files:
                    downloaded_files.append(existing_file)
                if progress_callback:
                    progress_callback(len(downloaded_files), max(total_target, 1), f"跳过已存在：{title}")
                continue
            final_stem = base_stem
            suffix = 2
            file_path = target_dir / f"{final_stem}.pdf"
            while file_path.exists() or final_stem in used_file_stems:
                final_stem = f"{base_stem}_{suffix}"
                file_path = target_dir / f"{final_stem}.pdf"
                suffix += 1
            response = self._pick_pdf(session, headers, pdf_url)
            if not response:
                continue
            used_codes.add(code)
            used_file_stems.add(final_stem)
            write_ok = _write_bytes_with_retry(
                file_path,
                response.content,
                min_size=self.min_pdf_size,
                attempts=3,
            )
            response.close()
            if not write_ok:
                continue
            downloaded_files.append(str(file_path.resolve()))
            existing_paths[final_stem.lower()] = str(file_path.resolve())
            if progress_callback:
                progress_callback(len(downloaded_files), max(total_target, 1), title)
        session.close()
        return downloaded_files

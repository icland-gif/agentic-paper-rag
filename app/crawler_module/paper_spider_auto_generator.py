import argparse
import json
import re
import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

try:
    from feapder.utils.paper_pdf_integrator import PaperPDFIntegrator
except ImportError:
    PaperPDFIntegrator = None


class PaperSpiderAutoGenerator:
    def __init__(self, timeout: int = 25):
        self.timeout = max(10, int(timeout))
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            }
        )
        if PaperPDFIntegrator:
            self.integrator = PaperPDFIntegrator(timeout=self.timeout, session=self.session)
        else:
            self.integrator = None

    def detect_site(self, site: str) -> str:
        host = (urlparse(site).netloc or site).lower()
        if "arxiv.org" in host:
            return "arxiv"
        if "nature.com" in host:
            return "nature"
        if "europepmc.org" in host or "ebi.ac.uk" in host or "ncbi.nlm.nih.gov/pmc" in site.lower():
            return "europe_pmc"
        if "ieeexplore.ieee.org" in host or "ieee.org" in host:
            return "ieee"
        raise ValueError(f"暂不支持该论文网站: {site}")

    def run(
        self,
        site: str,
        keyword: str,
        max_papers: int,
        output_dir: str,
    ) -> Dict[str, object]:
        start_time = time.perf_counter()
        site_type = self.detect_site(site)
        target_dir = Path(output_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        saved_files: List[str] = []
        saved_papers: List[Dict[str, str]] = []
        stats = {
            "target": float(max_papers),
            "processed": 0.0,
            "saved": 0.0,
            "skipped": 0.0,
            "failed": 0.0,
            "elapsed_seconds": 0.0,
            "papers_per_second": 0.0,
        }
        if site_type == "arxiv":
            papers = self._collect_arxiv_papers(keyword=keyword, max_papers=max_papers)
            for paper in papers:
                if int(stats["processed"]) >= max_papers:
                    break
                stats["processed"] += 1
                page_url = str(paper.get("page_url") or "")
                title = str(paper.get("title") or "")
                try:
                    result = self._download_arxiv_pdf(page_url=page_url, paper_title=title, target_dir=target_dir)
                except Exception:
                    stats["failed"] += 1
                    continue
                if result["skipped"]:
                    stats["skipped"] += 1
                    continue
                stats["saved"] += 1
                file_path = str(Path(str(result["file_path"])).resolve())
                saved_files.append(file_path)
                saved_papers.append({"title": str(result["title"]), "file_path": file_path, "source_url": page_url})
        else:
            article_urls = self._collect_article_urls(site=site, keyword=keyword, site_type=site_type, max_papers=max_papers)
            for page_url in article_urls:
                if int(stats["processed"]) >= max_papers:
                    break
                stats["processed"] += 1
                try:
                    if self.integrator:
                        result = self.integrator.crawl_and_download(
                            page_url=page_url,
                            download_dir=str(target_dir),
                            skip_existing=True,
                        )
                    else:
                        raise ValueError("PDF integrator not available")
                except Exception:
                    stats["failed"] += 1
                    continue
                if hasattr(result, 'skipped') and result.skipped:
                    stats["skipped"] += 1
                else:
                    stats["saved"] += 1
                    file_path = str(Path(result.file_path).resolve())
                    saved_files.append(file_path)
                    saved_papers.append({"title": Path(file_path).stem, "file_path": file_path, "source_url": page_url})
        elapsed = time.perf_counter() - start_time
        stats["elapsed_seconds"] = elapsed
        stats["papers_per_second"] = (stats["processed"] / elapsed) if elapsed > 0 else 0.0
        return {
            "site_type": site_type,
            "saved_files": sorted(saved_files),
            "saved_papers": saved_papers,
            "saved_count": int(stats["saved"]),
            "stats": stats,
        }

    def _collect_article_urls(self, site: str, keyword: str, site_type: str, max_papers: int) -> List[str]:
        if site_type == "arxiv":
            return self._collect_arxiv_urls(keyword=keyword, max_papers=max_papers)
        if site_type == "ieee":
            return self._collect_ieee_urls(keyword=keyword, max_papers=max_papers)
        if site_type == "europe_pmc":
            return self._collect_europe_pmc_urls(keyword=keyword, max_papers=max_papers)
        return self._collect_nature_urls(keyword=keyword, max_papers=max_papers)

    def _normalize_keyword_expression(self, keyword: str) -> str:
        text = (keyword or "").replace("（", "(").replace("）", ")")
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r"\b(or|and|not)\b", lambda m: m.group(1).upper(), text, flags=re.IGNORECASE)
        return text or "all"

    def _format_arxiv_search_query(self, keyword: str) -> str:
        expr = self._normalize_keyword_expression(keyword)
        if re.search(r"\b(OR|AND|NOT)\b", expr):
            return f"all:({expr})"
        return f"all:{expr}"

    def _build_arxiv_search_queries(self, keyword: str) -> List[str]:
        expr = self._normalize_keyword_expression(keyword)
        queries: List[str] = []
        if re.search(r"\b(OR|AND|NOT)\b", expr):
            if "(" not in expr and ")" not in expr:
                tokens = re.split(r"\b(OR|AND|NOT)\b", expr)
                fielded_parts: List[str] = []
                for token in tokens:
                    token = token.strip()
                    if not token:
                        continue
                    if token in {"OR", "AND", "NOT"}:
                        fielded_parts.append(token)
                        continue
                    if ":" in token:
                        fielded_parts.append(token)
                    else:
                        fielded_parts.append(f"all:{token}")
                if fielded_parts:
                    queries.append(" ".join(fielded_parts))
            queries.append(f"all:({expr})")
            queries.append(f"all:{expr}")
        else:
            queries.append(f"all:{expr}")
        deduped: List[str] = []
        seen = set()
        for q in queries:
            if q in seen:
                continue
            seen.add(q)
            deduped.append(q)
        return deduped

    def _collect_arxiv_papers(self, keyword: str, max_papers: int) -> List[Dict[str, str]]:
        api_url = "https://export.arxiv.org/api/query"
        for search_query in self._build_arxiv_search_queries(keyword):
            params = {
                "search_query": search_query,
                "start": 0,
                "max_results": max(max_papers * 3, 50),
                "sortBy": "submittedDate",
                "sortOrder": "descending",
            }
            try:
                response = self.session.get(api_url, params=params, timeout=self.timeout)
            except Exception:
                continue
            if response.status_code != 200:
                response.close()
                continue
            soup = BeautifulSoup(response.text, "xml")
            response.close()
            papers: List[Dict[str, str]] = []
            seen = set()
            for entry in soup.find_all("entry"):
                id_tag = entry.find("id")
                title_tag = entry.find("title")
                if not id_tag:
                    continue
                page_url = (id_tag.text or "").strip()
                if not page_url:
                    continue
                if "/abs/" in page_url:
                    head, tail = page_url.rsplit("/", 1)
                    tail = re.sub(r"v\d+$", "", tail)
                    page_url = f"{head}/{tail}"
                if page_url in seen:
                    continue
                seen.add(page_url)
                title = re.sub(r"\s+", " ", (title_tag.text or "").strip()) if title_tag else ""
                papers.append({"page_url": page_url, "title": title})
                if len(papers) >= max(max_papers * 3, 50):
                    break
            if papers:
                return papers
        return []

    def _collect_arxiv_urls(self, keyword: str, max_papers: int) -> List[str]:
        papers = self._collect_arxiv_papers(keyword=keyword, max_papers=max_papers)
        return [paper["page_url"] for paper in papers if paper.get("page_url")]

    def _sanitize_filename(self, name: str) -> str:
        clean = re.sub(r"[\\/:*?\"<>|]+", " ", name)
        clean = re.sub(r"\s+", " ", clean).strip().rstrip(".")
        return clean[:180] or "untitled"

    def _download_arxiv_pdf(self, page_url: str, paper_title: str, target_dir: Path) -> Dict[str, object]:
        paper_id = page_url.rstrip("/").split("/abs/")[-1].strip()
        if not paper_id:
            raise ValueError("无效的 arXiv 论文地址")
        filename = f"{self._sanitize_filename(paper_title or paper_id)}.pdf"
        file_path = target_dir / filename
        if file_path.exists():
            return {"skipped": True, "file_path": str(file_path), "title": paper_title or paper_id}
        pdf_url = f"https://arxiv.org/pdf/{paper_id}.pdf"
        response = self.session.get(pdf_url, timeout=self.timeout, stream=True)
        if response.status_code != 200:
            response.close()
            raise ValueError(f"下载 arXiv PDF 失败: {pdf_url}")
        with file_path.open("wb") as fp:
            for chunk in response.iter_content(chunk_size=1024 * 128):
                if chunk:
                    fp.write(chunk)
        response.close()
        return {"skipped": False, "file_path": str(file_path), "title": paper_title or paper_id}

    def _collect_nature_urls(self, keyword: str, max_papers: int) -> List[str]:
        encoded = quote(self._normalize_keyword_expression(keyword))
        seen = set()
        urls: List[str] = []
        max_pages = max(2, min(12, max_papers + 2))
        for page in range(1, max_pages + 1):
            search_url = f"https://www.nature.com/search?q={encoded}&order=relevance&page={page}"
            try:
                response = self.session.get(search_url, timeout=self.timeout)
            except Exception:
                continue
            soup = BeautifulSoup(response.text, "html.parser")
            response.close()
            for anchor in soup.select("a[href]"):
                href = (anchor.get("href") or "").strip()
                if "/articles/" not in href:
                    continue
                full = urljoin("https://www.nature.com", href).split("?")[0].split("#")[0]
                if not full.startswith("https://www.nature.com/articles/"):
                    continue
                if full in seen:
                    continue
                seen.add(full)
                urls.append(full)
                if len(urls) >= max(max_papers * 3, 50):
                    return urls
        return urls

    def _collect_ieee_urls(self, keyword: str, max_papers: int) -> List[str]:
        api = "https://ieeexplore.ieee.org/rest/search"
        query_text = self._normalize_keyword_expression(keyword)
        referer = f"https://ieeexplore.ieee.org/search/searchresult.jsp?newsearch=true&queryText={quote(query_text)}"
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": "https://ieeexplore.ieee.org",
            "Referer": referer,
            "X-Requested-With": "XMLHttpRequest",
        }
        urls: List[str] = []
        seen = set()
        max_pages = max(1, min(8, max_papers // 2 + 2))
        for page in range(1, max_pages + 1):
            payload = {
                "queryText": query_text,
                "highlight": True,
                "returnType": "SEARCH",
                "rowsPerPage": min(100, max_papers * 2),
                "pageNumber": page,
            }
            try:
                response = self.session.post(api, json=payload, headers=headers, timeout=self.timeout)
            except Exception:
                continue
            if response.status_code != 200:
                response.close()
                continue
            try:
                data = response.json()
            except Exception:
                response.close()
                continue
            response.close()
            records = data.get("records") or []
            if not records:
                break
            for item in records:
                arnumber = str(item.get("articleNumber") or "").strip()
                if not arnumber:
                    continue
                url = f"https://ieeexplore.ieee.org/document/{arnumber}/"
                if url in seen:
                    continue
                seen.add(url)
                urls.append(url)
                if len(urls) >= max(max_papers * 3, 50):
                    return urls
        return urls

    def _collect_europe_pmc_urls(self, keyword: str, max_papers: int) -> List[str]:
        api = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
        query_text = self._normalize_keyword_expression(keyword)
        urls: List[str] = []
        seen = set()
        cursor = "*"
        while len(urls) < max(max_papers * 3, 50):
            params = {
                "query": query_text,
                "resultType": "core",
                "format": "json",
                "pageSize": min(100, max(max_papers * 2, 30)),
                "cursorMark": cursor,
            }
            try:
                response = self.session.get(api, params=params, timeout=self.timeout)
            except Exception:
                break
            if response.status_code != 200:
                response.close()
                break
            try:
                data = response.json()
            except Exception:
                response.close()
                break
            response.close()
            result_list = data.get("resultList", {}).get("result", [])
            if not result_list:
                break
            for item in result_list:
                pmcid = str(item.get("pmcid") or "").strip()
                if not pmcid:
                    continue
                url = f"https://europepmc.org/article/PMC/{pmcid}"
                if url in seen:
                    continue
                seen.add(url)
                urls.append(url)
                if len(urls) >= max(max_papers * 3, 50):
                    return urls
            next_cursor = data.get("nextCursorMark")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return urls

    def generate_spider_file(self, site: str, keyword: str, output_file: str, max_papers: int = 20, output_dir: str = "files/auto_generated"):
        site_type = self.detect_site(site)
        source = self._build_runner_code(
            site=site,
            keyword=keyword,
            site_type=site_type,
            max_papers=max_papers,
            output_dir=output_dir,
        )
        path = self._resolve_generated_script_path(site=site, site_type=site_type, output_file=output_file, output_dir=output_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        return str(path.resolve())

    def _resolve_generated_script_path(self, site: str, site_type: str, output_file: str, output_dir: str) -> Path:
        host = (urlparse(site).netloc or site).lower()
        host = host.replace("www.", "").strip()
        host_key = re.sub(r"[^a-z0-9]+", "_", host).strip("_") or site_type
        script_name = f"{host_key}_spider.py"
        if output_file:
            candidate = Path(output_file)
            if candidate.suffix.lower() == ".py":
                return candidate.with_name(script_name)
            return candidate / script_name
        return Path(output_dir) / script_name

    def _build_runner_code(
        self,
        site: str,
        keyword: str,
        site_type: str,
        max_papers: int,
        output_dir: str,
    ) -> str:
        lines = [
            "import argparse",
            "import json",
            "import re",
            "import time",
            "from pathlib import Path",
            "from typing import Dict, List, Optional",
            "from urllib.parse import quote, urljoin, urlparse",
            "",
            "import requests",
            "from bs4 import BeautifulSoup",
            "",
            "from feapder.utils.paper_pdf_integrator import PaperPDFIntegrator",
            "",
            f"SITE = {site!r}",
            f"SITE_TYPE = {site_type!r}",
            f"KEYWORD = {keyword!r}",
            f"MAX_PAPERS = {int(max_papers)}",
            f"OUTPUT_DIR = {output_dir!r}",
            "TIMEOUT = 25",
            "",
            "DEFAULT_CONFIG = {",
            "    'site': SITE,",
            "    'site_type': SITE_TYPE,",
            "    'keyword': KEYWORD,",
            "    'max_papers': MAX_PAPERS,",
            "    'output_dir': OUTPUT_DIR,",
            "    'timeout': TIMEOUT,",
            "}",
            "",
            "",
            "class GeneratedPaperSpider:",
            "    def __init__(self, timeout: int = 25):",
            "        self.timeout = max(10, int(timeout))",
            "        self.session = requests.Session()",
            "        self.session.headers.update(",
            "            {",
            "                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',",
            "                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',",
            "            }",
            "        )",
            "        self.integrator = PaperPDFIntegrator(timeout=self.timeout, session=self.session)",
            "",
            "    def detect_site(self, site: str) -> str:",
            "        host = (urlparse(site).netloc or site).lower()",
            "        if 'arxiv.org' in host:",
            "            return 'arxiv'",
            "        if 'nature.com' in host:",
            "            return 'nature'",
            "        if 'europepmc.org' in host or 'ebi.ac.uk' in host or 'ncbi.nlm.nih.gov/pmc' in site.lower():",
            "            return 'europe_pmc'",
            "        if 'ieeexplore.ieee.org' in host or 'ieee.org' in host:",
            "            return 'ieee'",
            "        raise ValueError(f'暂不支持该论文网站: {site}')",
            "",
            "    def run(self, site: str, keyword: str, max_papers: int, output_dir: str) -> Dict[str, object]:",
            "        start_time = time.perf_counter()",
            "        site_type = self.detect_site(site)",
            "        target_dir = Path(output_dir)",
            "        target_dir.mkdir(parents=True, exist_ok=True)",
            "        saved_files: List[str] = []",
            "        saved_papers: List[Dict[str, str]] = []",
            "        stats = {",
            "            'target': float(max_papers),",
            "            'processed': 0.0,",
            "            'saved': 0.0,",
            "            'skipped': 0.0,",
            "            'failed': 0.0,",
            "            'elapsed_seconds': 0.0,",
            "            'papers_per_second': 0.0,",
            "        }",
            "        if site_type == 'arxiv':",
            "            papers = self._collect_arxiv_papers(keyword=keyword, max_papers=max_papers)",
            "            for paper in papers:",
            "                if int(stats['processed']) >= max_papers:",
            "                    break",
            "                stats['processed'] += 1",
            "                page_url = str(paper.get('page_url') or '')",
            "                title = str(paper.get('title') or '')",
            "                try:",
            "                    result = self._download_arxiv_pdf(page_url=page_url, paper_title=title, target_dir=target_dir)",
            "                except Exception:",
            "                    stats['failed'] += 1",
            "                    continue",
            "                if result['skipped']:",
            "                    stats['skipped'] += 1",
            "                    continue",
            "                stats['saved'] += 1",
            "                file_path = str(Path(str(result['file_path'])).resolve())",
            "                saved_files.append(file_path)",
            "                saved_papers.append({'title': str(result['title']), 'file_path': file_path, 'source_url': page_url})",
            "        else:",
            "            article_urls = self._collect_article_urls(keyword=keyword, site_type=site_type, max_papers=max_papers)",
            "            for page_url in article_urls:",
            "                if int(stats['processed']) >= max_papers:",
            "                    break",
            "                stats['processed'] += 1",
            "                try:",
            "                    result = self.integrator.crawl_and_download(page_url=page_url, download_dir=str(target_dir), skip_existing=True)",
            "                except Exception:",
            "                    stats['failed'] += 1",
            "                    continue",
            "                if result.skipped:",
            "                    stats['skipped'] += 1",
            "                else:",
            "                    stats['saved'] += 1",
            "                    file_path = str(Path(result.file_path).resolve())",
            "                    saved_files.append(file_path)",
            "                    saved_papers.append({'title': Path(file_path).stem, 'file_path': file_path, 'source_url': page_url})",
            "        elapsed = time.perf_counter() - start_time",
            "        stats['elapsed_seconds'] = elapsed",
            "        stats['papers_per_second'] = (stats['processed'] / elapsed) if elapsed > 0 else 0.0",
            "        return {",
            "            'site_type': site_type,",
            "            'saved_files': sorted(saved_files),",
            "            'saved_papers': saved_papers,",
            "            'saved_count': int(stats['saved']),",
            "            'stats': stats,",
            "        }",
            "",
            "    def _collect_article_urls(self, keyword: str, site_type: str, max_papers: int) -> List[str]:",
            "        if site_type == 'arxiv':",
            "            return self._collect_arxiv_urls(keyword=keyword, max_papers=max_papers)",
            "        if site_type == 'ieee':",
            "            return self._collect_ieee_urls(keyword=keyword, max_papers=max_papers)",
            "        if site_type == 'europe_pmc':",
            "            return self._collect_europe_pmc_urls(keyword=keyword, max_papers=max_papers)",
            "        return self._collect_nature_urls(keyword=keyword, max_papers=max_papers)",
            "",
            "    def _normalize_keyword_expression(self, keyword: str) -> str:",
            "        text = (keyword or '').replace('（', '(').replace('）', ')')",
            "        text = re.sub(r'\\s+', ' ', text).strip()",
            "        text = re.sub(r'\\b(or|and|not)\\b', lambda m: m.group(1).upper(), text, flags=re.IGNORECASE)",
            "        return text or 'all'",
            "",
            "    def _format_arxiv_search_query(self, keyword: str) -> str:",
            "        expr = self._normalize_keyword_expression(keyword)",
            "        if re.search(r'\\b(OR|AND|NOT)\\b', expr):",
            "            return f'all:({expr})'",
            "        return f'all:{expr}'",
            "",
            "    def _build_arxiv_search_queries(self, keyword: str) -> List[str]:",
            "        expr = self._normalize_keyword_expression(keyword)",
            "        queries: List[str] = []",
            "        if re.search(r'\\b(OR|AND|NOT)\\b', expr):",
            "            if '(' not in expr and ')' not in expr:",
            "                tokens = re.split(r'\\b(OR|AND|NOT)\\b', expr)",
            "                fielded_parts: List[str] = []",
            "                for token in tokens:",
            "                    token = token.strip()",
            "                    if not token:",
            "                        continue",
            "                    if token in {'OR', 'AND', 'NOT'}:",
            "                        fielded_parts.append(token)",
            "                        continue",
            "                    if ':' in token:",
            "                        fielded_parts.append(token)",
            "                    else:",
            "                        fielded_parts.append(f'all:{token}')",
            "                if fielded_parts:",
            "                    queries.append(' '.join(fielded_parts))",
            "            queries.append(f'all:({expr})')",
            "            queries.append(f'all:{expr}')",
            "        else:",
            "            queries.append(f'all:{expr}')",
            "        deduped: List[str] = []",
            "        seen = set()",
            "        for q in queries:",
            "            if q in seen:",
            "                continue",
            "            seen.add(q)",
            "            deduped.append(q)",
            "        return deduped",
            "",
            "    def _collect_arxiv_papers(self, keyword: str, max_papers: int) -> List[Dict[str, str]]:",
            "        api_url = 'https://export.arxiv.org/api/query'",
            "        for search_query in self._build_arxiv_search_queries(keyword):",
            "            params = {",
            "                'search_query': search_query,",
            "                'start': 0,",
            "                'max_results': max(max_papers * 3, 50),",
            "                'sortBy': 'submittedDate',",
            "                'sortOrder': 'descending',",
            "            }",
            "            try:",
            "                response = self.session.get(api_url, params=params, timeout=self.timeout)",
            "            except Exception:",
            "                continue",
            "            if response.status_code != 200:",
            "                response.close()",
            "                continue",
            "            soup = BeautifulSoup(response.text, 'xml')",
            "            response.close()",
            "            papers: List[Dict[str, str]] = []",
            "            seen = set()",
            "            for entry in soup.find_all('entry'):",
            "                id_tag = entry.find('id')",
            "                title_tag = entry.find('title')",
            "                if not id_tag:",
            "                    continue",
            "                page_url = (id_tag.text or '').strip()",
            "                if not page_url:",
            "                    continue",
            "                if '/abs/' in page_url:",
            "                    head, tail = page_url.rsplit('/', 1)",
            "                    tail = re.sub(r'v\\d+$', '', tail)",
            "                    page_url = f'{head}/{tail}'",
            "                if page_url in seen:",
            "                    continue",
            "                seen.add(page_url)",
            "                title = re.sub(r'\\s+', ' ', (title_tag.text or '').strip()) if title_tag else ''",
            "                papers.append({'page_url': page_url, 'title': title})",
            "                if len(papers) >= max(max_papers * 3, 50):",
            "                    break",
            "            if papers:",
            "                return papers",
            "        return []",
            "",
            "    def _collect_arxiv_urls(self, keyword: str, max_papers: int) -> List[str]:",
            "        papers = self._collect_arxiv_papers(keyword=keyword, max_papers=max_papers)",
            "        return [paper['page_url'] for paper in papers if paper.get('page_url')]",
            "",
            "    def _sanitize_filename(self, name: str) -> str:",
            "        clean = re.sub(r'[\\\\/:*?\\\"<>|]+', ' ', name)",
            "        clean = re.sub(r'\\s+', ' ', clean).strip().rstrip('.')",
            "        return clean[:180] or 'untitled'",
            "",
            "    def _download_arxiv_pdf(self, page_url: str, paper_title: str, target_dir: Path) -> Dict[str, object]:",
            "        paper_id = page_url.rstrip('/').split('/abs/')[-1].strip()",
            "        if not paper_id:",
            "            raise ValueError('无效的 arXiv 论文地址')",
            "        filename = f'{self._sanitize_filename(paper_title or paper_id)}.pdf'",
            "        file_path = target_dir / filename",
            "        if file_path.exists():",
            "            return {'skipped': True, 'file_path': str(file_path), 'title': paper_title or paper_id}",
            "        pdf_url = f'https://arxiv.org/pdf/{paper_id}.pdf'",
            "        response = self.session.get(pdf_url, timeout=self.timeout, stream=True)",
            "        if response.status_code != 200:",
            "            response.close()",
            "            raise ValueError(f'下载 arXiv PDF 失败: {pdf_url}')",
            "        with file_path.open('wb') as fp:",
            "            for chunk in response.iter_content(chunk_size=1024 * 128):",
            "                if chunk:",
            "                    fp.write(chunk)",
            "        response.close()",
            "        return {'skipped': False, 'file_path': str(file_path), 'title': paper_title or paper_id}",
            "",
            "    def _collect_nature_urls(self, keyword: str, max_papers: int) -> List[str]:",
            "        encoded = quote(self._normalize_keyword_expression(keyword))",
            "        seen = set()",
            "        urls: List[str] = []",
            "        max_pages = max(2, min(12, max_papers + 2))",
            "        for page in range(1, max_pages + 1):",
            "            search_url = f'https://www.nature.com/search?q={encoded}&order=relevance&page={page}'",
            "            try:",
            "                response = self.session.get(search_url, timeout=self.timeout)",
            "            except Exception:",
            "                continue",
            "            soup = BeautifulSoup(response.text, 'html.parser')",
            "            response.close()",
            "            for anchor in soup.select('a[href]'):",
            "                href = (anchor.get('href') or '').strip()",
            "                if '/articles/' not in href:",
            "                    continue",
            "                full = urljoin('https://www.nature.com', href).split('?')[0].split('#')[0]",
            "                if not full.startswith('https://www.nature.com/articles/'):",
            "                    continue",
            "                if full in seen:",
            "                    continue",
            "                seen.add(full)",
            "                urls.append(full)",
            "                if len(urls) >= max(max_papers * 3, 50):",
            "                    return urls",
            "        return urls",
            "",
            "    def _collect_ieee_urls(self, keyword: str, max_papers: int) -> List[str]:",
            "        api = 'https://ieeexplore.ieee.org/rest/search'",
            "        query_text = self._normalize_keyword_expression(keyword)",
            "        referer = f'https://ieeexplore.ieee.org/search/searchresult.jsp?newsearch=true&queryText={quote(query_text)}'",
            "        headers = {",
            "            'Accept': 'application/json, text/plain, */*',",
            "            'Content-Type': 'application/json',",
            "            'Origin': 'https://ieeexplore.ieee.org',",
            "            'Referer': referer,",
            "            'X-Requested-With': 'XMLHttpRequest',",
            "        }",
            "        urls: List[str] = []",
            "        seen = set()",
            "        max_pages = max(1, min(8, max_papers // 2 + 2))",
            "        for page in range(1, max_pages + 1):",
            "            payload = {",
            "                'queryText': query_text,",
            "                'highlight': True,",
            "                'returnType': 'SEARCH',",
            "                'rowsPerPage': min(100, max_papers * 2),",
            "                'pageNumber': page,",
            "            }",
            "            try:",
            "                response = self.session.post(api, json=payload, headers=headers, timeout=self.timeout)",
            "            except Exception:",
            "                continue",
            "            if response.status_code != 200:",
            "                response.close()",
            "                continue",
            "            try:",
            "                data = response.json()",
            "            except Exception:",
            "                response.close()",
            "                continue",
            "            response.close()",
            "            records = data.get('records') or []",
            "            if not records:",
            "                break",
            "            for item in records:",
            "                arnumber = str(item.get('articleNumber') or '').strip()",
            "                if not arnumber:",
            "                    continue",
            "                url = f'https://ieeexplore.ieee.org/document/{arnumber}/'",
            "                if url in seen:",
            "                    continue",
            "                seen.add(url)",
            "                urls.append(url)",
            "                if len(urls) >= max(max_papers * 3, 50):",
            "                    return urls",
            "        return urls",
            "",
            "    def _collect_europe_pmc_urls(self, keyword: str, max_papers: int) -> List[str]:",
            "        api = 'https://www.ebi.ac.uk/europepmc/webservices/rest/search'",
            "        query_text = self._normalize_keyword_expression(keyword)",
            "        urls: List[str] = []",
            "        seen = set()",
            "        cursor = '*'",
            "        while len(urls) < max(max_papers * 3, 50):",
            "            params = {",
            "                'query': query_text,",
            "                'resultType': 'core',",
            "                'format': 'json',",
            "                'pageSize': min(100, max(max_papers * 2, 30)),",
            "                'cursorMark': cursor,",
            "            }",
            "            try:",
            "                response = self.session.get(api, params=params, timeout=self.timeout)",
            "            except Exception:",
            "                break",
            "            if response.status_code != 200:",
            "                response.close()",
            "                break",
            "            try:",
            "                data = response.json()",
            "            except Exception:",
            "                response.close()",
            "                break",
            "            response.close()",
            "            result_list = data.get('resultList', {}).get('result', [])",
            "            if not result_list:",
            "                break",
            "            for item in result_list:",
            "                pmcid = str(item.get('pmcid') or '').strip()",
            "                if not pmcid:",
            "                    continue",
            "                url = f'https://europepmc.org/article/PMC/{pmcid}'",
            "                if url in seen:",
            "                    continue",
            "                seen.add(url)",
            "                urls.append(url)",
            "                if len(urls) >= max(max_papers * 3, 50):",
            "                    return urls",
            "            next_cursor = data.get('nextCursorMark')",
            "            if not next_cursor or next_cursor == cursor:",
            "                break",
            "            cursor = next_cursor",
            "        return urls",
            "",
            "",
            "def run_spider(config: Optional[Dict[str, object]] = None) -> Dict[str, object]:",
            "    merged = dict(DEFAULT_CONFIG)",
            "    if config:",
            "        merged.update({k: v for k, v in config.items() if v is not None})",
            "    spider = GeneratedPaperSpider(timeout=int(merged.get('timeout', 25)))",
            "    return spider.run(",
            "        site=str(merged.get('site', SITE)),",
            "        keyword=str(merged.get('keyword', KEYWORD)),",
            "        max_papers=int(merged.get('max_papers', MAX_PAPERS)),",
            "        output_dir=str(merged.get('output_dir', OUTPUT_DIR)),",
            "    )",
            "",
            "",
            "def _build_parser() -> argparse.ArgumentParser:",
            "    parser = argparse.ArgumentParser()",
            "    parser.add_argument('--site', type=str, default=SITE)",
            "    parser.add_argument('--keyword', type=str, default=KEYWORD)",
            "    parser.add_argument('--max-papers', type=int, default=MAX_PAPERS)",
            "    parser.add_argument('--out', type=str, default=OUTPUT_DIR)",
            "    parser.add_argument('--timeout', type=int, default=TIMEOUT)",
            "    return parser",
            "",
            "",
            "def _ok(data: Dict[str, object], message: str = 'ok') -> Dict[str, object]:",
            "    return {",
            "        'ok': True,",
            "        'error_code': '',",
            "        'message': message,",
            "        'data': data,",
            "    }",
            "",
            "",
            "def _fail(message: str, error_code: str = 'RUNTIME_ERROR', data: Optional[Dict[str, object]] = None) -> Dict[str, object]:",
            "    return {",
            "        'ok': False,",
            "        'error_code': error_code,",
            "        'message': message,",
            "        'data': data or {},",
            "    }",
            "",
            "",
            "def main():",
            "    args = _build_parser().parse_args()",
            "    try:",
            "        if not args.site or not args.keyword:",
            "            raise ValueError('搜索模式需要提供 --site 和 --keyword')",
            "        result = run_spider(",
            "            {",
            "                'site': args.site,",
            "                'keyword': args.keyword,",
            "                'max_papers': args.max_papers,",
            "                'output_dir': args.out,",
            "                'timeout': args.timeout,",
            "            }",
            "        )",
            "        payload = _ok(result, message='crawl_finished')",
            "    except Exception as exc:",
            "        payload = _fail(str(exc), error_code='RUNTIME_ERROR')",
            "    print(json.dumps(payload, ensure_ascii=False))",
            "",
            "",
            "if __name__ == '__main__':",
            "    main()",
        ]
        return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", type=str, default="")
    parser.add_argument("--keyword", type=str, default="")
    parser.add_argument("--max-papers", type=int, default=20)
    parser.add_argument("--out", type=str, default="files/auto_papers")
    parser.add_argument("--generate-file", type=str, default="")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def _ok(data: Dict[str, object], message: str = "ok") -> Dict[str, object]:
    return {
        "ok": True,
        "error_code": "",
        "message": message,
        "data": data,
    }


def _fail(message: str, error_code: str = "RUNTIME_ERROR", data: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    return {
        "ok": False,
        "error_code": error_code,
        "message": message,
        "data": data or {},
    }


def main():
    args = _build_parser().parse_args()
    generator = PaperSpiderAutoGenerator()
    try:
        if args.generate_file:
            if not args.site or not args.keyword:
                raise ValueError("生成脚本模式需要同时提供 --site 和 --keyword")
            created_file = generator.generate_spider_file(
                site=args.site,
                keyword=args.keyword,
                output_file=args.generate_file,
                max_papers=args.max_papers,
                output_dir=args.out,
            )
            payload = _ok({"generated_file": created_file}, message="template_generated")
            print(json.dumps(payload, ensure_ascii=False))
            return
        if args.dry_run:
            if not args.site or not args.keyword:
                raise ValueError("dry-run 需要同时提供 --site 和 --keyword")
            site_type = generator.detect_site(args.site)
            payload = _ok({"site_type": site_type, "keyword": args.keyword, "max_papers": args.max_papers, "out": args.out}, message="dry_run")
            print(json.dumps(payload, ensure_ascii=False))
            return
        if not args.site or not args.keyword:
            raise ValueError("搜索模式需要提供 --site 和 --keyword")
        created_file = generator.generate_spider_file(
            site=args.site,
            keyword=args.keyword,
            output_file=args.generate_file or args.out,
            max_papers=args.max_papers,
            output_dir=args.out,
        )
        result = generator.run(
            site=args.site,
            keyword=args.keyword,
            max_papers=args.max_papers,
            output_dir=args.out,
        )
        result["generated_file"] = created_file
        payload = _ok(result, message="search_crawl_finished")
    except Exception as exc:
        payload = _fail(str(exc), error_code="RUNTIME_ERROR")
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()

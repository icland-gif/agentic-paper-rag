import json
import os
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup


class SpiderCodeGenerator:
    def __init__(self, timeout: int = 30):
        self.timeout = max(10, int(timeout))
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
            }
        )

    def analyze_site(self, site_url: str) -> Dict[str, Any]:
        host = urlparse(site_url).netloc or site_url
        result = {
            "url": site_url,
            "host": host,
            "site_name": self._extract_site_name(host),
            "analysis_time": time.time(),
            "structure": {},
            "detected_features": [],
            "search_url_pattern": "",
            "article_url_pattern": "",
            "pdf_url_pattern": "",
            "requires_javascript": False,
            "uses_api": False,
            "api_endpoint": "",
            "cookies_required": False,
            "headers_required": {},
            "pagination_type": "page_param",
            "pagination_param": "page",
            "suggested_name": self._generate_engine_name(host),
            "anti_scraping": {},
            "site_type": "generic",
        }

        try:
            response = self.session.get(site_url, timeout=self.timeout)
            html_content = response.text
            final_url = response.url
            result["final_url"] = final_url
            result["status_code"] = response.status_code
            response_headers = dict(response.headers)
            response.close()

            if response.status_code != 200:
                result["error"] = f"HTTP {response.status_code}"
                return result

            soup = BeautifulSoup(html_content, "html.parser")

            result["structure"]["title_tag"] = str(soup.title.string).strip() if soup.title else ""
            result["structure"]["meta_description"] = (
                soup.find("meta", attrs={"name": "description"}) or {}
            ).get("content", "")

            detected_features = self._detect_additional_features(soup, html_content)
            result["detected_features"] = detected_features

            site_type_map = {
                "is_semantic_scholar": "semantic_scholar",
                "is_pubmed": "pubmed",
                "is_google_scholar": "google_scholar",
                "is_sciencedirect": "sciencedirect",
                "is_springer": "springer",
                "is_wiley": "wiley",
                "is_acm": "acm",
                "is_ieee": "ieee",
            }
            for feature, site_type in site_type_map.items():
                if feature in detected_features:
                    result["site_type"] = site_type
                    break

            article_links = self._find_article_links(soup, site_url)
            result["structure"]["sample_article_links"] = article_links[:10]

            search_form = self._find_search_form(soup)
            if search_form:
                result["detected_features"].append("has_search_form")
                result["structure"]["search_form_action"] = search_form.get("action", "")
                result["structure"]["search_form_method"] = search_form.get("method", "get")
                result["structure"]["search_input_name"] = search_form.get("input_name", "")

            pagination_info = self._detect_pagination(soup, site_url)
            result["pagination_type"] = pagination_info.get("type", "page_param")
            result["pagination_param"] = pagination_info.get("param", "page")
            result["structure"]["sample_pagination_urls"] = pagination_info.get("sample_urls", [])

            api_info = self._detect_api(html_content, site_url)
            if api_info.get("found"):
                result["uses_api"] = True
                result["api_endpoint"] = api_info.get("endpoint", "")
                result["detected_features"].append("uses_json_api")

            pdf_links = self._find_pdf_links(soup, site_url)
            if pdf_links:
                result["detected_features"].append("has_pdf_links")
                result["pdf_url_pattern"] = self._extract_pattern(pdf_links[:5])

            anti_scraping = self._detect_anti_scraping(soup, html_content, response_headers)
            result["anti_scraping"] = anti_scraping
            if anti_scraping.get("requires_js"):
                result["requires_javascript"] = True

            result["search_url_pattern"] = self._build_search_url_pattern(site_url, search_form, pagination_info, result["site_type"])

        except requests.Timeout:
            result["error"] = "请求超时"
        except requests.RequestException as e:
            result["error"] = f"网络错误: {str(e)}"
        except Exception as e:
            result["error"] = f"解析错误: {str(e)}"

        return result

    def _extract_site_name(self, host: str) -> str:
        name = host.replace("www.", "").split(".")[0]
        return name.capitalize()

    def _generate_engine_name(self, host: str) -> str:
        clean = host.replace("www.", "").replace(".com", "").replace(".org", "").replace(".edu", "")
        parts = clean.split(".")
        if len(parts) >= 2:
            return f"{parts[-2]}_{parts[-1]}_engine"
        return f"{clean}_engine"

    def _find_article_links(self, soup: BeautifulSoup, base_url: str) -> List[str]:
        links = []
        seen = set()
        for a in soup.find_all("a", href=True):
            href = a.get("href", "")
            if not href or href.startswith("#") or href.startswith("javascript:"):
                continue
            full_url = urljoin(base_url, href)
            parsed = urlparse(full_url)
            if parsed.netloc == urlparse(base_url).netloc and parsed.path:
                path_lower = parsed.path.lower()
                if any(kw in path_lower for kw in ["article", "paper", "pdf", "publication", "research", "abs", "full"]):
                    if full_url not in seen:
                        seen.add(full_url)
                        links.append(full_url)
        return links

    def _find_search_form(self, soup: BeautifulSoup) -> Dict[str, str]:
        form_info = {}
        forms = soup.find_all("form")
        for form in forms:
            action = form.get("action", "")
            method = form.get("method", "get").lower()
            inputs = form.find_all("input")
            search_input = None
            for inp in inputs:
                inp_type = inp.get("type", "text").lower()
                inp_name = inp.get("name", "")
                if inp_type == "search" or "search" in inp_name.lower() or "query" in inp_name.lower() or "keyword" in inp_name.lower():
                    search_input = inp_name
                    break
            if search_input or method == "get":
                form_info["action"] = action
                form_info["method"] = method
                form_info["input_name"] = search_input or "q"
                break
        return form_info

    def _detect_additional_features(self, soup: BeautifulSoup, html_content: str) -> List[str]:
        features = []
        if soup.select(".article") or soup.select("[class*='article']"):
            features.append("has_article_class")
        if soup.select(".pdf") or soup.select("[class*='pdf']"):
            features.append("has_pdf_class")
        if html_content.count("arxiv.org") > 0:
            features.append("references_arxiv")
        if "crossref" in html_content.lower():
            features.append("uses_crossref")
        if "doi.org" in html_content:
            features.append("has_doi")
        if "semantic scholar" in html_content.lower():
            features.append("is_semantic_scholar")
        if "pubmed" in html_content.lower() or "ncbi.nlm.nih.gov" in html_content.lower():
            features.append("is_pubmed")
        if "googlescholar" in html_content.lower() or "scholar.google" in html_content.lower():
            features.append("is_google_scholar")
        if "sciencedirect" in html_content.lower() or "elsevier" in html_content.lower():
            features.append("is_sciencedirect")
        if "springer" in html_content.lower() or "springernature" in html_content.lower():
            features.append("is_springer")
        if "wiley" in html_content.lower():
            features.append("is_wiley")
        if " ACM " in html_content or "dl.acm.org" in html_content.lower():
            features.append("is_acm")
        if "ieee" in html_content.lower():
            features.append("is_ieee")
        return features

    def _detect_anti_scraping(self, soup: BeautifulSoup, html_content: str, response_headers: Dict) -> Dict[str, Any]:
        """Detect anti-scraping measures"""
        detection = {
            "has_cloudflare": False,
            "has_captcha": False,
            "has_rate_limit": False,
            "has_ip_block": False,
            "requires_cookie": False,
            "requires_js": False,
            "protection_level": "none",
            "recommendations": [],
        }

        content_lower = html_content.lower()

        if "cloudflare" in content_lower or "cf-challenge" in content_lower or "cloudflare-nginx" in content_lower:
            detection["has_cloudflare"] = True
            detection["requires_js"] = True
            detection["protection_level"] = "high"
            detection["recommendations"].append("需要使用Selenium或Playwright绕过Cloudflare")

        if "captcha" in content_lower or "recaptcha" in content_lower or "hcaptcha" in content_lower:
            detection["has_captcha"] = True
            detection["protection_level"] = "high"
            detection["recommendations"].append("需要解决验证码，建议使用第三方验证码服务")

        if "rate limit" in content_lower or "too many requests" in content_lower or "429" in content_lower:
            detection["has_rate_limit"] = True
            detection["recommendations"].append("需要降低请求频率，添加延时")

        if "access denied" in content_lower or "forbidden" in content_lower or "403" in content_lower:
            detection["has_ip_block"] = True
            detection["recommendations"].append("可能被IP封禁，建议使用代理池")

        set_cookie = response_headers.get("Set-Cookie", "") if response_headers else ""
        if set_cookie:
            detection["requires_cookie"] = True

        if "window.location" in html_content or "window.__NEXT_DATA__" in html_content:
            detection["requires_js"] = True
            if detection["protection_level"] == "none":
                detection["protection_level"] = "medium"
            detection["recommendations"].append("网站需要JavaScript渲染，建议使用Selenium")

        return detection

    def _detect_pagination(self, soup: BeautifulSoup, base_url: str) -> Dict[str, Any]:
        pagination_info = {"type": "page_param", "param": "page", "sample_urls": []}
        page_params = ["page", "p", "pg", "pagenum", "pageNo", "pn"]
        links = soup.find_all("a", href=True)
        sample_pagination = []

        for link in links:
            href = link.get("href", "")
            if not href:
                continue
            parsed = urlparse(urljoin(base_url, href))
            query = parsed.query
            if not query:
                continue
            params = dict(p.split("=") for p in query.split("&") if "=" in p)
            for param in page_params:
                if param in params:
                    pagination_info["param"] = param
                    pagination_info["sample_urls"].append(urljoin(base_url, href))
                    break

        nav_elements = soup.select("nav, .pagination, .pager, [class*='page'], [class*='pagination']")
        if nav_elements:
            pagination_info["type"] = "navigation_element"

        return pagination_info

    def _detect_api(self, html_content: str, base_url: str) -> Dict[str, Any]:
        api_info = {"found": False, "endpoint": ""}
        patterns = [
            r'(?:api|rest|json)[/-]?(?:v\d+\.)?[/-]?search[?"\'&/]',
            r'"(https?://[^"]*(?:api|search)[^"]*)"',
            r'fetch\(["\']([^"\']*(?:api|search)[^"\']*)["\']',
        ]
        for pattern in patterns:
            match = re.search(pattern, html_content, re.IGNORECASE)
            if match:
                api_info["found"] = True
                api_info["endpoint"] = match.group(1) if match.groups() else match.group(0)
                break
        return api_info

    def _find_pdf_links(self, soup: BeautifulSoup, base_url: str) -> List[str]:
        links = []
        for a in soup.find_all("a", href=True):
            href = a.get("href", "")
            if ".pdf" in href.lower():
                full_url = urljoin(base_url, href)
                links.append(full_url)
        return links

    def _extract_pattern(self, urls: List[str]) -> str:
        if not urls:
            return ""
        if len(urls) == 1:
            return urls[0]
        common_prefix = os.path.commonprefix(urls)
        if common_prefix:
            return common_prefix + "..."
        return urls[0]

    def _build_search_url_pattern(self, base_url: str, search_form: Dict, pagination_info: Dict, site_type: str = "generic") -> str:
        if search_form.get("action"):
            action = search_form["action"]
            if not action.startswith("http"):
                action = urljoin(base_url, action)
            input_name = search_form.get("input_name", "q")
            return f"{action}?{input_name}=<KEYWORD>"

        site_search_patterns = {
            "semantic_scholar": "https://www.semanticscholar.org/search?q=<KEYWORD>&sort=relevance",
            "pubmed": "https://pubmed.ncbi.nlm.nih.gov/?term=<KEYWORD>",
            "google_scholar": "https://scholar.google.com/scholar?q=<KEYWORD>",
            "sciencedirect": "https://www.sciencedirect.com/search?query=<KEYWORD>",
            "springer": "https://link.springer.com/search?query=<KEYWORD>",
            "wiley": "https://onlinelibrary.wiley.com/search/search?query=<KEYWORD>",
            "acm": "https://dl.acm.org/action/doSearch?AllField=<KEYWORD>",
            "ieee": "https://ieeexplore.ieee.org/search/searchresult.jsp?newsearch=true&queryText=<KEYWORD>",
        }

        if site_type in site_search_patterns:
            return site_search_patterns[site_type]

        parsed = urlparse(base_url)
        param = pagination_info.get("param", "page")
        if parsed.query:
            return f"{parsed.scheme}://{parsed.netloc}{parsed.path}?{parsed.query}&{param}=1&{search_form.get('input_name', 'q')}=<KEYWORD>"
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}?{param}=1&{search_form.get('input_name', 'q')}=<KEYWORD>"

    def generate_engine_code(self, analysis_result: Dict[str, Any], engine_name: Optional[str] = None) -> str:
        if analysis_result.get("error"):
            raise ValueError(f"无法生成代码: {analysis_result['error']}")

        host = analysis_result.get("host", "unknown")
        site_name = analysis_result.get("site_name", "Unknown")
        suggested_name = analysis_result.get("suggested_name", f"{host}_engine")
        engine_name = engine_name or suggested_name

        search_pattern = analysis_result.get("search_url_pattern", "")
        article_links = analysis_result.get("structure", {}).get("sample_article_links", [])
        pdf_pattern = analysis_result.get("pdf_url_pattern", "")

        code = f'''"""
Auto-Generated Spider Engine for {site_name}
Generated at: {time.strftime("%Y-%m-%d %H:%M:%S")}
Site: {host}
"""

import re
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

try:
    from crawler_module.engines import BaseCrawlEngine, CrawlEngineContext, ProgressCallback
except ImportError:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from crawler_module.engines import BaseCrawlEngine, CrawlEngineContext, ProgressCallback


class {engine_name.title().replace("_", "")}Spider:
    """Auto-generated spider for {host}"""

    def __init__(self, timeout: int = 30):
        self.timeout = max(10, int(timeout))
        self.session = requests.Session()
        self.session.headers.update((
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
        ))
        self._stop = False

    def stop(self):
        self._stop = True

    def _collect_article_urls(self, keyword: str, max_results: int = 20) -> List[str]:
        """Collect article URLs based on keyword search"""
        encoded_keyword = quote(keyword)
        search_url = "{search_pattern}".replace("<KEYWORD>", encoded_keyword)
        if not search_url.startswith("http"):
            search_url = "https://{host}" + search_url

        urls = []
        page = 1
        max_pages = max(5, (max_results // 10) + 2)

        while len(urls) < max_results and page <= max_pages and not self._stop:
            try:
                page_url = search_url
                if "?" in page_url:
                    page_url = f"{{search_url}}&page={{page}}"
                else:
                    page_url = f"{{search_url}}?page={{page}}"

                response = self.session.get(page_url.format(search_url=search_url.split("?")[0], page=page), timeout=self.timeout)
                if response.status_code != 200:
                    response.close()
                    break

                soup = BeautifulSoup(response.text, "html.parser")
                response.close()

                found_on_page = 0
                for a in soup.find_all("a", href=True):
                    href = a.get("href", "")
                    if not href or href.startswith("#") or "javascript" in href.lower():
                        continue

                    full_url = urljoin("https://{host}", href)
                    parsed = urlparse(full_url)

                    if parsed.netloc and "{host}" in parsed.netloc and self._is_article_url(parsed.path):
                        if full_url not in urls:
                            urls.append(full_url)
                            found_on_page += 1
                            if len(urls) >= max_results:
                                break

                if found_on_page == 0:
                    break

                page += 1
                time.sleep(1)

            except Exception:
                break

        return urls[:max_results]

    def _is_article_url(self, path: str) -> bool:
        """Check if URL path looks like an article page"""
        article_patterns = [
            r"/article/", r"/paper/", r"/publication/", r"/abs/", r"/full/",
            r"/pdf/", r"/doi/", r"/10\.", r"/research/"
        ]
        path_lower = path.lower()
        return any(re.search(p, path_lower) for p in article_patterns)

    def _extract_pdf_url(self, article_url: str) -> Optional[str]:
        """Extract PDF download URL from article page"""
        try:
            response = self.session.get(article_url, timeout=self.timeout)
            if response.status_code != 200:
                response.close()
                return None

            soup = BeautifulSoup(response.text, "html.parser")
            response.close()

            for a in soup.find_all("a", href=True):
                href = a.get("href", "")
                if ".pdf" in href.lower() or "pdf" in a.get("class", []) or "download" in href.lower():
                    full_url = urljoin(article_url, href)
                    if full_url.endswith(".pdf") or ".pdf?" in full_url:
                        return full_url

            return None
        except Exception:
            return None

    def crawl(self, keyword: str, output_dir: str, max_results: int = 20, progress_callback: Optional[Callable] = None) -> Dict[str, Any]:
        """Main crawling method"""
        self._stop = False
        from pathlib import Path
        import os

        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        article_urls = self._collect_article_urls(keyword, max_results)
        downloaded = 0
        failed = 0
        results = []

        for idx, article_url in enumerate(article_urls, 1):
            if self._stop:
                break

            if progress_callback:
                progress_callback(idx, len(article_urls), article_url)

            try:
                pdf_url = self._extract_pdf_url(article_url)
                if pdf_url:
                    filename = self._sanitize_filename(article_url.split("/")[-1]) + ".pdf"
                    file_path = output_path / filename

                    if not file_path.exists():
                        pdf_response = self.session.get(pdf_url, timeout=self.timeout, stream=True)
                        if pdf_response.status_code == 200:
                            with open(file_path, "wb") as f:
                                for chunk in pdf_response.iter_content(chunk_size=8192):
                                    if chunk:
                                        f.write(chunk)
                            downloaded += 1
                            results.append({{"url": article_url, "pdf_url": pdf_url, "file_path": str(file_path), "status": "success"}})
                        pdf_response.close()
                    else:
                        downloaded += 1
                        results.append({{"url": article_url, "file_path": str(file_path), "status": "skipped"}})
                else:
                    failed += 1
                    results.append({{"url": article_url, "status": "no_pdf"}})

            except Exception as e:
                failed += 1
                results.append({{"url": article_url, "status": "error", "error": str(e)}})

            time.sleep(0.5)

        return {{
            "keyword": keyword,
            "total": len(article_urls),
            "downloaded": downloaded,
            "failed": failed,
            "results": results,
        }}

    def _sanitize_filename(self, filename: str) -> str:
        """Sanitize filename for filesystem"""
        clean = re.sub(r'[\\\\/:*?"<>|]+', ' ', filename)
        clean = re.sub(r'\\s+', ' ', clean).strip()
        return clean[:200] or "untitled"


class {engine_name.title().replace("_", "")}Engine(BaseCrawlEngine):
    """Crawl engine wrapper for {engine_name}"""

    engine_name = "{engine_name}"

    def __init__(self):
        super().__init__()
        self._spider = None

    def run(self, keyword: str, output_dir: str, ctx: CrawlEngineContext, progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        self._spider = {engine_name.title().replace("_", "")}Spider(timeout=30)
        result = self._spider.crawl(keyword, output_dir, ctx.max_papers, progress_callback)
        return {{
            "keyword": keyword,
            "status": "success" if result["downloaded"] > 0 else "failed",
            "count": result["downloaded"],
            "engine": self.engine_name,
            "details": result,
        }}

    def stop(self):
        if self._spider:
            self._spider.stop()


def register_engine():
    """Register this engine with the engine registry"""
    try:
        from crawler_module.engines import engine_registry
        engine_registry.register("{engine_name}", {engine_name.title().replace("_", "")}Engine)
        return True
    except Exception:
        return False
'''

        return code

    def save_engine(self, code: str, engine_name: str) -> str:
        spiders_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "crawler_module", "spiders", "generated")
        os.makedirs(spiders_dir, exist_ok=True)
        filename = f"{engine_name}.py"
        filepath = os.path.join(spiders_dir, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(code)
        return filepath

    def register_engine(self, engine_name: str) -> bool:
        try:
            from crawler_module.engines import engine_registry
            module_name = f"crawler_module.spiders.generated.{engine_name}"
            import importlib
            module = importlib.import_module(module_name)
            engine_class = getattr(module, f"{engine_name.title().replace('_', '')}Engine")
            engine_registry.register(engine_name, lambda: engine_class())
            return True
        except Exception as e:
            return False


def analyze_and_generate(url: str, engine_name: Optional[str] = None) -> Dict[str, Any]:
    generator = SpiderCodeGenerator()
    analysis = generator.analyze_site(url)
    if analysis.get("error"):
        return {"ok": False, "error": analysis["error"]}

    generated_code = generator.generate_engine_code(analysis, engine_name)
    return {
        "ok": True,
        "analysis": analysis,
        "generated_code": generated_code,
        "suggested_name": analysis.get("suggested_name", ""),
    }


def save_and_register(code: str, engine_name: str) -> Dict[str, Any]:
    generator = SpiderCodeGenerator()
    try:
        filepath = generator.save_engine(code, engine_name)
        success = generator.register_engine(engine_name)
        return {
            "ok": success,
            "saved_path": filepath,
            "registered": success,
            "message": "引擎保存并注册成功" if success else "引擎保存成功但注册失败",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def test_crawl(engine_name: str, keyword: str, max_results: int = 5) -> Dict[str, Any]:
    try:
        from crawler_module.engines import engine_registry, CrawlEngineContext
        if engine_name not in engine_registry.names():
            return {"ok": False, "error": f"引擎 '{engine_name}' 未注册"}
        import tempfile
        import os
        with tempfile.TemporaryDirectory() as temp_dir:
            engine = engine_registry.create(engine_name)
            ctx = CrawlEngineContext(
                max_workers=2,
                max_page_retries=2,
                max_papers=max_results,
                enable_realtime_crawler=False,
                request_headers={},
                ip_address="",
            )
            result = engine.run(keyword, temp_dir, ctx)
            return {
                "ok": True,
                "result": result,
                "temp_dir": temp_dir,
            }
    except Exception as e:
        return {"ok": False, "error": str(e)}

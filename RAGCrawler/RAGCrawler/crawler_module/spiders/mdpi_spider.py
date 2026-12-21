import os
import re
import requests
import urllib.parse
import time
from urllib.parse import urljoin
from lxml import etree
import concurrent.futures
import random
from threading import Lock
from concurrent.futures import ThreadPoolExecutor
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC


class MdpiAccessDeniedError(Exception):
    pass


def _write_bytes_with_retry(save_path, content, min_size=1024, attempts=3):
    min_size = max(1, int(min_size or 1))
    attempts = max(1, int(attempts or 1))
    payload = content if isinstance(content, (bytes, bytearray)) else bytes(content or b"")
    for attempt in range(attempts):
        temp_path = f"{save_path}.part"
        try:
            with open(temp_path, "wb") as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            size = os.path.getsize(temp_path) if os.path.exists(temp_path) else 0
            if size >= min_size:
                if os.path.exists(save_path):
                    try:
                        os.remove(save_path)
                    except OSError:
                        pass
                os.replace(temp_path, save_path)
                final_size = os.path.getsize(save_path) if os.path.exists(save_path) else 0
                if final_size >= min_size:
                    return True
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except (IOError, OSError) as e:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
        if attempt < attempts - 1:
            time.sleep(0.35 * (attempt + 1))
    if os.path.exists(save_path):
        try:
            if os.path.getsize(save_path) < min_size:
                os.remove(save_path)
        except OSError:
            pass
    return False

class MdpiSpider:
    def __init__(
        self,
        base_headers=None,
        cookie_string=None,
        proxies=None,
        request_timeout=30,
        max_workers=1,
        min_request_interval=1.5,
        max_request_interval=3.5,
    ):
        self.user_agents = [
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:89.0) Gecko/20100101 Firefox/89.0",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/14.1.2 Safari/605.1.15",
        ]
        self.base_headers = {
            "User-Agent": self.user_agents[0],
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
            "Referer": "https://www.mdpi.com/",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
        }
        if base_headers:
            self.base_headers.update(base_headers)
        self.cookies = self._parse_cookie_string(cookie_string) if cookie_string else {}
        self.runtime_headers = {}
        self.runtime_proxy = ""
        self.proxies = proxies
        self.request_timeout = request_timeout
        self.session = requests.Session()
        self.downloaded_count = 0
        self.access_denied_count = 0
        self.count_lock = Lock()
        self.stop_download = False
        self.max_papers = 0
        self.progress_callback = None
        self.max_workers = max(1, max_workers)
        self.min_request_interval = max(0.2, min_request_interval)
        self.max_request_interval = max(self.min_request_interval, max_request_interval)

    def stop(self):
        print("Stopping MDPI Spider...")
        self.stop_download = True

    def set_runtime_config(self, request_headers=None, ip_address: str = ""):
        self.runtime_headers = dict(request_headers or {})
        proxy_value = str(ip_address or "").strip()
        self.runtime_proxy = proxy_value
        if self.runtime_headers:
            self.base_headers.update(self.runtime_headers)
        if proxy_value:
            self.proxies = {"http": proxy_value, "https": proxy_value}
            self.session.proxies.update(self.proxies)

    def _parse_cookie_string(self, cookie_string):
        cookie_dict = {}
        for pair in cookie_string.split(";"):
            pair = pair.strip()
            if not pair or "=" not in pair:
                continue
            key, value = pair.split("=", 1)
            cookie_dict[key.strip()] = value.strip()
        return cookie_dict

    def _build_headers(self, randomize_user_agent=True):
        headers = dict(self.base_headers)
        if randomize_user_agent:
            headers["User-Agent"] = random.choice(self.user_agents)
        return headers

    def _normalize_keyword(self, key):
        normalized_key = re.sub(r"\s+OR\s+", "+OR+", key, flags=re.IGNORECASE)
        normalized_key = re.sub(r"\s+AND\s+", "+AND+", normalized_key, flags=re.IGNORECASE)
        return normalized_key.strip()

    def _sleep_between_requests(self):
        time.sleep(random.uniform(self.min_request_interval, self.max_request_interval))

    def get_search_results(self, url, headers):
        print(f"[DEBUG] Fetching URL: {url}")
        max_retries = 3
        denied_retries = 0
        for attempt in range(max_retries):
            try:
                self._sleep_between_requests()
                resp = self.session.get(
                    url,
                    headers=headers,
                    cookies=self.cookies,
                    timeout=self.request_timeout,
                    proxies=self.proxies,
                )
                print(f"[DEBUG] Status Code: {resp.status_code}")
                if resp.status_code == 200:
                    page_text_lower = str(resp.text or "").lower()
                    blocked_markers = (
                        "access denied",
                        "you don't have permission to access",
                        "errors.edgesuite.net",
                    )
                    if any(marker in page_text_lower for marker in blocked_markers):
                        denied_retries += 1
                        wait_seconds = (6 * (attempt + 1)) + random.uniform(1.0, 3.0)
                        print(
                            f"[WARN] Access denied page detected. Retrying in {wait_seconds:.1f} seconds..."
                        )
                        time.sleep(wait_seconds)
                        headers = self._build_headers(randomize_user_agent=True)
                        continue
                    tree = etree.HTML(resp.text)
                    address = tree.xpath('//div[contains(@class, "label") and contains(@class, "label__btn")]/a/@href')
                    if not address:
                        address = tree.xpath('//div[contains(@class, "article-content")]//a[@class="title-link"]/@href')
                    title = tree.xpath('//a[@class="title-link"]/text()')
                    if not address or not title:
                        anti_bot_markers = (
                            "publisher of open access journals",
                            "captcha",
                            "recaptcha",
                            "cf-chl",
                            "verify you are a human",
                        )
                        if any(marker in page_text_lower for marker in anti_bot_markers):
                            denied_retries += 1
                            wait_seconds = (6 * (attempt + 1)) + random.uniform(1.0, 3.0)
                            print(
                                f"[WARN] Anti-bot page detected. Retrying in {wait_seconds:.1f} seconds..."
                            )
                            time.sleep(wait_seconds)
                            headers = self._build_headers(randomize_user_agent=True)
                            continue
                    min_len = min(len(address), len(title))
                    return address[:min_len], title[:min_len]
                if resp.status_code == 403:
                    denied_retries += 1
                    wait_seconds = (6 * (attempt + 1)) + random.uniform(1.0, 3.0)
                    print(f"[WARN] 403 Forbidden detected. Retrying in {wait_seconds:.1f} seconds...")
                    time.sleep(wait_seconds)
                    headers = self._build_headers(randomize_user_agent=True)
                    continue
                return [], []
            except requests.RequestException as exc:
                print(f"[WARN] Request error: {exc}. Retrying...")
                time.sleep(3)
        if denied_retries >= max_retries:
            raise MdpiAccessDeniedError("MDPI 403 Access Denied，当前出口IP受限，请启用代理池后重试")
        print("[ERROR] Max retries reached for search results.")
        return [], []

    def download_paper(
        self,
        address_url,
        title_info,
        file_name,
        headers,
        retry=3,
    ):
        if self.stop_download:
            return False
        valid_title = re.sub(r'[\\/*?:"<>|]', "", title_info.strip())
        dir_len = len(os.path.abspath(file_name))
        max_filename_len = max(50, 240 - dir_len)
        if len(valid_title) > max_filename_len:
            valid_title = valid_title[:max_filename_len]
        save_path = os.path.join(file_name, f"{valid_title}.pdf")
        if os.path.exists(save_path) and os.path.getsize(save_path) > 1024:
            with self.count_lock:
                if self.downloaded_count >= self.max_papers:
                    self.stop_download = True
                    return False
                self.downloaded_count += 1
                current_downloaded = self.downloaded_count
            print(f"{valid_title}.pdf已存在且有效，计入进度 (已下载: {current_downloaded} 篇)")
            if self.progress_callback:
                try:
                    self.progress_callback(current_downloaded, self.max_papers, valid_title)
                except Exception:
                    pass
            return True
        if os.path.exists(save_path):
            try:
                os.remove(save_path)
            except OSError:
                pass
        try:
            if self.progress_callback:
                try:
                    with self.count_lock:
                        current_downloaded = self.downloaded_count
                    self.progress_callback(current_downloaded, self.max_papers, f"下载中：{valid_title}")
                except Exception:
                    pass
            self._sleep_between_requests()
            with self.session.get(
                address_url,
                cookies=self.cookies,
                headers=headers,
                stream=True,
                timeout=self.request_timeout,
                proxies=self.proxies,
            ) as passage_response:
                if passage_response.status_code == 403:
                    with self.count_lock:
                        self.access_denied_count += 1
                    raise requests.HTTPError(
                        f"403 Client Error: Forbidden for url: {address_url}",
                        response=passage_response,
                    )
                passage_response.raise_for_status()
                if not _write_bytes_with_retry(save_path, passage_response.content, min_size=1024, attempts=3):
                    return False
            if os.path.getsize(save_path) < 1024:
                os.remove(save_path)
                return False
            with self.count_lock:
                self.downloaded_count += 1
                print(f"下载成功 (已下载: {self.downloaded_count} 篇): {valid_title}.pdf")
                if self.progress_callback:
                    try:
                        self.progress_callback(self.downloaded_count, self.max_papers, valid_title)
                    except Exception:
                        pass
            return True
        except requests.RequestException as exc:
            if "403" in str(exc):
                with self.count_lock:
                    self.access_denied_count += 1
            if retry > 0:
                print(f"下载失败 (将重试 {retry} 次): {title_info}，链接: {address_url}，错误: {exc}")
                time.sleep(5)
                return self.download_paper(address_url, title_info, file_name, headers, retry - 1)
            print(f"下载失败 (已达最大重试次数): {title_info}，链接: {address_url}，错误: {exc}")
            return False
        except (IOError, OSError) as exc:
            print(f"保存文件失败: {title_info}，错误: {exc}")
            return False

    def process_page(
        self,
        page_num,
        key,
        file_name,
        max_papers,
        headers,
    ):
        if self.stop_download:
            return
        print(f"\n--- 正在处理第 {page_num} 页 ---")
        encoded_key = urllib.parse.quote_plus(key)
        url = (
            "https://www.mdpi.com/search?sort=pubdate&page_no="
            f"{page_num}&page_count=10&year_from=1996&year_to=2025&q={encoded_key}&view=default"
        )
        address, title = self.get_search_results(url, headers)
        if not address or not title:
            print(f"第 {page_num} 页没有找到任何论文或已无更多结果。")
            if page_num == 1:
                self.stop_download = True
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = []
            for address_info, title_info in zip(address, title):
                with self.count_lock:
                    if self.downloaded_count >= max_papers:
                        self.stop_download = True
                        break
                address_url = urllib.parse.urljoin("https://www.mdpi.com", address_info)
                parsed_url = urllib.parse.urlparse(address_url)
                normalized_path = parsed_url.path.rstrip("/")
                if not normalized_path.endswith("/pdf"):
                    normalized_path = f"{normalized_path}/pdf"
                address_url = urllib.parse.urlunparse(parsed_url._replace(path=normalized_path))
                future = executor.submit(self.download_paper, address_url, title_info, file_name, headers)
                futures.append(future)
            for future in concurrent.futures.as_completed(futures):
                future.result()
                if self.stop_download:
                    executor.shutdown(wait=False, cancel_futures=True)
                    break

    def run(
        self,
        key,
        max_papers,
        output_dir=None,
        progress_callback=None,
        max_pages=None,
    ):
        if output_dir is None:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            output_dir = os.path.join(base_dir, "data", "crawled_papers")
        os.makedirs(output_dir, exist_ok=True)
        self.downloaded_count = 0
        self.access_denied_count = 0
        self.stop_download = False
        self.max_papers = max_papers
        self.progress_callback = progress_callback
        normalized_key = self._normalize_keyword(key)
        page_num = 1
        print(f"开始使用 MDPI Spider 抓取: key={key}, max={max_papers}, dir={output_dir}")
        while not self.stop_download:
            if max_pages is not None and page_num > max_pages:
                self.stop_download = True
                break
            headers = self._build_headers(randomize_user_agent=True)
            self.process_page(page_num, normalized_key, output_dir, max_papers, headers)
            with self.count_lock:
                if self.downloaded_count >= max_papers:
                    self.stop_download = True
            page_num += 1
            time.sleep(random.uniform(1, 3))
        if self.downloaded_count <= 0 and self.access_denied_count > 0:
            raise MdpiAccessDeniedError("MDPI 403 Access Denied，当前出口IP受限，请启用代理池后重试")
        print(f"\n下载任务已完成。共成功下载 {self.downloaded_count} 篇论文。")
        return self.downloaded_count


class LegacyMdpiSpider:
    def __init__(self):
        self.USER_AGENTS = [
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
            'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:89.0) Gecko/20100101 Firefox/89.0',
            'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/14.1.2 Safari/605.1.15'
        ]
        self.MDPIC_COOKIES = {}
        self.stop_download = False

    def stop(self):
        print("Stopping Legacy MDPI Spider...")
        self.stop_download = True

    def get_max_page(self, key):
        chrome_options = Options()
        chrome_options.add_argument('--headless')
        chrome_options.add_argument('--disable-gpu')
        driver = None
        try:
            driver = webdriver.Chrome(options=chrome_options)
            search_url = f'https://www.mdpi.com/search?sort=pubdate&page_no=1&page_count=10&year_from=1996&year_to=2025&q={key}&view=default'
            driver.get(search_url)

            wait = WebDriverWait(driver, 20)
            text_element = wait.until(
                EC.presence_of_element_located(
                    (By.XPATH, '//div[@class="content__container content__container--overflow-initial"]/h1')
                )
            )

            text = text_element.text
            start_idx = text.find('(') + 1
            end_idx = text.find(')')
            if start_idx == 0 or end_idx == -1:
                raise ValueError(f"无法提取论文总数，页面文本：{text}")

            total_papers = int(text[start_idx:end_idx].replace(',', ''))
            max_page = (total_papers + 9) // 10
            print(f"关键词[{key}]：共{total_papers}篇论文，最大页码：{max_page}")
            return max_page, None
        except Exception as e:
            error_msg = f"获取最大页码失败（关键词：{key}）：{str(e)}"
            print(error_msg)
            return None, error_msg
        finally:
            if driver:
                driver.quit()

    def get_search_results(self, url, headers):
        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = requests.get(url, headers=headers, timeout=15)

                if response.status_code == 403:
                    print(f"[WARN] 403 Forbidden detected. Retrying in {5 * (attempt + 1)} seconds...")
                    time.sleep(5 * (attempt + 1))
                    headers['User-Agent'] = random.choice(self.USER_AGENTS)
                    continue

                response.raise_for_status()
                tree = etree.HTML(response.text)
                addresses = tree.xpath('//div[@class="label right label__btn"]/a/@href')
                titles = tree.xpath('//a[@class="title-link"]/text()')
                addresses = [addr.strip() for addr in addresses if addr.strip()]
                titles = [title.strip() for title in titles if title.strip()]
                print(f"成功获取页面 {url} 的 {len(addresses)} 篇论文信息")
                return addresses, titles, None
            except requests.RequestException as e:
                 print(f"[WARN] Request error: {e}. Retrying...")
                 time.sleep(3)
            except Exception as e:
                error_msg = f"获取搜索结果失败（URL：{url}）：{str(e)}"
                print(error_msg)
                return None, None, error_msg

        return None, None, "Max retries reached"

    def download_paper(self, address_url, title_info, page_num, paper_num, save_dir, headers, cookies, retry=3, progress_callback=None, total_expected=None):
        valid_title = re.sub(r'[\\/*?:"<>|]', '', title_info)

        dir_len = len(os.path.abspath(save_dir))
        max_filename_len = 240 - dir_len
        if max_filename_len < 10:
            max_filename_len = 50

        if len(valid_title) > max_filename_len:
            valid_title = valid_title[:max_filename_len]

        save_path = os.path.join(save_dir, f"{valid_title}.pdf")

        if os.path.exists(save_path):
            if os.path.getsize(save_path) > 1024:
                print(f"跳过已存在文件：第{page_num}页第{paper_num}篇《{valid_title}》")
                if progress_callback:
                    progress_callback(1, total_expected, valid_title)
                return True, None
            else:
                try:
                    os.remove(save_path)
                except:
                    pass

        for retry_cnt in range(retry, 0, -1):
            try:
                response = requests.get(
                    address_url,
                    cookies=cookies,
                    headers=headers,
                    stream=True,
                    timeout=30
                )
                response.raise_for_status()

                write_ok = _write_bytes_with_retry(save_path, response.content, min_size=1024, attempts=3)
                if not write_ok:
                    raise RuntimeError("文件写入失败或文件过小")

                if os.path.exists(save_path):
                    if os.path.getsize(save_path) < 1024:
                        print(f"[WARN] Downloaded file too small: {valid_title}.pdf")
                        os.remove(save_path)
                        continue

                success_msg = f"下载成功：第{page_num}页第{paper_num}篇《{valid_title}》"
                print(success_msg)
                if progress_callback:
                    progress_callback(1, total_expected, valid_title)
                return True, success_msg
            except Exception as e:
                error_msg = f"下载失败（重试{retry_cnt - 1}次）：第{page_num}页第{paper_num}篇《{valid_title}》，错误：{str(e)}"
                print(error_msg)
                if retry_cnt > 1:
                    time.sleep(5)

        final_error = f"下载失败（已达最大重试次数）：第{page_num}页第{paper_num}篇《{valid_title}》"
        print(final_error)
        return False, final_error

    def process_single_page(self, page_num, key, save_dir, user_agents, cookies, max_retries=3, progress_callback=None, total_expected=None):
        if self.stop_download:
            return False, "Stopped by user"

        page_url = f'https://www.mdpi.com/search?sort=pubdate&page_no={page_num}&page_count=10&year_from=1996&year_to=2025&q={key}&view=default'
        retry_cnt = 0

        while retry_cnt < max_retries:
            if self.stop_download:
                return False, "Stopped by user"

            try:
                headers = {
                    'User-Agent': random.choice(user_agents),
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
                    'Accept-Language': 'en-US,en;q=0.5',
                    'Referer': 'https://www.mdpi.com/'
                }

                addresses, titles, err = self.get_search_results(page_url, headers)
                if self.stop_download:
                    return False, "Stopped by user"

                if err or not addresses or not titles:
                    raise ValueError(f"获取页面信息失败：{err}")

                download_results = []
                with ThreadPoolExecutor(max_workers=1) as executor:
                    futures = []
                    for idx, (addr, title) in enumerate(zip(addresses, titles), 1):
                        if self.stop_download:
                            break

                        full_addr = f'https://www.mdpi.com{addr}'
                        futures.append(
                            executor.submit(
                                self.download_paper,
                                full_addr, title, page_num, idx, save_dir,
                                headers, cookies, 3, progress_callback, total_expected
                            )
                        )

                    for future in futures:
                        if self.stop_download:
                             executor.shutdown(wait=False, cancel_futures=True)
                             return False, "Stopped by user"

                        success, msg = future.result()
                        download_results.append({'success': success, 'msg': msg})

                if self.stop_download:
                    return False, "Stopped by user"

                success_count = sum(1 for res in download_results if res['success'])
                total_count = len(download_results)
                if success_count == total_count:
                    page_msg = f"第{page_num}页处理完成：{success_count}/{total_count}篇论文下载成功"
                    print(page_msg)
                    return True, page_msg
                else:
                    page_msg = f"第{page_num}页部分失败：{success_count}/{total_count}篇论文下载成功，准备重试"
                    print(page_msg)
                    retry_cnt += 1
                    time.sleep(10)

            except Exception as e:
                retry_cnt += 1
                error_msg = f"第{page_num}页处理异常（重试{retry_cnt}/{max_retries}）：{str(e)}"
                print(error_msg)
                time.sleep(10)

        final_error = f"第{page_num}页处理失败：已达{max_retries}次重试上限"
        print(final_error)
        return False, final_error

    def run(self, key, output_dir, max_workers=1, max_page_retries=3, progress_callback=None):
        result = {
            'status': 'processing',
            'message': '',
            'max_page': 0,
            'success_pages': 0,
            'total_pages': 0,
            'page_details': []
        }

        converted_key = re.sub(r'\s+OR\s+', '+OR+', key)
        converted_key = re.sub(r'\s+AND\s+', '+AND+', converted_key)

        print(f"LegacyMdpiSpider: Skipping max page check for {key}, defaulting to 50 pages.")
        max_page = 50
        page_err = None

        if page_err:
            result['status'] = 'failed'
            result['message'] = page_err
            return result

        if max_page <= 0:
            result['status'] = 'no_data'
            result['message'] = '未找到相关论文'
            return result

        result['max_page'] = max_page
        result['total_pages'] = max_page
        total_expected = max_page * 10

        page_futures = []
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            for page_num in range(1, max_page + 1):
                if self.stop_download:
                    break

                page_futures.append(
                    executor.submit(
                        self.process_single_page,
                        page_num, converted_key, output_dir,
                        self.USER_AGENTS, self.MDPIC_COOKIES,
                        max_page_retries, progress_callback, total_expected
                    )
                )

        success_pages = 0
        page_results = []
        for future in page_futures:
            if self.stop_download:
                future.cancel()
                continue

            try:
                page_success, page_msg = future.result()
                page_results.append(page_msg)
                if page_success:
                    success_pages += 1
            except Exception:
                pass

        if self.stop_download:
            result['status'] = 'stopped'
            result['message'] = "任务已由用户停止"
            return result

        result['success_pages'] = success_pages
        result['status'] = 'success' if success_pages == max_page else 'partial_success'
        result['message'] = f"处理完成：{success_pages}/{max_page}页成功"
        result['page_details'] = page_results

        return result

def main():
    spider = MdpiSpider()
    key = input('请输入关键词：')
    try:
        max_papers = int(input('请输入要下载的论文数量：'))
        if max_papers < 1:
            print("数量必须大于0，将默认下载1篇。")
            max_papers = 1
    except ValueError:
        print("输入无效，将默认下载1篇。")
        max_papers = 1

    spider.run(key, max_papers)

if __name__ == "__main__":
    main()

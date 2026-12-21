import math
import random
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from multiprocessing.dummy import Pool
from typing import Any, Dict, List, Optional, Sequence

import requests


DEFAULT_HEADER_POOL = [
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    },
    {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    },
    {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    },
]
LIVE_PROXY_SOURCES = (
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/ShiftyTR/Proxy-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/roosterkid/openproxylist/main/HTTPS_RAW.txt",
    "https://raw.githubusercontent.com/clarketm/proxy-list/master/proxy-list-raw.txt",
)
_PROXY_PATTERN = re.compile(r"^\d+\.\d+\.\d+\.\d+:\d+$")
_PROXY_URL_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")


@dataclass
class SchedulerRuntimeConfig:
    request_headers: Dict[str, str] = field(default_factory=dict)
    ip_address: str = ""


@dataclass
class SchedulerPlanItem:
    engine_name: str
    score: float
    runtime: SchedulerRuntimeConfig


@dataclass
class _EngineStats:
    selected: int = 0
    success: int = 0
    failure: int = 0
    avg_latency: float = 1.2
    last_selected_ts: float = 0.0


@dataclass
class _IpStats:
    selected: int = 0
    forbidden: int = 0
    other_failures: int = 0
    last_forbidden_ts: float = 0.0
    last_selected_ts: float = 0.0


class CrawlScheduler:
    _state_lock = threading.Lock()
    _engine_stats: Dict[str, _EngineStats] = {}
    _ip_stats: Dict[str, _IpStats] = {}
    _ticket: int = 0

    def __init__(self, request_header_pool: Optional[Sequence[Dict[str, Any]]] = None, ip_pool: Optional[Sequence[str]] = None):
        pool = []
        for item in (request_header_pool or []):
            if isinstance(item, dict):
                normalized = {}
                for k, v in item.items():
                    key = str(k or "").strip()
                    value = str(v or "").strip()
                    if key and value:
                        normalized[key] = value
                if normalized:
                    pool.append(normalized)
        self.request_header_pool: List[Dict[str, str]] = pool or [dict(item) for item in DEFAULT_HEADER_POOL]
        self.ip_pool: List[str] = [str(item).strip() for item in (ip_pool or []) if str(item).strip()]

    @staticmethod
    def _engine_score(name: str, stats: _EngineStats, now_ts: float, total_selected: int) -> float:
        reliability = (stats.success + 1.0) / (stats.success + stats.failure + 2.0)
        speed = 1.0 / (1.0 + max(0.05, stats.avg_latency))
        freshness = min(1.0, max(0.0, (now_ts - stats.last_selected_ts) / 90.0))
        exploration = math.sqrt(math.log(total_selected + 2.0) / (stats.selected + 1.0))
        fail_penalty = (stats.failure + 1.0) / (stats.selected + 2.0)
        default_bias = 0.08 if name == "default" else 0.0
        return (1.25 * reliability) + (0.75 * speed) + (0.40 * freshness) + (0.65 * exploration) - (0.55 * fail_penalty) + default_bias

    @staticmethod
    def _merge_headers(base_headers: Dict[str, str], override_headers: Dict[str, str]) -> Dict[str, str]:
        merged = dict(base_headers or {})
        merged.update(override_headers or {})
        if "Accept" not in merged:
            merged["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        return merged

    def _next_header(self, engine_name: str, keyword: str) -> Dict[str, str]:
        with self._state_lock:
            CrawlScheduler._ticket += 1
            idx_seed = CrawlScheduler._ticket
        keyword_hash = abs(hash((engine_name, keyword, idx_seed)))
        selected = self.request_header_pool[keyword_hash % len(self.request_header_pool)]
        return self._merge_headers(DEFAULT_HEADER_POOL[0], selected)

    def _next_ip(self, engine_name: str) -> str:
        if not self.ip_pool:
            return ""
        now_ts = time.time()
        with self._state_lock:
            best_ip = ""
            best_score = float("-inf")
            for ip in self.ip_pool:
                ip_stats = CrawlScheduler._ip_stats.setdefault(ip, _IpStats())
                freshness = min(1.0, max(0.0, (now_ts - ip_stats.last_selected_ts) / 45.0))
                forbidden_penalty = ip_stats.forbidden / (ip_stats.selected + 1.0)
                failure_penalty = ip_stats.other_failures / (ip_stats.selected + 1.0)
                cooldown_penalty = 0.9 if 0 < (now_ts - ip_stats.last_forbidden_ts) < 120 else 0.0
                jitter = random.uniform(0.0, 0.08)
                score = (0.65 * freshness) - (0.95 * forbidden_penalty) - (0.45 * failure_penalty) - cooldown_penalty + jitter
                if score > best_score:
                    best_score = score
                    best_ip = ip
            if best_ip:
                selected_stats = CrawlScheduler._ip_stats.setdefault(best_ip, _IpStats())
                selected_stats.selected += 1
                selected_stats.last_selected_ts = now_ts
            return best_ip

    def next_runtime_for_engine(self, engine_name: str, keyword: str) -> SchedulerRuntimeConfig:
        return SchedulerRuntimeConfig(
            request_headers=self._next_header(engine_name, keyword),
            ip_address=self._next_ip(engine_name),
        )

    def plan_engines(self, engine_names: Sequence[str], keyword: str) -> List[SchedulerPlanItem]:
        dedup = []
        for item in engine_names:
            name = str(item or "").strip()
            if name and name not in dedup:
                dedup.append(name)
        if not dedup:
            return []
        now_ts = time.time()
        with self._state_lock:
            total_selected = sum(st.selected for st in CrawlScheduler._engine_stats.values())
            scored: List[tuple] = []
            for idx, name in enumerate(dedup):
                stats = CrawlScheduler._engine_stats.setdefault(name, _EngineStats())
                score = self._engine_score(name, stats, now_ts, total_selected)
                scored.append((name, score, idx))
            scored.sort(key=lambda row: (-row[1], row[2]))
            ordered_names: List[tuple] = []
            for name, score, _ in scored:
                stats = CrawlScheduler._engine_stats.setdefault(name, _EngineStats())
                stats.selected += 1
                stats.last_selected_ts = now_ts
                ordered_names.append((name, score))
        plan: List[SchedulerPlanItem] = []
        for name, score in ordered_names:
            plan.append(
                SchedulerPlanItem(
                    engine_name=name,
                    score=score,
                    runtime=self.next_runtime_for_engine(name, keyword),
                )
            )
        return plan

    def report_result(
        self,
        engine_name: str,
        success: bool,
        latency_seconds: float,
        status_code: Optional[int] = None,
        ip_address: str = "",
    ) -> None:
        latency = max(0.0, float(latency_seconds or 0.0))
        now_ts = time.time()
        with self._state_lock:
            stats = CrawlScheduler._engine_stats.setdefault(engine_name, _EngineStats())
            if success:
                stats.success += 1
            else:
                stats.failure += 1
            if stats.avg_latency <= 0:
                stats.avg_latency = max(0.1, latency)
            else:
                stats.avg_latency = (stats.avg_latency * 0.72) + (max(0.1, latency) * 0.28)
            if ip_address:
                ip_stats = CrawlScheduler._ip_stats.setdefault(ip_address, _IpStats())
                if status_code == 403:
                    ip_stats.forbidden += 1
                    ip_stats.last_forbidden_ts = now_ts
                elif not success:
                    ip_stats.other_failures += 1


def _normalize_header_pool(value: Any) -> List[Dict[str, str]]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _normalize_ip_pool(value: Any) -> List[str]:
    if isinstance(value, list):
        normalized = []
        for item in value:
            ip = _normalize_proxy_url(str(item).strip())
            if ip:
                normalized.append(ip)
        return normalized
    if isinstance(value, str):
        parts = value.replace("，", ",").replace("\n", ",").split(",")
        normalized = []
        for item in parts:
            ip = _normalize_proxy_url(item.strip())
            if ip:
                normalized.append(ip)
        return normalized
    return []


def _normalize_proxy_url(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if _PROXY_URL_PATTERN.match(text):
        return text
    if _PROXY_PATTERN.match(text):
        return f"http://{text}"
    return text


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _parse_bool_optional(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if not text:
        return None
    return text in {"1", "true", "yes", "on"}


def _safe_int(value: Any, default: int, min_value: int, max_value: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(min_value, min(max_value, parsed))


def _request_with_retries(url: str, timeout: float, retries: int, retry_interval: float):
    attempts = retries + 1
    for attempt in range(attempts):
        try:
            response = requests.get(url, timeout=timeout)
            if response.ok:
                return response
        except requests.RequestException:
            pass
        if attempt < attempts - 1:
            time.sleep(retry_interval)
    return None


def _fetch_source_proxies(source_url: str, timeout: float, retries: int, retry_interval: float):
    response = _request_with_retries(source_url, timeout, retries, retry_interval)
    if response is None:
        return set()
    proxies = set()
    for line in response.text.splitlines():
        proxy = line.strip()
        if _PROXY_PATTERN.match(proxy):
            proxies.add(proxy)
    return proxies


def _tcp_check(args):
    proxy, timeout = args
    host, port = str(proxy).split(":")
    port = int(port)
    started = time.time()
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return proxy, True, int((time.time() - started) * 1000)
    except (socket.timeout, socket.error, ValueError):
        return proxy, False, int((time.time() - started) * 1000)
    finally:
        sock.close()


def _http_check(args):
    proxy, test_url, timeout, retries, retry_interval = args
    started = time.time()
    proxy_url = _normalize_proxy_url(proxy)
    attempts = retries + 1
    for attempt in range(attempts):
        try:
            response = requests.get(
                test_url,
                proxies={"http": proxy_url, "https": proxy_url},
                timeout=timeout,
            )
            is_ok = 200 <= response.status_code < 500
            return proxy, is_ok, response.status_code, int((time.time() - started) * 1000)
        except requests.RequestException:
            if attempt < attempts - 1:
                time.sleep(retry_interval)
    return proxy, False, None, int((time.time() - started) * 1000)


def _pool_map(pool_size: int, func, args):
    pool = Pool(max(1, int(pool_size or 1)))
    try:
        return pool.map(func, args)
    finally:
        pool.close()
        pool.join()


def get_live_proxies(
    limit: int = 30,
    sample_size: int = 500,
    verify_limit: int = 120,
    fetch_timeout: float = 20,
    fetch_retries: int = 2,
    tcp_timeout: float = 1.8,
    http_timeout: float = 5,
    verify_retries: int = 1,
    retry_interval: float = 0.3,
    test_url: str = "http://example.com",
    tcp_workers: int = 120,
    http_workers: int = 40,
    sources: Optional[Sequence[str]] = None,
) -> List[str]:
    source_list = list(sources or LIVE_PROXY_SOURCES)
    source_proxies = set()
    for source_url in source_list:
        source_proxies.update(_fetch_source_proxies(source_url, fetch_timeout, fetch_retries, retry_interval))
    if not source_proxies:
        return []
    candidates = list(source_proxies)
    random.shuffle(candidates)
    candidates = candidates[: max(1, int(sample_size))]
    tcp_results = _pool_map(
        tcp_workers,
        _tcp_check,
        [(proxy, tcp_timeout) for proxy in candidates],
    )
    tcp_alive = [(proxy, latency_ms) for proxy, is_alive, latency_ms in tcp_results if is_alive]
    if not tcp_alive:
        return []
    verify_targets = [proxy for proxy, _ in sorted(tcp_alive, key=lambda item: item[1])[: max(1, int(verify_limit))]]
    http_results = _pool_map(
        http_workers,
        _http_check,
        [(proxy, test_url, http_timeout, verify_retries, retry_interval) for proxy in verify_targets],
    )
    verified: List[Dict[str, Any]] = []
    for proxy, is_alive, status_code, latency_ms in http_results:
        if is_alive:
            verified.append({"proxy": proxy, "status_code": status_code, "latency_ms": latency_ms})
    verified.sort(key=lambda item: item["latency_ms"])
    selected = verified[: max(1, int(limit))]
    return [_normalize_proxy_url(item["proxy"]) for item in selected if _normalize_proxy_url(item["proxy"])]


def build_scheduler_from_request(req_data: Dict[str, Any]) -> CrawlScheduler:
    raw_scheduler = req_data.get("scheduler")
    scheduler_payload = raw_scheduler if isinstance(raw_scheduler, dict) else {}
    raw_extractor = req_data.get("extractor_profile")
    extractor_payload = raw_extractor if isinstance(raw_extractor, dict) else {}
    extractor_crawl_options = extractor_payload.get("crawl_options") if isinstance(extractor_payload.get("crawl_options"), dict) else {}
    scheduler_crawl_options = scheduler_payload.get("crawl_options") if isinstance(scheduler_payload.get("crawl_options"), dict) else {}
    header_pool = _normalize_header_pool(req_data.get("request_headers"))
    if not header_pool:
        header_pool = _normalize_header_pool(scheduler_payload.get("request_headers"))
    if not header_pool:
        header_pool = _normalize_header_pool(extractor_payload.get("request_headers"))
    if not header_pool:
        header_pool = _normalize_header_pool(extractor_crawl_options.get("request_headers"))
    ip_pool = _normalize_ip_pool(req_data.get("ip_addresses"))
    if not ip_pool:
        ip_pool = _normalize_ip_pool(req_data.get("ip_pool"))
    if not ip_pool:
        ip_pool = _normalize_ip_pool(scheduler_payload.get("ip_addresses"))
    if not ip_pool:
        ip_pool = _normalize_ip_pool(scheduler_payload.get("ip_pool"))
    if not ip_pool:
        ip_pool = _normalize_ip_pool(extractor_payload.get("ip_addresses"))
    if not ip_pool:
        ip_pool = _normalize_ip_pool(extractor_payload.get("ip_pool"))
    if not ip_pool:
        ip_pool = _normalize_ip_pool(extractor_crawl_options.get("ip_addresses"))
    if not ip_pool:
        ip_pool = _normalize_ip_pool(extractor_crawl_options.get("ip_pool"))
    use_proxy_pool = None
    proxy_flag_candidates = [
        req_data.get("use_proxy_pool"),
        req_data.get("enable_proxy_pool"),
        req_data.get("use_proxy_ip_pool"),
        req_data.get("enable_proxy_ip_pool"),
        extractor_payload.get("use_proxy_pool"),
        extractor_payload.get("enable_proxy_pool"),
        extractor_crawl_options.get("use_proxy_pool"),
        extractor_crawl_options.get("enable_proxy_pool"),
        extractor_crawl_options.get("use_proxy_ip_pool"),
        extractor_crawl_options.get("enable_proxy_ip_pool"),
        scheduler_payload.get("use_proxy_pool"),
        scheduler_payload.get("enable_proxy_pool"),
        scheduler_payload.get("use_proxy_ip_pool"),
        scheduler_payload.get("enable_proxy_ip_pool"),
        scheduler_crawl_options.get("use_proxy_pool"),
        scheduler_crawl_options.get("enable_proxy_pool"),
        scheduler_crawl_options.get("use_proxy_ip_pool"),
        scheduler_crawl_options.get("enable_proxy_ip_pool"),
    ]
    for flag_value in proxy_flag_candidates:
        parsed_flag = _parse_bool_optional(flag_value)
        if parsed_flag is not None:
            use_proxy_pool = parsed_flag
            break
    use_proxy_pool = bool(use_proxy_pool)
    if not use_proxy_pool:
        ip_pool = []
    if use_proxy_pool and not ip_pool:
        proxy_settings = {}
        if isinstance(req_data.get("proxy_pool_settings"), dict):
            proxy_settings.update(req_data.get("proxy_pool_settings"))
        if isinstance(req_data.get("live_proxy_settings"), dict):
            proxy_settings.update(req_data.get("live_proxy_settings"))
        if isinstance(extractor_payload.get("proxy_pool_settings"), dict):
            proxy_settings.update(extractor_payload.get("proxy_pool_settings"))
        if isinstance(extractor_payload.get("live_proxy_settings"), dict):
            proxy_settings.update(extractor_payload.get("live_proxy_settings"))
        if isinstance(extractor_crawl_options.get("proxy_pool_settings"), dict):
            proxy_settings.update(extractor_crawl_options.get("proxy_pool_settings"))
        if isinstance(extractor_crawl_options.get("live_proxy_settings"), dict):
            proxy_settings.update(extractor_crawl_options.get("live_proxy_settings"))
        if isinstance(scheduler_payload.get("proxy_pool_settings"), dict):
            proxy_settings.update(scheduler_payload.get("proxy_pool_settings"))
        if isinstance(scheduler_payload.get("live_proxy_settings"), dict):
            proxy_settings.update(scheduler_payload.get("live_proxy_settings"))
        if isinstance(scheduler_crawl_options.get("proxy_pool_settings"), dict):
            proxy_settings.update(scheduler_crawl_options.get("proxy_pool_settings"))
        if isinstance(scheduler_crawl_options.get("live_proxy_settings"), dict):
            proxy_settings.update(scheduler_crawl_options.get("live_proxy_settings"))
        proxy_limit = _safe_int(proxy_settings.get("limit", 30), default=30, min_value=1, max_value=200)
        sample_size = _safe_int(proxy_settings.get("sample_size", 500), default=500, min_value=50, max_value=3000)
        verify_limit = _safe_int(proxy_settings.get("verify_limit", 120), default=120, min_value=10, max_value=800)
        tcp_workers = _safe_int(proxy_settings.get("tcp_workers", 120), default=120, min_value=10, max_value=300)
        http_workers = _safe_int(proxy_settings.get("http_workers", 40), default=40, min_value=5, max_value=120)
        fetch_timeout = float(proxy_settings.get("fetch_timeout", 20) or 20)
        fetch_retries = _safe_int(proxy_settings.get("fetch_retries", 2), default=2, min_value=0, max_value=6)
        tcp_timeout = float(proxy_settings.get("tcp_timeout", 1.8) or 1.8)
        http_timeout = float(proxy_settings.get("http_timeout", 5) or 5)
        verify_retries = _safe_int(proxy_settings.get("verify_retries", 1), default=1, min_value=0, max_value=5)
        retry_interval = float(proxy_settings.get("retry_interval", 0.3) or 0.3)
        test_url = str(proxy_settings.get("test_url", "http://example.com") or "http://example.com").strip()
        ip_pool = get_live_proxies(
            limit=proxy_limit,
            sample_size=sample_size,
            verify_limit=verify_limit,
            fetch_timeout=max(1.0, fetch_timeout),
            fetch_retries=fetch_retries,
            tcp_timeout=max(0.5, tcp_timeout),
            http_timeout=max(1.0, http_timeout),
            verify_retries=verify_retries,
            retry_interval=max(0.1, retry_interval),
            test_url=test_url or "http://example.com",
            tcp_workers=tcp_workers,
            http_workers=http_workers,
        )
    return CrawlScheduler(request_header_pool=header_pool, ip_pool=ip_pool)


def resolve_output_dir_from_request(req_data: Dict[str, Any], fallback: str = "") -> str:
    scheduler_payload = req_data.get("scheduler") if isinstance(req_data.get("scheduler"), dict) else {}
    extractor_payload = req_data.get("extractor_profile") if isinstance(req_data.get("extractor_profile"), dict) else {}
    extractor_crawl_options = extractor_payload.get("crawl_options") if isinstance(extractor_payload.get("crawl_options"), dict) else {}
    scheduler_crawl_options = scheduler_payload.get("crawl_options") if isinstance(scheduler_payload.get("crawl_options"), dict) else {}
    candidates = [
        req_data.get("output_dir"),
        req_data.get("download_output_dir"),
        req_data.get("storage_dir"),
        scheduler_payload.get("output_dir"),
        scheduler_payload.get("download_output_dir"),
        scheduler_payload.get("storage_dir"),
        scheduler_crawl_options.get("output_dir"),
        scheduler_crawl_options.get("download_output_dir"),
        scheduler_crawl_options.get("storage_dir"),
        extractor_payload.get("output_dir"),
        extractor_payload.get("download_output_dir"),
        extractor_payload.get("storage_dir"),
        extractor_crawl_options.get("output_dir"),
        extractor_crawl_options.get("download_output_dir"),
        extractor_crawl_options.get("storage_dir"),
    ]
    for value in candidates:
        text = str(value or "").strip()
        if text:
            return text
    return str(fallback or "").strip()

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from crawler_module.spiders.mdpi_spider import MdpiAccessDeniedError, LegacyMdpiSpider, MdpiSpider
from crawler_module.spiders.dysarthria_miner_spider import DysarthriaMinerSpider
from crawler_module.spiders.europe_pmc_spider import EuropePmcSpider
from crawler_module.spiders.nature_spider import NatureSpider
from crawler_module.spiders.rsc_spider import RscSpider


ProgressCallback = Callable[[int, int, str], None]


def _build_rsc_search_keyword(keyword: str) -> str:
    text = str(keyword or "").strip()
    if not text:
        return ""
    text = re.sub(r"[，,]+", " OR ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


@dataclass
class CrawlEngineContext:
    max_workers: int = 3
    max_page_retries: int = 3
    max_papers: int = 100
    enable_realtime_crawler: bool = False
    request_headers: Optional[Dict[str, str]] = None
    ip_address: str = ""


class BaseCrawlEngine:
    engine_name = "base"

    def __init__(self):
        self._runner = None

    def stop(self):
        runner = self._runner
        if not runner:
            return
        if hasattr(runner, "stop"):
            runner.stop()
            return
        if hasattr(runner, "stop_download"):
            runner.stop_download = True

    def run(self, keyword: str, output_dir: str, ctx: CrawlEngineContext, progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        raise NotImplementedError()

    def _apply_runtime_config(self, ctx: CrawlEngineContext):
        runner = self._runner
        if not runner:
            return
        headers = dict(ctx.request_headers or {})
        ip_address = str(ctx.ip_address or "").strip()
        if hasattr(runner, "set_runtime_config"):
            runner.set_runtime_config(request_headers=headers, ip_address=ip_address)
            return
        if headers and hasattr(runner, "runtime_headers"):
            runner.runtime_headers = headers
        if ip_address and hasattr(runner, "runtime_proxy"):
            runner.runtime_proxy = ip_address


class LegacyMdpiEngine(BaseCrawlEngine):
    engine_name = "legacy"

    def run(self, keyword: str, output_dir: str, ctx: CrawlEngineContext, progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        self._runner = LegacyMdpiSpider()
        result = self._runner.run(
            keyword,
            output_dir,
            ctx.max_workers,
            ctx.max_page_retries,
            progress_callback=progress_callback,
        )
        status = result.get("status", "unknown") if isinstance(result, dict) else "unknown"
        return {"keyword": keyword, "status": status, "details": result, "engine": self.engine_name}


class DysarthriaEngine(BaseCrawlEngine):
    engine_name = "engine2"

    def run(self, keyword: str, output_dir: str, ctx: CrawlEngineContext, progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        self._runner = DysarthriaMinerSpider(enable_ieee_search=ctx.enable_realtime_crawler)
        self._apply_runtime_config(ctx)
        count = self._runner.run(keyword, ctx.max_papers, output_dir, progress_callback=progress_callback)
        return {"keyword": keyword, "status": "success", "count": count, "engine": self.engine_name}


class MdpiEngine(BaseCrawlEngine):
    engine_name = "engine1"

    def run(self, keyword: str, output_dir: str, ctx: CrawlEngineContext, progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        engine_workers = 1
        self._runner = MdpiSpider(max_workers=engine_workers)
        self._apply_runtime_config(ctx)
        try:
            count = self._runner.run(keyword, ctx.max_papers, output_dir, progress_callback=progress_callback)
            return {"keyword": keyword, "status": "success", "count": count, "engine": self.engine_name}
        except MdpiAccessDeniedError as mdpi_error:
            legacy_downloaded = 0

            def legacy_progress(current_count: int, total_count: int, title: str):
                nonlocal legacy_downloaded
                current_value = int(current_count or 0)
                if current_value <= 1:
                    legacy_downloaded += 1
                else:
                    legacy_downloaded = max(legacy_downloaded, current_value)
                if progress_callback:
                    progress_callback(current_count, total_count, title)

            self._runner = LegacyMdpiSpider()
            legacy_result = self._runner.run(
                keyword,
                output_dir,
                max(1, min(ctx.max_workers, engine_workers)),
                ctx.max_page_retries,
                progress_callback=legacy_progress,
            )
            legacy_status = (
                str(legacy_result.get("status", "unknown")).strip().lower()
                if isinstance(legacy_result, dict)
                else "unknown"
            )
            if legacy_downloaded > 0 or legacy_status in {"success", "partial_success"}:
                return {
                    "keyword": keyword,
                    "status": "success",
                    "count": legacy_downloaded,
                    "engine": self.engine_name,
                    "details": legacy_result,
                    "mode": "legacy_fallback",
                    "note": str(mdpi_error),
                }
            raise mdpi_error


class BulkPdfEngine(BaseCrawlEngine):
    engine_name = "engine3"

    def run(self, keyword: str, output_dir: str, ctx: CrawlEngineContext, progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        self._runner = EuropePmcSpider(timeout=20, max_workers=ctx.max_workers)
        self._apply_runtime_config(ctx)
        files = self._runner.run(
            keyword=keyword,
            out_dir=output_dir,
            max_results=ctx.max_papers,
            page_size=min(100, max(10, ctx.max_papers)),
            keep_temp=False,
            progress_callback=progress_callback,
        )
        return {
            "keyword": keyword,
            "status": "success",
            "count": len(files),
            "engine": self.engine_name,
            "files": files,
        }


class NaturePdfEngine(BaseCrawlEngine):
    engine_name = "engine4"

    def run(self, keyword: str, output_dir: str, ctx: CrawlEngineContext, progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        self._runner = NatureSpider()
        self._apply_runtime_config(ctx)
        files = self._runner.run(
            keyword=keyword,
            max_papers=ctx.max_papers,
            output_dir=output_dir,
            progress_callback=progress_callback,
        )
        return {
            "keyword": keyword,
            "status": "success",
            "count": len(files),
            "engine": self.engine_name,
            "files": files,
        }


class RscPdfEngine(BaseCrawlEngine):
    engine_name = "engine5"

    def run(self, keyword: str, output_dir: str, ctx: CrawlEngineContext, progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        search_keyword = _build_rsc_search_keyword(keyword)
        self._runner = RscSpider()
        self._apply_runtime_config(ctx)
        files = self._runner.run(
            keyword=search_keyword,
            max_papers=ctx.max_papers,
            output_dir=output_dir,
            progress_callback=progress_callback,
        )
        return {
            "keyword": keyword,
            "status": "success",
            "count": len(files),
            "engine": self.engine_name,
            "files": files,
        }


class CrawlEngineRegistry:
    def __init__(self):
        self._factories: Dict[str, Callable[[], BaseCrawlEngine]] = {}

    def register(self, name: str, factory: Callable[[], BaseCrawlEngine]):
        self._factories[name] = factory

    def create(self, name: str) -> BaseCrawlEngine:
        factory = self._factories.get(name) or self._factories.get("default")
        if not factory:
            raise ValueError("No crawl engine registered")
        return factory()

    def names(self):
        return list(self._factories.keys())


engine_registry = CrawlEngineRegistry()
engine_registry.register("default", MdpiEngine)
engine_registry.register("engine1", MdpiEngine)
engine_registry.register("engine2", DysarthriaEngine)
engine_registry.register("engine3", BulkPdfEngine)
engine_registry.register("engine4", NaturePdfEngine)
engine_registry.register("engine5", RscPdfEngine)
engine_registry.register("legacy", LegacyMdpiEngine)

import time
import threading
from typing import List, Dict, Any, Optional
from .task_queue import task_queue, TaskStatus, ProgressTracker
from .database import get_db_connection

class AsyncCrawlerService:
    def __init__(self):
        self._running_tasks = {}
        self._results = {}

    def crawl_papers_async(self, keywords: List[str], max_results: int = 50) -> str:
        task_id = task_queue.submit(
            'paper_crawl',
            self._crawl_worker,
            keywords,
            max_results
        )
        return task_id

    def _crawl_worker(self, keywords: List[str], max_results: int) -> Dict[str, Any]:
        task_id = None
        for tid, task in task_queue._tasks.items():
            if task.func == self._crawl_worker and task.status == TaskStatus.RUNNING:
                task_id = tid
                break

        tracker = ProgressTracker(task_id, total=len(keywords)) if task_id else None

        results = []
        total = len(keywords)

        for idx, keyword in enumerate(keywords):
            if tracker:
                tracker.set_progress(int((idx / total) * 100))

            try:
                papers = self._crawl_keyword(keyword, max_results // total)
                results.extend(papers)
            except Exception as e:
                print(f'Crawl error for keyword {keyword}: {e}')

        if tracker:
            tracker.set_progress(100)

        return {
            'total': len(results),
            'papers': results,
            'completed_at': time.time()
        }

    def _crawl_keyword(self, keyword: str, limit: int) -> List[Dict]:
        time.sleep(0.1)
        return []

    def get_crawl_status(self, task_id: str) -> Optional[Dict]:
        return task_queue.get_task_status(task_id)

    def cancel_crawl(self, task_id: str) -> bool:
        return task_queue.cancel_task(task_id)

crawler_service = AsyncCrawlerService()

def crawl_papers_task(keywords: List[str], max_results: int = 50) -> str:
    return crawler_service.crawl_papers_async(keywords, max_results)

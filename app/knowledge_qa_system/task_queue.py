import uuid
import time
import threading
import queue
from datetime import datetime
from enum import Enum
from dataclasses import dataclass, field
from typing import Callable, Any, Optional, List, Dict
from functools import wraps

class TaskStatus(Enum):
    PENDING = 'PENDING'
    RUNNING = 'RUNNING'
    COMPLETED = 'COMPLETED'
    FAILED = 'FAILED'
    CANCELLED = 'CANCELLED'

@dataclass
class Task:
    id: str
    name: str
    func: Callable
    args: tuple = field(default_factory=tuple)
    kwargs: dict = field(default_factory=dict)
    status: TaskStatus = TaskStatus.PENDING
    result: Any = None
    error: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    progress: int = 0
    metadata: dict = field(default_factory=dict)

class TaskQueue:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._tasks: Dict[str, Task] = {}
        self._task_queue = queue.Queue()
        self._workers: List[threading.Thread] = []
        self._max_workers = 3
        self._running = False
        self._initialized = True

    def start(self, max_workers: int = 3):
        if self._running:
            return

        self._max_workers = max_workers
        self._running = True

        for i in range(self._max_workers):
            worker = threading.Thread(target=self._worker, daemon=True, name=f'TaskWorker-{i}')
            worker.start()
            self._workers.append(worker)

    def stop(self):
        self._running = False
        for worker in self._workers:
            worker.join(timeout=1)
        self._workers.clear()

    def _worker(self):
        while self._running:
            try:
                task_id = self._task_queue.get(timeout=0.5)
                self._execute_task(task_id)
            except queue.Empty:
                continue
            except Exception as e:
                print(f'Worker error: {e}')

    def _execute_task(self, task_id: str):
        task = self._tasks.get(task_id)
        if not task:
            return

        task.status = TaskStatus.RUNNING
        task.started_at = datetime.utcnow().isoformat()

        try:
            if callable(task.func):
                result = task.func(*task.args, **task.kwargs)
                task.result = result
                task.status = TaskStatus.COMPLETED
            else:
                raise ValueError('Task function is not callable')
        except Exception as e:
            task.error = str(e)
            task.status = TaskStatus.FAILED
        finally:
            task.completed_at = datetime.utcnow().isoformat()

    def submit(self, name: str, func: Callable, *args, **kwargs) -> str:
        task_id = str(uuid.uuid4())[:8]

        task = Task(
            id=task_id,
            name=name,
            func=func,
            args=args,
            kwargs=kwargs
        )

        self._tasks[task_id] = task
        self._task_queue.put(task_id)

        return task_id

    def get_task(self, task_id: str) -> Optional[Task]:
        return self._tasks.get(task_id)

    def get_task_status(self, task_id: str) -> Optional[Dict]:
        task = self._tasks.get(task_id)
        if not task:
            return None

        return {
            'id': task.id,
            'name': task.name,
            'status': task.status.value,
            'progress': task.progress,
            'result': task.result,
            'error': task.error,
            'created_at': task.created_at,
            'started_at': task.started_at,
            'completed_at': task.completed_at,
            'metadata': task.metadata
        }

    def cancel_task(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        if not task:
            return False

        if task.status == TaskStatus.PENDING:
            task.status = TaskStatus.CANCELLED
            return True

        return False

    def list_tasks(self, status: Optional[TaskStatus] = None) -> List[Dict]:
        tasks = list(self._tasks.values())

        if status:
            tasks = [t for t in tasks if t.status == status]

        return [
            {
                'id': t.id,
                'name': t.name,
                'status': t.status.value,
                'progress': t.progress,
                'created_at': t.created_at
            }
            for t in tasks
        ]

    def update_progress(self, task_id: str, progress: int):
        task = self._tasks.get(task_id)
        if task:
            task.progress = min(100, max(0, progress))

    def set_metadata(self, task_id: str, key: str, value: Any):
        task = self._tasks.get(task_id)
        if task:
            task.metadata[key] = value

task_queue = TaskQueue()

def async_task(name: str = None):
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            task_name = name or func.__name__
            task_id = task_queue.submit(task_name, func, *args, **kwargs)
            return task_id
        return wrapper
    return decorator

class ProgressTracker:
    def __init__(self, task_id: str, total: int = 100):
        self.task_id = task_id
        self.total = total
        self.current = 0

    def update(self, count: int = 1):
        self.current += count
        progress = int((self.current / self.total) * 100) if self.total > 0 else 0
        task_queue.update_progress(self.task_id, progress)

    def set_progress(self, progress: int):
        task_queue.update_progress(self.task_id, progress)

    def increment(self, count: int = 1):
        self.update(count)

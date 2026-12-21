import os
import secrets
import logging
from dataclasses import dataclass, field
from dotenv import load_dotenv
from pathlib import Path

logger = logging.getLogger(__name__)

def _load_env():
    candidates = [
        Path.cwd() / '.env',
        Path(__file__).resolve().parent / '.env',
        Path(__file__).resolve().parents[1] / '.env',
    ]
    for p in candidates:
        try:
            if p.exists():
                load_dotenv(dotenv_path=str(p), override=False)
                return
        except Exception:
            pass
    load_dotenv()

_load_env()

UNSAFE_SECRET_KEYS = {
    'dev-secret-key',
    'development-key',
    'test-secret-key',
    'secret',
    'changeme',
    'password',
}


@dataclass
class CrawlTaskConfig:
    TASK_RETENTION_SECONDS: int = 1800
    MAX_FINISHED_TASKS_KEEP: int = 300
    TASK_LOG_TAIL_LIMIT: int = 60
    TASK_RESULT_TAIL_LIMIT: int = 120
    GROUP_RETENTION_SECONDS: int = 3600
    MAX_FINISHED_GROUPS_KEEP: int = 200
    MAX_AUTO_WORKERS: int = 16
    TASK_EXECUTOR_MAX_WORKERS: int = field(default_factory=lambda: max(2, min(8, int(os.cpu_count() or 2))))
    TASK_EXECUTOR_PENDING_LIMIT: int = field(init=False)
    TASK_RUNTIME_SAMPLE_LIMIT: int = 30
    DOWNLOAD_SCAN_INTERVAL_SECONDS: float = 1.0

    def __post_init__(self):
        object.__setattr__(self, 'TASK_EXECUTOR_PENDING_LIMIT', self.TASK_EXECUTOR_MAX_WORKERS * 8)


@dataclass
class CrawlerSpiderConfig:
    MIN_REQUEST_INTERVAL: float = 1.5
    MAX_REQUEST_INTERVAL: float = 3.5
    REQUEST_TIMEOUT: int = 30
    PDF_MIN_SIZE: int = 1024
    MAX_PAGE_RETRIES: int = 3
    DOWNLOAD_RETRY_ATTEMPTS: int = 3
    FILE_WRITE_RETRY_ATTEMPTS: int = 3


@dataclass
class DataCleaningConfig:
    ABSTRACT_MAX_PAGES: int = 5
    ABSTRACT_MAX_LENGTH: int = 2000
    ABSTRACT_SNIPPET_LENGTH: int = 1800
    REASON_MAX_LENGTH: int = 160
    DEFAULT_MODEL: str = "qwen-plus"
    CLEANING_RESULTS_LIMIT: int = 30
    TEMPERATURE: float = 0.1


@dataclass
class AppConfig:
    DEBUG: bool = False
    HOST: str = '0.0.0.0'
    PORT: int = 8000


class Config:
    _secret_key = os.getenv('SECRET_KEY', '')
    if not _secret_key or _secret_key in UNSAFE_SECRET_KEYS:
        if os.getenv('FLASK_ENV') == 'production':
            logger.warning('SECRET_KEY is using an unsafe default value in production! Please set a secure SECRET_KEY environment variable.')
        _secret_key = secrets.token_hex(32)
    SECRET_KEY = _secret_key

    JSON_AS_ASCII = False

    DB_HOST = os.getenv('DB_HOST', 'localhost')
    DB_PORT = int(os.getenv('DB_PORT', '3306'))
    DB_USER = os.getenv('DB_USER', 'root')
    DB_PASSWORD = os.getenv('DB_PASSWORD', '')
    DB_NAME = os.getenv('DB_NAME', '系统用户')

    DB_POOL_SIZE = int(os.getenv('DB_POOL_SIZE', '20'))
    DB_POOL_MIN_CACHED = int(os.getenv('DB_POOL_MIN_CACHED', '5'))
    DB_POOL_MAX_CACHED = int(os.getenv('DB_POOL_MAX_CACHED', '10'))

    PG_HOST = os.getenv('PG_HOST', 'localhost')
    PG_PORT = int(os.getenv('PG_PORT', '5432'))
    PG_USER = os.getenv('PG_USER', 'postgres')
    PG_PASSWORD = os.getenv('PG_PASSWORD', '')
    PG_DB = os.getenv('PG_DB', 'ragcrawler')
    PG_POOL_SIZE = int(os.getenv('PG_POOL_SIZE', '10'))

    REDIS_CACHE_TTL = int(os.getenv('REDIS_CACHE_TTL', '300'))

    CRAWL_TASK = CrawlTaskConfig()
    SPIDER = CrawlerSpiderConfig()
    DATA_CLEANING = DataCleaningConfig()
    APP = AppConfig()


def init_app(app):
    """应用初始化扩展点，可在此加载更多配置或扩展"""
    app.config.from_object(Config)


crawl_config = CrawlTaskConfig()
spider_config = CrawlerSpiderConfig()
data_cleaning_config = DataCleaningConfig()

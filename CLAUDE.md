# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install dependencies
pip install -r RAGCrawler/RAGCrawler/knowledge_qa_system/requirements.txt

# Run the Flask web app (serves on 0.0.0.0:8000)
cd RAGCrawler && python RAGCrawler/knowledge_qa_system/app.py

# Run all Python tests
cd RAGCrawler/RAGCrawler/knowledge_qa_system && pytest tests/ -v

# Run a single test file
cd RAGCrawler/RAGCrawler/knowledge_qa_system && pytest tests/test_database.py -v

# Run RAGAS evaluation on a dataset
cd RAGCrawler/RAGCrawler/knowledge_qa_system && python evaluate_ragas.py <dataset_id>
```

## Architecture

RAGCrawler is an academic paper RAG Q&A system with two main subpackages under `RAGCrawler/RAGCrawler/`:

**`knowledge_qa_system/`** — The Flask web application. Uses the app factory pattern: `create_app()` in `__init__.py` registers 11 Blueprints, sets up PostgreSQL tables, logging (RotatingFileHandler, 10MB × 10 files), gzip compression, Vite manifest-based asset loading (dev/prod), cache headers for static files, and error handlers (404, 413, 500). Entry point is `app.py` which calls `create_app()` and runs on port 8000.

### Blueprints (in `knowledge_qa_system/api/`)

| Blueprint | File | Purpose |
|-----------|------|---------|
| `main` | `index.py` | Landing / index page |
| `register` | `register.py` | User registration |
| `ac` | `account.py` | Login, logout, password reset |
| `gen` | `keyword_generation.py` | AI keyword generation for paper searches |
| `kman` | `keywords_manage.py` | Keyword CRUD management |
| `crawl` | `crawler_module/api.py` | Paper crawling API (from crawler_module) |
| `chat_bp` | `chat_routes.py` | RAG chat interface |
| `eval_bp` | `eval_routes.py` | Evaluation task management |
| `statistics_bp` | `statistics.py` | Usage statistics dashboard |
| `task_bp` | `task_api.py` | Crawl task status & control |
| `system` | `system.py` | System configuration & logs |

Routes use `response.py` for standardized JSON responses and `validators.py` for request validation.

**`minirag/`** — The RAG engine (forked from HKUDS/MiniRAG v0.0.2). Implements graph-enhanced retrieval: text is chunked (with academic-paper-aware splitting that handles math regions, references, and hyphenation), entities are extracted, and both vector similarity and knowledge-graph traversal inform retrieval. Supports multiple backends for each layer:
- **LLM**: OpenAI, Azure, Zhipu, Ollama, HuggingFace, Bedrock, SiliconCloud, etc.
- **Vector stores**: Chroma, Qdrant, Milvus, Weaviate, PGVector, NanoVectorDB
- **Graph stores**: Neo4j, NetworkX (in-memory), PostgreSQL/Apache AGE, Gremlin
- **KV stores**: JSON file, Redis, MongoDB, Oracle

### Data flow

1. **Crawl**: User provides a topic → LLM generates search keywords → spiders crawl MDPI/Nature/Europe PMC/RSC → PDFs saved to `data/crawled_papers/`
2. **Index**: PDFs → text extraction (PyMuPDF) → academic-paper-aware chunking → entity extraction → graph + vector storage
3. **Query**: User question → keyword extraction → vector search + graph traversal → context assembly → LLM generates answer with citations
4. **Evaluate**: Test question set → parallel RAG queries → RAGAS metrics (faithfulness, answer relevancy, context precision/recall, answer correctness)

MiniRAG supports three query modes: `naive` (vector-only), `light` (hybrid), `mini` (graph-enhanced, default).

## Configuration

- **`.env`**: Located at `RAGCrawler/RAGCrawler/.env`. Sets LLM provider (`RAG_CHAT_PROVIDER`, `RAG_EMBEDDING_PROVIDER`), model names, API keys, base URLs, and context window limits. Never commit this file.
- **`config.py`**: Python dataclasses for `CrawlTaskConfig`, `CrawlerSpiderConfig`, `DataCleaningConfig`, `AppConfig`. The `Config` class reads env vars for database connection pools (PostgreSQL primary, MySQL fallback), Redis cache TTL, and Flask secret key. Auto-loads `.env` from multiple candidate paths.
- **PostgreSQL** is the primary database (see `migrate_sqlite_to_pg.py` for migration from legacy SQLite, `migrate_to_sqlite.py` for reverse migration). Connection pooling via `pg_pool.py`.

## Key modules

| Module | Purpose |
|--------|---------|
| `cache.py` | `CacheBackend` abstract class with TTL-based caching, decorator support |
| `task_queue.py` | Async task queue for crawl/index jobs |
| `pagination.py` | Pagination helpers for list endpoints |
| `profile_query.py` | Performance profiling utilities for RAG queries |
| `custom_types.py` | Shared type definitions |
| `utils.py` | General utility functions (includes `local_rag_client.py` for provider resolution) |
| `async_crawler.py` | Async wrapper for crawl operations |

### Crawler module (`crawler_module/`)

Has its own service/scheduler/task-state layer:
- `api.py` — Flask Blueprint exposing crawl endpoints
- `service.py` — Crawl orchestration logic
- `scheduler.py` — Scheduled/recurring crawl jobs
- `engines.py` — Search engine adapters for paper discovery
- `task_state.py` — Task lifecycle state machine
- `spider_generator.py` — AI-powered spider code generation for new target sites
- `paper_spider_auto_generator.py` — Automatic paper spider generation workflow
- `spiders/` — Individual spiders per publisher (MDPI, Nature, Europe PMC, RSC)
- `spiders/generated/` — AI-generated spiders

### Evaluation (`evaluation/`)

Runs RAGAS metrics in a background thread with configurable parallelism (`EVAL_MAX_WORKERS`, default 3):
- `runner.py` — Orchestrator: manages eval task lifecycle, parallel RAG queries, report storage
- `metrics.py` — Ragas 0.4.x metric computation using llm_factory + OpenAI client
- `rag_hook.py` — RAG query wrapper for evaluation context
- Results saved as JSON reports to `data/evaluation_reports/`

### Frontend

- **Templates**: Jinja2 templates in `templates/` (~20 pages: chat, crawl, evaluation, settings, statistics, etc.)
- **JavaScript**: ES modules in `static/js/` organized as:
  - `pages/` — One module per page (chat.js, crawl.js, eval.js, settings.js, stats.js, etc.)
  - `services/` — Shared API service layer (knowledge_base_service.js)
  - `shared/` — Cross-cutting utilities (utils.js)
- **Production assets**: Vite-managed bundles in `static/dist/` with manifest.json for cache-busting

## Key patterns

- **App factory**: `create_app()` in `__init__.py` centralizes all registration (blueprints, login manager, logging, compression, error handlers, asset helpers).
- **Standardized responses**: All API routes return JSON via `response.py` conventions (`{"status": "success/error", "data": ..., "message": ...}`).
- **Request validation**: `validators.py` provides shared validation decorators/functions for request payloads.
- **Gzip compression**: Applied via `@app.after_request` for compressible MIME types (>1KB payloads).
- **Asset loading**: `asset()` context processor resolves paths to dev source or production minified versions via Vite manifest.
- **Caching**: `cache.py` provides a `CacheBackend` abstraction with decorator support for Redis/Memcached backends.
- **Tests** use pytest with fixtures in `tests/conftest.py` (temp_dir, sample_data, mock_db_path). Six test files cover cache, chat regression, database, pagination, and utils. No CI pipeline is configured.

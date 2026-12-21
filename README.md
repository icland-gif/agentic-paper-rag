# RAGCrawler — 学术论文 RAG 知识问答平台

> 自动爬取学术论文 PDF → 学术感知分块 + 知识图谱索引 → 引用式智能问答 → RAGAS 量化评估，全链路自建。

面向科研文献场景的一站式问答系统：从 MDPI、Nature、Europe PMC、RSC 等来源爬取论文，构建向量索引与知识图谱，提供带引用来源的多轮问答，并内置 RAGAS 评估闭环用于量化迭代。

## 功能特性

- **多源论文爬取**：内置 MDPI / Nature / Europe PMC / RSC / 言语障碍专题等爬虫引擎，支持多引擎并行、任务暂停/恢复/停止、SSE 实时进度
- **反爬对抗**：UA 轮换、随机请求间隔、退避重试、封锁页识别、PDF 魔数校验、requests → Selenium 三级降级
- **站点自动适配**：分析目标站搜索表单与分页结构，按模板生成新爬虫引擎并自动注册
- **知识库管理**：从已爬取目录导入或直接上传 PDF/DOC/DOCX/TXT，文档级启用/禁用，在线预览
- **图增强 RAG**：基于 MiniRAG 的向量检索 + 知识图谱两跳扩展，naive / light / mini 三种模式
- **混合检索**：BM25 + 稠密向量 + Chunk 关键词三路 Min-Max 归一化加权融合（0.7/0.3/0.15），可选 BGE-Reranker 精排
- **查询改写**：历史补全、查询分解、HyDE 三种策略自动路由
- **Agentic RAG 四阶段**：QueryRouter → ReAct Agent（LangGraph）→ 答案忠实性校验 → 多智能体协作（Supervisor + Methodologist/ExperimentAnalyst/Theorist + Critic）
- **流式问答**：SSE 逐 token 输出，多会话管理，引用溯源，回答重新生成、历史回滚
- **RAGAS 评估**：faithfulness、answer relevancy、context precision/recall、answer correctness 五指标量化评估
- **运维能力**：模型与供应商在线配置、日志查看、缓存指标、统计看板

## 系统架构

```mermaid
%%{init: {'theme':'base','themeVariables':{'background':'#ffffff','primaryColor':'#ffffff','primaryTextColor':'#1f2328','primaryBorderColor':'#57606a','lineColor':'#57606a','secondaryColor':'#f6f8fa','tertiaryColor':'#ffffff','clusterBkg':'#f6f8fa','clusterBorder':'#8c959f','edgeLabelBackground':'#ffffff','fontFamily':'-apple-system,BlinkMacSystemFont,Segoe UI,Helvetica,Arial,sans-serif','fontSize':'14px'}}}%%
flowchart TB
    subgraph UI["前端（Jinja2 + 原生 ES 模块）"]
        P["问答 / 爬取 / 知识库 / 评估 / 设置"]
    end

    subgraph API["Flask 接口层（11 个 Blueprint）"]
        R["页面路由 + JSON API + SSE"]
    end

    subgraph BIZ["业务层"]
        C["爬虫编排<br/>thread pools · 共享配额 · 任务状态机"]
        KB["知识库<br/>解析 → 分块 → 向量化 → 启停"]
        QA["问答链路<br/>意图路由 → 改写 → 检索 → 生成"]
    end

    subgraph ENGINE["引擎层"]
        MR["MiniRAG<br/>学术感知分块 · 图谱 · 混合检索 · Rerank"]
        LG["LangGraph<br/>ReAct Agent · 多智能体"]
    end

    subgraph STORE["存储层"]
        PG[("PostgreSQL<br/>会话 / 关键词 / 任务")]
        QD[("Qdrant<br/>向量库")]
        GX[("NetworkX<br/>知识图谱")]
        FS[("本地文件<br/>PDF / 索引 / 报告")]
    end

    UI --> API --> BIZ
    BIZ --> ENGINE --> STORE

    classDef node fill:#ffffff,stroke:#57606a,color:#1f2328,stroke-width:1px;
    class P,R,C,KB,QA,MR,LG,PG,QD,GX,FS node;
    style UI fill:#f6f8fa,stroke:#8c959f,stroke-width:1px
    style API fill:#f6f8fa,stroke:#8c959f,stroke-width:1px
    style BIZ fill:#f6f8fa,stroke:#8c959f,stroke-width:1px
    style ENGINE fill:#f6f8fa,stroke:#8c959f,stroke-width:1px
    style STORE fill:#f6f8fa,stroke:#8c959f,stroke-width:1px
```

### 问答链路一图流

```plaintext
用户在前端输入问题
      │
      ▼ chat_routes.py  chat_completion_stream_api
① 路由层：保存用户消息 → 开 SSE 流 → 调 chat_completion_local_stream
      │
      ▼ local_rag_client.py
② 会话解析：取问题/历史消息/绑定的知识库(dataset_ids)/top_n
      │
      ▼ _classify_chat_intent
③ 意图分类：RAG 信号词 vs 闲聊信号词打分（闲聊旁路检索）
      │
      ▼ _classify_rag_mode → QueryRouter（Phase 1）
④ 查询路由：决定检索模式 naive / light / mini
      │
      ▼
⑤ Phase 4 多智能体：Supervisor 拆题 → 三专家并行调研 → Critic 交叉验证 → 综合输出
      │（失败则下坠）
      ▼
⑥ Phase 2 ReAct Agent：LangGraph ReAct 循环，工具 search / read_document
      │（失败则下坠）
      ▼
⑦ 查询改写：历史补全 / HyDE / 查询分解
      │
      ▼
⑧ 检索：向量召回 → 三路 Min-Max 融合 → 阈值过滤 → BGE-Reranker 精排
      │
      ▼
⑨ 生成：token 预算 + 历史摘要压缩 → qwen-plus 流式生成
      │
      ▼
⑩ SSE 逐 token 下发 → 完成事件（answer + references）→ 写入聊天历史
```

## 技术栈

| 层次 | 技术 |
|------|------|
| Web 框架 | Flask 2.3+（主应用），FastAPI（MiniRAG 独立服务） |
| RAG 引擎 | MiniRAG（fork 自 HKUDS/MiniRAG v0.0.2，重写学术感知分块、Qdrant 后端、混合检索） |
| Agent 编排 | LangGraph + LangChain |
| 模型 | qwen-plus（生成）、BAAI/bge-m3（嵌入）、BAAI/bge-reranker-v2-m3（重排） |
| 存储 | PostgreSQL（主库）、Qdrant（向量）、NetworkX（图谱）、Redis（缓存，可选） |
| 评估 | RAGAS 0.2+ |
| 前端 | Jinja2 + 原生 ES 模块 + Vite |

## 快速开始

### 环境要求

- Python 3.10+
- PostgreSQL 12+（可选，未配置时降级为文件存储）
- 可访问的 LLM / Embedding 服务（DashScope、SiliconFlow 等 OpenAI 兼容端点）

### 安装

```bash
git clone https://github.com/icland-gif/RAGCrawler.git
cd RAGCrawler

python -m venv .venv
.venv\Scripts\activate        # Windows
source .venv/bin/activate     # Linux / macOS

pip install -r RAGCrawler/RAGCrawler/knowledge_qa_system/requirements.txt
```

### 配置

```bash
cd RAGCrawler/RAGCrawler
cp .env.example .env
# 编辑 .env，填入你的 API Key、数据库连接等
```

完整配置项说明见 [用户手册 · 第 6 章](RAGCrawler/docs/用户手册.md#6-配置参考)。

### 启动

```bash
# 在仓库的 RAGCrawler 目录下执行
python RAGCrawler/knowledge_qa_system/app.py
```

访问 <http://localhost:8000>。首次登录使用 `admin` 账号（密码见 `knowledge_qa_system/data/users.json`，部署后请立即修改）。

### 测试

```bash
cd RAGCrawler/RAGCrawler/knowledge_qa_system
pytest tests/ -v
```

## 使用流程

1. **生成关键词**：输入研究主题，LLM 生成多组检索关键词
2. **爬取论文**：选择引擎、领域、篇数与存储位置，启动爬取任务
3. **创建知识库**：导入已爬取目录或上传文件，等待索引完成
4. **智能问答**：新建会话并绑定知识库，提问并查看带引用的回答
5. **量化评估**：准备带 ground_truth 的测试题，运行 RAGAS 评估并查看报告

详细步骤与界面说明见 [用户手册](RAGCrawler/docs/用户手册.md)。

## 项目结构

```text
.
├── README.md
├── CLAUDE.md                       # 面向 AI 助手的项目说明
├── RAGCrawler/
│   ├── docs/
│   │   └── 用户手册.md
│   └── RAGCrawler/
│       ├── crawler_module/         # 爬虫模块（spiders / 编排 / 调度 / 引擎注册）
│       ├── knowledge_qa_system/    # Flask 主应用（api / utils / evaluation / templates / static / tests）
│       ├── minirag/                # RAG 引擎（分块 / 图谱 / 混合检索 / 存储后端）
│       └── .env.example            # 环境变量模板
```

## 界面预览

> 截图占位：建议将截图放入 `RAGCrawler/docs/screenshots/` 后替换下表路径

| 页面 | 说明 | 截图 |
|------|------|------|
| 智能问答 | 流式回答 + 引用来源 | `docs/screenshots/chat.png` |
| 论文爬取 | 多引擎并行 + 实时进度 | `docs/screenshots/crawl.png` |
| 知识库管理 | 文档启停与预览 | `docs/screenshots/kb.png` |
| RAGAS 评估 | 五指标报告 | `docs/screenshots/eval.png` |

## 评测指标

内置 RAGAS 评估，覆盖：

| 指标 | 说明 |
|------|------|
| faithfulness | 答案对检索上下文的忠实度 |
| answer_relevancy | 答案与问题的相关性 |
| context_precision | 检索上下文中相关内容的比例 |
| context_recall | 检索覆盖度（需 ground_truth） |
| answer_correctness | 答案正确性（需 ground_truth） |

评估报告保存在 `knowledge_qa_system/data/evaluation_reports/`。

## 文档

- [用户手册](RAGCrawler/docs/用户手册.md)：系统架构、功能详解、使用方法、配置参考、FAQ
- 接口与路由速查：用户手册第 8 章附录

## 致谢

- RAG 引擎基于 [HKUDS/MiniRAG](https://github.com/HKUDS/MiniRAG) v0.0.2 fork，重写了学术感知分块、Qdrant 后端、混合检索与重排
- 指标评估使用 [RAGAS](https://github.com/explodinggradients/ragas)

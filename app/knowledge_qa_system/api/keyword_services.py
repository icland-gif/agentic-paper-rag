import os
import json
import re
from datetime import datetime
from openai import OpenAI
from ..database import get_db_connection

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYWORDS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'keywords.txt')
HISTORY_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'extraction_history.jsonl')

def _resolve_api_key():
    return (os.getenv("SILICONFLOW_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or "").strip()

def _resolve_base_url():
    return os.getenv("SILICONFLOW_BASE_URL") or os.getenv("DASHSCOPE_BASE_URL") or "https://dashscope.aliyuncs.com/compatible-mode/v1"

def _ensure_history_file():
    os.makedirs(os.path.dirname(HISTORY_FILE_PATH), exist_ok=True)
    if not os.path.exists(HISTORY_FILE_PATH):
        with open(HISTORY_FILE_PATH, 'w', encoding='utf-8') as f:
            f.write('')


def _resolve_keyword_model():
    return (os.getenv("LOCAL_RAG_CHAT_MODEL") or os.getenv("KEYWORD_EXTRACT_MODEL") or os.getenv("DASHSCOPE_MODEL") or "qwen-plus").strip()


def _clean_keyword_piece(text: str) -> str:
    value = str(text or "").strip().lower()
    value = re.sub(r'^\d+[\.\)\-:\s]+', '', value)
    value = value.strip(' "\'“”‘’`[](){}<>')
    value = re.sub(r'\s+', ' ', value).strip()
    if not value:
        return ""
    if len(value) > 40:
        return ""
    if value in {"关键词", "keywords", "keyword"}:
        return ""
    return value


def _normalize_keyword_list(candidates: list, limit: int) -> list:
    seen = set()
    normalized = []
    for item in candidates or []:
        value = _clean_keyword_piece(item)
        if not value:
            continue
        if value in seen:
            continue
        seen.add(value)
        normalized.append(value)
        if len(normalized) >= max(1, int(limit or 1)):
            break
    return normalized


def _fallback_keywords(domain: str, count: int, context: str = "") -> list:
    seed_text = f"{domain or ''} {context or ''}".strip().lower()
    token_candidates = re.findall(r"[a-zA-Z][a-zA-Z0-9\-\+/]{1,28}|[\u4e00-\u9fff]{2,10}", seed_text)
    base_terms = [
        "review", "method", "model", "optimization", "analysis",
        "design", "experiment", "simulation", "performance", "application",
        "mechanism", "material", "algorithm", "evaluation", "dataset",
    ]
    mixed = [domain, context] + token_candidates + base_terms
    keywords = _normalize_keyword_list(mixed, count)
    if len(keywords) >= count:
        return keywords[:count]
    domain_norm = _clean_keyword_piece(domain) or "research"
    tail = [
        f"{domain_norm} method",
        f"{domain_norm} model",
        f"{domain_norm} analysis",
        f"{domain_norm} optimization",
        f"{domain_norm} application",
        "state of the art",
    ]
    keywords = _normalize_keyword_list(keywords + tail, count)
    return keywords[:count]


class KeywordGenerationService:
    @staticmethod
    def generate_keywords(domain: str, count: int = 15, context: str = '') -> tuple:
        if not domain or not domain.strip():
            raise ValueError('领域关键词不能为空')

        if count < 5:
            count = 5
        if count > 50:
            count = 50

        api_key = _resolve_api_key()
        if not api_key:
            fallback_parts = _fallback_keywords(domain, count, context)
            if not fallback_parts:
                raise RuntimeError('未配置关键词模型 API Key，且本地兜底生成失败')
            return ', '.join(fallback_parts), fallback_parts

        try:
            client = OpenAI(
                api_key=api_key,
                base_url=_resolve_base_url()
            )

            prompt = f"""
你是{domain}领域的专家。基于以下补充说明生成{count}个与{domain}紧密相关的关键词，主要英文，用于抓取该领域的学术论文：
补充说明：{context if context else '无'}
要求：
1. 每个关键词准确反映该领域的核心概念、技术或应用
2. 避免宽泛或不相关词汇，保持多样性
3. 仅输出用英文逗号分隔的关键词列表，不要任何解释或编号
4. 关键词长度建议3-15个字符
            """

            completion = client.chat.completions.create(
                model=_resolve_keyword_model(),
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1
            )

            answer = (completion.choices[0].message.content or "").strip()
            raw_parts = [p for p in re.split(r'[，,\n;；、|]+', answer) if str(p).strip()]
            parts = _normalize_keyword_list(raw_parts, count)
            if len(parts) < max(3, min(8, count // 2)):
                fallback_parts = _fallback_keywords(domain, count, context)
                parts = _normalize_keyword_list(parts + fallback_parts, count)
            if not parts:
                parts = _fallback_keywords(domain, count, context)
            normalized = ', '.join(parts[:count])

            return normalized, parts[:count]

        except Exception as e:
            fallback_parts = _fallback_keywords(domain, count, context)
            if fallback_parts:
                return ', '.join(fallback_parts), fallback_parts
            raise RuntimeError(f'API调用异常: {str(e)}')

    @staticmethod
    def save_generated_keywords(domain: str, keywords: list, raw_output: str):
        from .services import KeywordSessionService

        os.makedirs(os.path.dirname(KEYWORDS_FILE_PATH), exist_ok=True)
        with open(KEYWORDS_FILE_PATH, "a", encoding="utf-8") as f:
            f.write(raw_output + "\n")
            f.write(domain + "\n")

        ts = datetime.utcnow().isoformat(timespec='seconds') + 'Z'
        KeywordSessionService.create_session(domain, keywords, ts)

        ExtractionHistoryService.add_extraction_history(domain, keywords)

        return ts


class ExtractionHistoryService:
    @staticmethod
    def add_extraction_history(domain: str, keywords: list):
        _ensure_history_file()
        ts = datetime.utcnow().isoformat(timespec='seconds') + 'Z'
        record = {
            'domain': (domain or '').strip(),
            'time': ts,
            'keywords': [str(k).strip() for k in (keywords or []) if str(k).strip()]
        }

        with open(HISTORY_FILE_PATH, 'a', encoding='utf-8') as f:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')

        with get_db_connection() as conn:
            cursor = conn.cursor()
            for kw in record['keywords']:
                cursor.execute('''
                    INSERT INTO extraction_history (domain, keyword, ts)
                    VALUES (%s, %s, %s)
                ''', (record['domain'], kw, ts))

        return record

    @staticmethod
    def get_history(limit: int = 15):
        _ensure_history_file()

        if limit < 1:
            limit = 1
        if limit > 50:
            limit = 50

        records = []
        try:
            with open(HISTORY_FILE_PATH, 'r', encoding='utf-8') as f:
                for line in f:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        obj = json.loads(s)
                    except Exception:
                        continue
                    records.append({
                        'domain': obj.get('domain', ''),
                        'time': obj.get('time', ''),
                        'keywords': obj.get('keywords', []) if isinstance(obj.get('keywords', []), list) else []
                    })
        except Exception:
            pass

        records = sorted(records, key=lambda x: x.get('time', ''), reverse=True)
        return records[:limit]

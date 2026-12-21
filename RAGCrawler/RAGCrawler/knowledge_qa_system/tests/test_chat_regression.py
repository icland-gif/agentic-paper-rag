import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from knowledge_qa_system.utils import local_rag_client as lrc
from knowledge_qa_system.api import chat_routes as cr
from knowledge_qa_system.api import system as sys_api


class TestChatRoutingRegression:
    def test_smalltalk_should_bypass_rag(self, monkeypatch):
        monkeypatch.setattr(lrc, "_find_chat", lambda chat_id: {"id": chat_id, "prompt": {"top_n": 5}})
        monkeypatch.setattr(lrc, "_resolve_chat_dataset_ids", lambda chat: ["ds-1"])
        monkeypatch.setattr(lrc, "_collect_context", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("smalltalk should bypass rag")))
        monkeypatch.setattr(lrc, "_general_chat_answer", lambda q: "你好，我在。")

        resp = lrc.chat_completion_local(
            "chat-1",
            [{"role": "user", "content": "你好"}],
            request_id="req-smalltalk-1",
        )
        payload = resp.json()

        assert resp.status_code == 200
        assert payload["data"]["answer"] == "你好，我在。"
        assert payload["data"]["reference"] == []
        assert payload["data"]["request_id"] == "req-smalltalk-1"

    def test_professional_question_should_use_rag(self, monkeypatch):
        monkeypatch.setattr(lrc, "_find_chat", lambda chat_id: {"id": chat_id, "prompt": {"top_n": 5}})
        monkeypatch.setattr(lrc, "_resolve_chat_dataset_ids", lambda chat: ["ds-1"])
        monkeypatch.setattr(lrc, "_general_chat_answer", lambda q: (_ for _ in ()).throw(AssertionError("rag path should not call smalltalk")))
        monkeypatch.setattr(
            lrc,
            "_collect_context",
            lambda *args, **kwargs: [
                {"dataset_id": "ds-1", "doc_id": "doc-1", "doc_name": "doc-1", "score": 0.91, "text": "测试内容"}
            ],
        )
        monkeypatch.setattr(lrc, "_llm_answer", lambda question, context_items, chat: "RAG ANSWER")

        resp = lrc.chat_completion_local(
            "chat-2",
            [{"role": "user", "content": "根据知识库对比实验参数"}],
            request_id="req-rag-1",
        )
        payload = resp.json()

        assert resp.status_code == 200
        assert payload["data"]["answer"] == "RAG ANSWER"
        assert len(payload["data"]["reference"]) == 1
        assert payload["data"]["request_id"] == "req-rag-1"


class TestChatHistoryStorageConsistency:
    def test_history_read_write_consistency(self, monkeypatch, temp_dir):
        db_path = os.path.join(temp_dir, "chat_history_test.db")
        monkeypatch.setattr(cr, "CHAT_DB_PATH", db_path)
        monkeypatch.setattr(cr, "LEGACY_CHAT_HISTORY_DIR", os.path.join(temp_dir, "legacy_hist"))
        monkeypatch.setattr(cr, "LEGACY_CHAT_METADATA_DIR", os.path.join(temp_dir, "legacy_meta"))
        cr._DB_READY = False
        chat_id = "chat-history-1"

        baseline = [
            {"role": "user", "content": "u1", "timestamp": 1000},
            {"role": "assistant", "content": "a1", "timestamp": 1001, "references": [{"dataset_id": "d1"}]},
        ]

        cr._replace_chat_history(chat_id, baseline)
        loaded = cr._read_chat_history(chat_id)
        assert len(loaded) == 2
        assert loaded[0]["role"] == "user"
        assert loaded[1]["content"] == "a1"
        assert isinstance(loaded[1].get("references"), list)

        cr._append_chat_message(chat_id, {"role": "assistant", "content": "a2", "timestamp": 1002})
        loaded_after_append = cr._read_chat_history(chat_id)
        assert len(loaded_after_append) == 3
        assert loaded_after_append[-1]["content"] == "a2"

    def test_rollback_history_to_index(self, monkeypatch, temp_dir):
        db_path = os.path.join(temp_dir, "chat_history_rollback_test.db")
        monkeypatch.setattr(cr, "CHAT_DB_PATH", db_path)
        monkeypatch.setattr(cr, "LEGACY_CHAT_HISTORY_DIR", os.path.join(temp_dir, "legacy_hist"))
        monkeypatch.setattr(cr, "LEGACY_CHAT_METADATA_DIR", os.path.join(temp_dir, "legacy_meta"))
        cr._DB_READY = False
        chat_id = "chat-rollback-1"

        # 写入 6 条消息 (索引 0-5)
        history = [
            {"role": "user", "content": "u1", "timestamp": 1000},
            {"role": "assistant", "content": "a1", "timestamp": 1001},
            {"role": "user", "content": "u2", "timestamp": 1002},
            {"role": "assistant", "content": "a2", "timestamp": 1003},
            {"role": "user", "content": "u3", "timestamp": 1004},
            {"role": "assistant", "content": "a3", "timestamp": 1005},
        ]
        cr._replace_chat_history(chat_id, history)
        assert len(cr._read_chat_history(chat_id)) == 6

        # 回滚到索引 2 (保留 0,1,2，删除 3,4,5)
        cr._rollback_history_to_index(chat_id, 2)
        remaining = cr._read_chat_history(chat_id)
        assert len(remaining) == 3
        assert remaining[0]["content"] == "u1"
        assert remaining[1]["content"] == "a1"
        assert remaining[2]["content"] == "u2"

        # 回滚到索引 0 (保留 0，删除 1,2)
        cr._rollback_history_to_index(chat_id, 0)
        remaining = cr._read_chat_history(chat_id)
        assert len(remaining) == 1
        assert remaining[0]["content"] == "u1"

    def test_rollback_index_out_of_range(self, monkeypatch, temp_dir):
        db_path = os.path.join(temp_dir, "chat_history_rollback_oob_test.db")
        monkeypatch.setattr(cr, "CHAT_DB_PATH", db_path)
        monkeypatch.setattr(cr, "LEGACY_CHAT_HISTORY_DIR", os.path.join(temp_dir, "legacy_hist"))
        monkeypatch.setattr(cr, "LEGACY_CHAT_METADATA_DIR", os.path.join(temp_dir, "legacy_meta"))
        cr._DB_READY = False
        chat_id = "chat-rollback-oob-1"

        cr._replace_chat_history(chat_id, [
            {"role": "user", "content": "u1", "timestamp": 1000},
        ])

        try:
            cr._rollback_history_to_index(chat_id, 5)
            assert False, "should have raised ApiError"
        except cr.ApiError as e:
            assert e.code == "INVALID_INDEX"


class TestParseSchedule:
    def test_select_schedulable_doc_ids(self):
        docs = [
            {"id": "d-1", "status": "1", "run": "DONE", "chunk_count": 2, "chunk_total": 2, "chunk_done": 2, "parse_percent": 100},
            {"id": "d-2", "status": "1", "run": "FAILED", "chunk_count": 2, "chunk_total": 2, "chunk_done": 1, "parse_percent": 50},
            {"id": "d-3", "status": "1", "run": "PROCESSING", "chunk_count": 2, "chunk_total": 2, "chunk_done": 1, "parse_percent": 50},
            {"id": "d-4", "status": "0", "run": "FAILED", "chunk_count": 2, "chunk_total": 2, "chunk_done": 1, "parse_percent": 50},
            {"id": "d-5", "status": "1", "run": "READY"},
        ]
        selected = sys_api._select_schedulable_doc_ids(docs, batch_size=4)
        assert selected == ["d-2", "d-5"]

    def test_enable_disable_schedule(self, monkeypatch):
        class DummyThread:
            def __init__(self, target=None, args=None, daemon=None):
                self._alive = False
            def start(self):
                self._alive = True
            def is_alive(self):
                return self._alive
        monkeypatch.setattr(sys_api.threading, "Thread", DummyThread)
        kb_id = "kb-schedule-test"
        schedule = sys_api._enable_parse_schedule(kb_id, interval_seconds=60, batch_size=4)
        assert schedule["enabled"] is True
        assert int(schedule["interval_seconds"]) == 60
        assert int(schedule["batch_size"]) == 4

        closed = sys_api._disable_parse_schedule(kb_id)
        assert closed["enabled"] is False

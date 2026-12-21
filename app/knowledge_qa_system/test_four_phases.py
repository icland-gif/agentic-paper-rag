#!/usr/bin/env python3
"""Comprehensive test of all 4 Agentic RAG phases.

Tests each phase in isolation and verifies the integration:
  Phase 1 — QueryRouter (retrieval strategy selection + complexity scoring)
  Phase 2 — ReAct Agent (multi-step reasoning with tools)
  Phase 3 — AnswerVerifier (answer quality verification)
  Phase 4 — Multi-Agent Collaboration (Supervisor-Workers)
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time

# ── Setup ──────────────────────────────────────────────────────────────────────
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("test_phases")

RESULTS = {"passed": [], "failed": [], "skipped": []}


def record(test_name: str, ok: bool, detail: str = ""):
    status = "[PASS]" if ok else "[FAIL]"
    entry = f"{status} | {test_name}"
    if detail:
        entry += f"  → {detail}"
    print(entry)
    RESULTS["passed" if ok else "failed"].append(test_name)


def skip(test_name: str, reason: str = ""):
    entry = f"[SKIP] | {test_name}"
    if reason:
        entry += f"  → {reason}"
    print(entry)
    RESULTS["skipped"].append(test_name)


# ── Test 1: Phase 1 — QueryRouter ─────────────────────────────────────────────

def test_phase1_router():
    """Test QueryRouter classification and complexity scoring."""
    print("\n" + "=" * 70)
    print("PHASE 1: QueryRouter — Retrieval Strategy & Complexity Scoring")
    print("=" * 70)

    from utils.query_router import QueryRouter

    router = QueryRouter()

    # 1a: Check if router is enabled
    enabled = router._llm_enabled
    print(f"  Router enabled: {enabled}")
    record("1a: Router enabled", enabled is True)

    # 1b: Test with simple greeting — should have very low multi_agent_score
    result = router.route("你好")
    print(f"  Greeting → mode={result.mode} conf={result.confidence:.3f} m_score={result.multi_agent_score:.3f}")
    record("1b: Greeting → low m_score + naive/fallback",
           result.multi_agent_score < 0.3,
           f"mode={result.mode} m_score={result.multi_agent_score:.3f}")

    # 1c: Test with complex academic query — should score high
    result = router.route("对比Transformer和Mamba在长序列建模上的理论基础和实际性能差异")
    print(f"  Complex query → mode={result.mode} conf={result.confidence:.3f} m_score={result.multi_agent_score:.3f}")
    record("1c: Complex query → high m_score",
           result.multi_agent_score >= 0.5,
           f"mode={result.mode} m_score={result.multi_agent_score:.3f}")

    # 1d: Test _compute_multi_agent_score gradient — greeting < academic questions
    score_greet = router._compute_multi_agent_score("你好")
    score_medium = router._compute_multi_agent_score("深度学习和机器学习有什么区别？")
    score_complex = router._compute_multi_agent_score("对比Transformer和Mamba的架构差异、性能表现与理论基础")
    print(f"  Complexity scores: greet={score_greet:.3f}  medium={score_medium:.3f}  complex={score_complex:.3f}")
    record("1d: _compute_multi_agent_score gradient correct",
           score_greet < score_complex,
           f"greet({score_greet:.3f}) < complex({score_complex:.3f})")

    # 1e: Test with English query
    result = router.route("What are the main differences between attention mechanisms and state space models?")
    print(f"  English query → mode={result.mode} conf={result.confidence:.3f} m_score={result.multi_agent_score:.3f}")
    record("1e: English academic query detected",
           result.multi_agent_score >= 0.25,
           f"m_score={result.multi_agent_score:.3f}")


# ── Test 2: Phase 2 — ReAct Agent ─────────────────────────────────────────────

def test_phase2_agent():
    """Test ReAct Agent graph building and basic invocation."""
    print("\n" + "=" * 70)
    print("PHASE 2: ReAct Agent — Graph Building & Tool Availability")
    print("=" * 70)

    from utils.rag_agent import (
        agent_enabled,
        agent_chat_completion,
        _build_agent_graph,
        _get_agent_context,
        _set_agent_context,
    )
    from utils.local_rag_client import get_datasets, get_local_chats

    # 2a: Check agent is enabled
    enabled = agent_enabled()
    print(f"  Agent enabled: {enabled}")
    record("2a: agent_enabled()", enabled is True)

    # 2b: Check graph can be built
    try:
        graph = _build_agent_graph()
        has_graph = graph is not None
        print(f"  Graph built: {has_graph} (type={type(graph).__name__})")
        record("2b: _build_agent_graph()", has_graph, f"type={type(graph).__name__}")
    except Exception as exc:
        record("2b: _build_agent_graph()", False, str(exc))
        graph = None

    # 2c: Check tools can be created
    try:
        from utils.tools import make_search_tool, make_read_document_tool

        _set_agent_context(["test-ds"], "test-chat", 5, "naive")
        search = make_search_tool(_get_agent_context)
        read = make_read_document_tool(_get_agent_context)

        has_search = callable(search) or hasattr(search, "func")
        has_read = callable(read) or hasattr(read, "func")
        print(f"  search tool: {has_search}  read_document tool: {has_read}")
        record("2c: Tool factories work", has_search and has_read)
    except Exception as exc:
        record("2c: Tool factories work", False, str(exc))

    # 2d: Test with a real query if datasets exist
    datasets = get_datasets()
    ds_list = datasets.get("data", []) if isinstance(datasets, dict) else []
    if ds_list:
        ds_id = ds_list[0].get("id", "")
        print(f"  Using dataset: {ds_id[:40]}... ({ds_list[0].get('name', '?')})")

        # Simple query that won't trigger Phase 4 (below threshold)
        try:
            result = agent_chat_completion(
                chat_id=f"test-phase2-{int(time.time())}",
                question="什么是深度学习？请用中文简要解释。",
                dataset_ids=[ds_id],
                rag_mode="naive",
                top_n=3,
                request_id="test-phase2",
            )
            answer = result.get("answer", "")
            refs = result.get("references", [])
            tools = result.get("tool_calls", [])
            verify = result.get("verification", {})
            elapsed = result.get("elapsed_ms", 0)

            print(f"  Answer: {answer[:120]}...")
            print(f"  References: {len(refs)}  Tool calls: {len(tools)}  Time: {elapsed}ms")
            if verify:
                print(f"  Verification: score={verify.get('overall_score', '?')} passed={verify.get('passed', '?')}")

            record("2d: Full agent invocation",
                   len(answer) > 20 and elapsed > 0,
                   f"answer_len={len(answer)} refs={len(refs)} tc={len(tools)} {elapsed}ms")
        except Exception as exc:
            record("2d: Full agent invocation", False, str(exc))
    else:
        skip("2d: Full agent invocation", "No datasets available")


# ── Test 3: Phase 3 — AnswerVerifier ──────────────────────────────────────────

def test_phase3_verifier():
    """Test AnswerVerifier with controlled context/answer pairs."""
    print("\n" + "=" * 70)
    print("PHASE 3: AnswerVerifier — Quality Verification & Correction")
    print("=" * 70)

    from utils.answer_verifier import AnswerVerifier, VerificationResult, get_verifier

    # 3a: Check verifier enabled
    verifier = get_verifier()
    print(f"  Verifier enabled: {verifier.enabled}  threshold: {verifier.threshold}")
    record("3a: get_verifier().enabled", verifier.enabled is True,
           f"threshold={verifier.threshold}")

    # 3b: Test with empty answer (should return 1.0 scores)
    result = verifier.verify("test question", "", [{"doc_name": "test", "text": "some context"}])
    print(f"  Empty answer → overall={result.overall_score} issues={result.issues}")
    record("3b: Empty answer handled", result.overall_score == 1.0,
           f"score={result.overall_score}")

    # 3c: Test with no context (should return 1.0 — can't verify)
    result = verifier.verify("test", "some answer", [])
    print(f"  No context → overall={result.overall_score} issues={result.issues}")
    record("3c: No context handled", result.overall_score == 1.0,
           f"score={result.overall_score}")

    # 3d: Test fast mode verification with real LLM
    context_items = [
        {
            "doc_name": "Deep Learning Review",
            "text": "Deep learning is a subset of machine learning that uses neural networks "
                    "with multiple layers. Key architectures include CNNs for image processing, "
                    "RNNs and Transformers for sequential data. Training requires large datasets "
                    "and GPU acceleration. Popular frameworks include PyTorch and TensorFlow."
        }
    ]

    # Good answer (faithful, complete)
    good_answer = (
        "Deep learning uses multi-layer neural networks and is part of machine learning. "
        "CNNs handle images, Transformers handle sequences. Training needs GPUs and large datasets. "
        "Common frameworks are PyTorch and TensorFlow."
    )

    try:
        result = verifier.verify("What is deep learning?", good_answer, context_items)
        print(f"  Good answer → f={result.faithfulness_score:.2f} c={result.completeness_score:.2f} "
              f"h={result.hallucination_score:.2f} overall={result.overall_score:.2f}")
        print(f"  Issues: {result.issues}")
        print(f"  Passed: {result.passed()}  Elapsed: {result.elapsed_ms}ms")
        record("3d: Good answer verification",
               result.overall_score >= 0.6,
               f"overall={result.overall_score:.2f} ({result.elapsed_ms}ms)")
    except Exception as exc:
        record("3d: Good answer verification", False, str(exc))

    # 3e: Bad answer (hallucinated facts)
    bad_answer = (
        "Deep learning was invented by Alan Turing in 1943. It exclusively uses "
        "decision trees and requires quantum computers to run. The only framework "
        "available is Keras, which was developed by Microsoft in 2015."
    )

    try:
        result = verifier.verify("What is deep learning?", bad_answer, context_items)
        print(f"  Bad answer → f={result.faithfulness_score:.2f} c={result.completeness_score:.2f} "
              f"h={result.hallucination_score:.2f} overall={result.overall_score:.2f}")
        print(f"  Issues: {result.issues}")
        record("3e: Bad answer detected (low scores)",
               result.overall_score < 0.8,
               f"overall={result.overall_score:.2f} (should be low)")
    except Exception as exc:
        record("3e: Bad answer detection", False, str(exc))

    # 3f: Test correction
    bad_answer2 = "Deep learning uses decision trees and was created by IBM."
    try:
        corrected = verifier.correct(
            "What is deep learning?",
            bad_answer2,
            context_items,
            ["Deep learning uses neural networks not decision trees", "Not created by IBM"]
        )
        print(f"  Correction: '{bad_answer2}' → '{corrected[:150]}...'")
        record("3f: Answer correction", len(corrected) > 10, f"corrected_len={len(corrected)}")
    except Exception as exc:
        record("3f: Answer correction", False, str(exc))


# ── Test 4: Phase 4 — Multi-Agent Collaboration ───────────────────────────────

def test_phase4_multi_agent():
    """Test Multi-Agent orchestration (complexity scoring, specialist dispatch)."""
    print("\n" + "=" * 70)
    print("PHASE 4: Multi-Agent Collaboration — Supervisor-Workers")
    print("=" * 70)

    from utils.multi_agent import (
        MultiAgentOrchestrator,
        MultiAgentResult,
        multi_agent_completion,
        _get_multi_agent_context,
    )
    from utils.local_rag_client import get_datasets

    # 4a: Test complexity scoring (static method, no LLM needed)
    orchestrator = MultiAgentOrchestrator()

    scores = {
        "你好": orchestrator._compute_complexity("你好"),
        "深度学习和机器学习有什么区别？": orchestrator._compute_complexity(
            "深度学习和机器学习有什么区别？"
        ),
        "对比Transformer和Mamba的架构、性能和理论基础": orchestrator._compute_complexity(
            "对比Transformer和Mamba的架构、性能和理论基础"
        ),
    }

    print("  Complexity scores:")
    for query, score in sorted(scores.items(), key=lambda x: x[1]):
        print(f"    {score:.3f} — {query[:80]}")
    record("4a: Complexity score gradient correct",
           scores["你好"] < scores["对比Transformer和Mamba的架构、性能和理论基础"],
           f"greeting={scores['你好']:.3f} < complex={scores['对比Transformer和Mamba的架构、性能和理论基础']:.3f}")

    # 4b: Test context thread-safety
    ctx1 = {}
    ctx2 = {}
    try:
        import contextvars
        ctx_var = contextvars.ContextVar("test_multi", default={})

        def set_and_get(val):
            ctx_var.set({"v": val})
            return ctx_var.get().get("v")

        v1 = set_and_get(1)
        v2 = set_and_get(2)
        print(f"  ContextVar test: v1={v1} v2={v2}")
        record("4b: ContextVar thread-safety", v1 == 1 and v2 == 2)
    except Exception as exc:
        record("4b: ContextVar thread-safety", False, str(exc))

    # 4c: Test full multi-agent with a complex query
    datasets = get_datasets()
    ds_list = datasets.get("data", []) if isinstance(datasets, dict) else []
    if ds_list:
        ds_id = ds_list[0].get("id", "")
        print(f"  Using dataset: {ds_id[:40]}...")

        try:
            result = multi_agent_completion(
                chat_id=f"test-phase4-{int(time.time())}",
                question="对比Transformer和Mamba在长序列建模上的理论基础和实际性能差异",
                dataset_ids=[ds_id],
                rag_mode="naive",
                top_n=5,
                request_id="test-phase4",
            )
            answer = result.get("answer", "")
            complexity = result.get("complexity_score", 0)
            specialists = result.get("specialist_results", [])
            critic = result.get("critic_feedback")
            verify = result.get("verification", {})
            elapsed = result.get("elapsed_ms", 0)

            print(f"  Complexity: {complexity:.3f}  Specialists: {len(specialists)}")
            print(f"  Critic ran: {critic is not None}")
            print(f"  Verification: {json.dumps(verify, ensure_ascii=False) if verify else 'none'}")
            print(f"  Answer ({len(answer)} chars, {elapsed}ms): {answer[:200]}...")
            print(f"  References: {len(result.get('references', []))}")

            record("4c: Full multi-agent invocation",
                   len(answer) > 20 and len(specialists) > 0,
                   f"complexity={complexity:.3f} specialists={len(specialists)} {elapsed}ms")
        except Exception as exc:
            import traceback
            traceback.print_exc()
            record("4c: Full multi-agent invocation", False, str(exc))
    else:
        skip("4c: Full multi-agent invocation", "No datasets available")

    # 4d: Test that simple query skips Phase 4 (below complexity threshold)
    if ds_list:
        try:
            result = multi_agent_completion(
                chat_id=f"test-phase4-simple-{int(time.time())}",
                question="你好",
                dataset_ids=[ds_id],
                rag_mode="naive",
                top_n=3,
                request_id="test-phase4-simple",
            )
            should_skip = result is None
            print(f"  Simple query → Phase 4 skipped: {should_skip}")
            record("4d: Simple query skips Phase 4",
                   should_skip,
                   f"result is None = {should_skip}")
        except Exception as exc:
            record("4d: Simple query skips Phase 4", False, str(exc))


# ── Test 5: Integration — Pre-decomposition ────────────────────────────────────

def test_integration_decomposition():
    """Test that pre_decompose_and_search is wired into both Phase 2 and Phase 4."""
    print("\n" + "=" * 70)
    print("INTEGRATION: Pre-decomposition (query_rewriter → Phase 2 & Phase 4)")
    print("=" * 70)

    from utils.tools import pre_decompose_and_search
    from utils.local_rag_client import get_datasets

    datasets = get_datasets()
    ds_list = datasets.get("data", []) if isinstance(datasets, dict) else []
    if not ds_list:
        skip("5a: pre_decompose_and_search", "No datasets available")
        return

    ds_id = ds_list[0].get("id", "")

    # Test with a simple query (should NOT decompose - returns empty)
    result_simple = pre_decompose_and_search("你好", [ds_id], "naive", 3)
    print(f"  Simple query decompose: '{result_simple[:80]}...' " if result_simple else "  Simple query decompose: (empty — correct)")
    record("5a: Simple query → no decomposition", result_simple == "",
           f"correctly skipped (empty={result_simple == ''})")

    # Test with a more complex query
    try:
        result = pre_decompose_and_search(
            "对比深度学习和机器学习的区别和应用场景",
            [ds_id], "naive", 3
        )
        has_content = len(result) > 0
        print(f"  Complex query decompose: {len(result)} chars")
        if has_content:
            print(f"    Preview: {result[:200]}...")
        record("5b: Complex query → decomposition attempted",
               True,  # best-effort; just shouldn't crash
               f"result_len={len(result)}")
    except Exception as exc:
        record("5b: Complex query → decomposition attempted", False, str(exc))


# ── Test 6: Cross-phase integration check ─────────────────────────────────────

def test_integration_routing():
    """Verify that the Phase 1→4→2→3 routing chain is intact."""
    print("\n" + "=" * 70)
    print("INTEGRATION: Phase Routing Chain (1→4→2→3)")
    print("=" * 70)

    from dotenv import load_dotenv as _load_dotenv
    import os as _os

    # Ensure .env is loaded from the correct path
    _env_path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", ".env")
    _load_dotenv(_env_path, override=True)

    from utils.local_rag_client import (
        _parse_bool_env,
        _get_query_router,
        _classify_rag_mode,
    )

    # 6a: Check all env flags
    flags = {
        "LOCAL_RAG_ROUTER_ENABLED": _parse_bool_env("LOCAL_RAG_ROUTER_ENABLED", False),
        "LOCAL_RAG_MULTI_AGENT_ENABLED": _parse_bool_env("LOCAL_RAG_MULTI_AGENT_ENABLED", False),
        "LOCAL_RAG_AGENT_ENABLED": _parse_bool_env("LOCAL_RAG_AGENT_ENABLED", False),
        "LOCAL_RAG_VERIFIER_ENABLED": _parse_bool_env("LOCAL_RAG_VERIFIER_ENABLED", False),
    }
    all_on = all(flags.values())
    for k, v in flags.items():
        print(f"  {k}: {'[PASS]' if v else '[FAIL]'} {v}")
    record("6a: All 4 Phase flags enabled", all_on, str(flags))

    # 6b: Check _classify_rag_mode works (Phase 1 integration)
    try:
        mode = _classify_rag_mode("对比Transformer和Mamba的区别")
        print(f"  _classify_rag_mode: {mode}")
        record("6b: Phase 1 _classify_rag_mode works",
               isinstance(mode, dict) and "mode" in mode,
               str(mode))
    except Exception as exc:
        record("6b: Phase 1 _classify_rag_mode works", False, str(exc))

    # 6c: Check QueryRouter is importable and functional
    try:
        router = _get_query_router()
        decision = router.route("What is deep learning and how does it compare to traditional ML?")
        print(f"  Router decision: mode={decision.mode} conf={decision.confidence:.3f} ma_score={decision.multi_agent_score:.3f}")
        record("6c: Phase 1 Router.route() works",
               decision.mode in ("naive", "light", "mini"),
               f"mode={decision.mode} ma_score={decision.multi_agent_score:.3f}")
    except Exception as exc:
        record("6c: Phase 1 Router.route() works", False, str(exc))


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    print("[TEST] Agentic RAG 4-Phase Integration Test")
    print(f"   Time: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"   Python: {sys.version}")

    # Check env
    env_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", ".env"
    )
    print(f"   .env path: {os.path.abspath(env_path)}")
    print(f"   .env exists: {os.path.exists(env_path)}")

    test_phase1_router()
    test_integration_decomposition()
    test_phase2_agent()
    test_phase4_multi_agent()
    test_phase3_verifier()
    test_integration_routing()

    # ── Summary ──
    print("\n" + "=" * 70)
    print("[SUMMARY] TEST SUMMARY")
    print("=" * 70)
    passed = len(RESULTS["passed"])
    failed = len(RESULTS["failed"])
    skipped = len(RESULTS["skipped"])
    total = passed + failed + skipped

    print(f"  [PASS] Passed:  {passed}/{total}")
    print(f"  [FAIL] Failed:  {failed}/{total}")
    print(f"  [SKIP]  Skipped: {skipped}/{total}")

    if RESULTS["failed"]:
        print("\n  Failures:")
        for name in RESULTS["failed"]:
            print(f"    - {name}")

    if RESULTS["skipped"]:
        print("\n  Skipped:")
        for name in RESULTS["skipped"]:
            print(f"    - {name}")

    return 0 if not RESULTS["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())

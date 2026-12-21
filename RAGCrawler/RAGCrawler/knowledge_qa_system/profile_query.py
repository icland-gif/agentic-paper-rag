#!/usr/bin/env python3
"""Profile the query "你可以帮我设计哪些仿生材料" — pinpoint where time is spent."""

import os, sys, time, logging

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

logging.basicConfig(
    level=logging.WARNING,  # suppress INFO spam
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)

T = {}  # timing registry


def mark(label: str):
    T[label] = time.perf_counter()


def elapsed(label: str) -> str:
    """Return elapsed since label as a human-readable string."""
    if label not in T:
        return "?"
    dt = time.perf_counter() - T[label]
    return f"{dt:.2f}s"


def step(title: str):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")
    T[title] = time.perf_counter()


def done():
    t = time.perf_counter()
    keys = list(T.keys())
    if len(keys) >= 2:
        dt = t - T[keys[-1]]
        print(f"  → took {dt:.2f}s")


def main():
    from utils.local_rag_client import get_datasets

    datasets = get_datasets()
    ds_list = datasets.get("data", []) if isinstance(datasets, dict) else []
    if not ds_list:
        print("ERROR: No datasets found")
        return

    ds_id = ds_list[0].get("id", "")
    q = "你可以帮我设计哪些仿生材料"

    # ── Step 0: Intent Classification ──
    step("Step 0: Intent Classification")
    from utils.local_rag_client import _classify_chat_intent
    intent = _classify_chat_intent(q)
    print(f"  intent={intent['intent']}  smalltalk={intent['smalltalk_score']:.1f}  rag={intent['rag_score']:.1f}")
    done()

    # ── Step 1: Phase 1 Router ──
    step("Step 1: Phase 1 — QueryRouter")
    from utils.local_rag_client import _classify_rag_mode
    rag_mode = _classify_rag_mode(q)
    print(f"  mode={rag_mode['mode']}  source={rag_mode['source']}  m_score={rag_mode.get('multi_agent_score', '?')}")
    done()

    # ── Step 2: Phase 4 Complexity ──
    step("Step 2: Phase 4 — Complexity Check")
    from utils.multi_agent import MultiAgentOrchestrator
    orch = MultiAgentOrchestrator()
    should, score = orch.should_activate(q)
    print(f"  activate={should}  complexity={score:.3f}  threshold={orch._min_complexity}")
    done()

    # ── Step 3: Pre-decomposition ──
    step("Step 3: Pre-decomposition (query_rewriter → sub-queries → search)")
    from utils.tools import pre_decompose_and_search
    pc_start = time.perf_counter()
    pre_context = pre_decompose_and_search(q, [ds_id], rag_mode["mode"], 5)
    pc_elapsed = time.perf_counter() - pc_start
    print(f"  result: {len(pre_context)} chars  → took {pc_elapsed:.2f}s")
    done()

    # ── Step 4: Phase 2 Agent Graph Build ──
    step("Step 4: Phase 2 — Agent Graph Build")
    from utils.rag_agent import _build_agent_graph, _set_agent_context
    _set_agent_context([ds_id], "profile-chat", 5, rag_mode["mode"])
    g = _build_agent_graph()
    print(f"  graph type: {type(g).__name__}")
    done()

    # ── Step 5: Phase 2 Agent Invocation ──
    step("Step 5: Phase 2 — Agent Invocation (this is usually the bottleneck)")
    from utils.rag_agent import agent_chat_completion
    agent_start = time.perf_counter()
    result = agent_chat_completion(
        chat_id=f"profile-{int(time.time())}",
        question=q,
        dataset_ids=[ds_id],
        rag_mode=rag_mode["mode"],
        top_n=5,
        request_id="profile-query",
    )
    agent_elapsed = time.perf_counter() - agent_start
    answer_len = len(result.get("answer", ""))
    refs = len(result.get("references", []))
    tc = len(result.get("tool_calls", []))
    verify = result.get("verification", {})
    print(f"  answer: {answer_len} chars  refs: {refs}  tool_calls: {tc}")
    print(f"  verification: score={verify.get('overall_score', '?')}  passed={verify.get('passed', '?')}")
    print(f"  total agent time: {agent_elapsed:.2f}s")
    done()

    # ── Summary ──
    print(f"\n{'='*60}")
    print("  SUMMARY: Where does the time go?")
    print(f"{'='*60}")

    # Try to estimate breakdown
    # Step 3 (pre-decomp) + Step 5 (agent) are the main costs
    print(f"  Pre-decomposition: {pc_elapsed:.2f}s")
    print(f"  Agent invocation:   {agent_elapsed:.2f}s")
    print(f"  Total LLM roundtrips in agent: ~{tc + 2} (decompose sub-queries + {tc} tool calls + final answer)")

    if agent_elapsed > 30:
        print(f"\n  ⚠️  Agent took >30s — bottleneck identified!")
        print(f"  Suggestions:")
        print(f"    1. Reduce pre-decomposition sub-queries (currently generates many)")
        print(f"    2. Limit agent max iterations ({tc} tool calls used)")
        print(f"    3. Set max_tokens on LLM calls to speed up responses")


if __name__ == "__main__":
    main()

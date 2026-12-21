"""RAGAS 调试脚本"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["OPENAI_API_KEY"] = os.getenv("DASHSCOPE_API_KEY", "")
os.environ["OPENAI_BASE_URL"] = os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")

from langchain_openai import ChatOpenAI
from ragas.llms import LangchainLLMWrapper
from ragas import evaluate
from ragas.metrics import answer_relevancy, context_relevancy, faithfulness
from datasets import Dataset
import time

# 测试数据
test_data = [
    {
        "question": "What is the main topic?",
        "answer": "The main topic is artificial intelligence.",
        "contexts": ["Artificial intelligence is a branch of computer science."],
    }
]

print("步骤 1: 准备数据...")
dataset = Dataset.from_list(test_data)
print(f"数据准备完成: {len(dataset)} 条")

print("\n步骤 2: 初始化 LLM...")
model = os.getenv("DASHSCOPE_MODEL", "qwen-turbo")
llm = ChatOpenAI(
    model=model,
    api_key=os.getenv("DASHSCOPE_API_KEY"),
    base_url=os.getenv("DASHSCOPE_BASE_URL"),
    temperature=0,
    request_timeout=30
)
print(f"LLM 初始化完成，使用模型: {model}")

print("\n步骤 3: 测试 LLM...")
try:
    resp = llm.invoke("Say 'test'")
    print(f"LLM 测试成功: {resp.content}")
except Exception as e:
    print(f"LLM 测试失败: {e}")
    sys.exit(1)

print("\n步骤 4: 创建 RAGAS LLM wrapper...")
ragas_llm = LangchainLLMWrapper(llm)
print("RAGAS LLM wrapper 创建完成")

print("\n步骤 5: 设置指标...")
metrics = [answer_relevancy, context_relevancy, faithfulness]
for metric in metrics:
    metric.llm = ragas_llm
    print(f"  - {metric.name} 设置完成")

print("\n步骤 6: 单独测试每个指标...")

# 单独测试 context_relevancy (通常最容易测试)
print("\n测试 context_relevancy...")
try:
    from ragas.run_config import RunConfig
    start = time.time()
    result = context_relevancy.score(dataset, run_config=RunConfig(timeout=30))
    print(f"context_relevancy 完成: {result}")
except Exception as e:
    print(f"context_relevancy 失败: {e}")

# 单独测试 answer_relevancy
print("\n测试 answer_relevancy...")
try:
    start = time.time()
    result = answer_relevancy.score(dataset, run_config=RunConfig(timeout=30))
    print(f"answer_relevancy 完成: {result}")
except Exception as e:
    print(f"answer_relevancy 失败: {e}")

print("\n步骤 7: 完整评测...")
try:
    start = time.time()
    print("调用 evaluate (这可能需要一些时间)...")
    score = evaluate(dataset, metrics=metrics, llm=ragas_llm, run_config=RunConfig(timeout=60))
    print(f"评测完成! 耗时: {time.time() - start:.1f}秒")
    print(f"结果: {score}")
except Exception as e:
    print(f"评测失败: {e}")
    import traceback
    traceback.print_exc()
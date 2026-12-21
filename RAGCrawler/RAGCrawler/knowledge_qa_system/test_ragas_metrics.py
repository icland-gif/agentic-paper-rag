"""RAGAS 逐指标测试脚本"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

os.environ["OPENAI_API_KEY"] = os.getenv("DASHSCOPE_API_KEY", "")
os.environ["OPENAI_BASE_URL"] = os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")

from langchain_openai import ChatOpenAI
from ragas.llms import LangchainLLMWrapper
from datasets import Dataset

model = os.getenv("DASHSCOPE_MODEL", "qwen-turbo")
api_key = os.getenv("DASHSCOPE_API_KEY")
base_url = os.getenv("DASHSCOPE_BASE_URL")

print(f"使用模型: {model}")
print(f"API: {base_url}\n")

# 创建 LLM
llm = ChatOpenAI(model=model, api_key=api_key, base_url=base_url, temperature=0)
ragas_llm = LangchainLLMWrapper(llm)

# 测试数据
test_data = [{
    "question": "What is AI?",
    "answer": "AI stands for Artificial Intelligence.",
    "contexts": ["Artificial Intelligence is a field of computer science."],
}]

dataset = Dataset.from_list(test_data)

# 逐个测试指标
from ragas.metrics import answer_relevancy, context_relevancy, faithfulness

print("="*50)
print("测试 1: context_relevancy")
print("="*50)
try:
    # 直接设置 llm
    context_relevancy.llm = ragas_llm
    print("调用 context_relevancy.score()...")
    result = context_relevancy.score(dataset)
    print(f"结果: {result}")
except Exception as e:
    print(f"失败: {e}")
    import traceback
    traceback.print_exc()

print("\n" + "="*50)
print("测试 2: faithfulness")
print("="*50)
try:
    faithfulness.llm = ragas_llm
    print("调用 faithfulness.score()...")
    result = faithfulness.score(dataset)
    print(f"结果: {result}")
except Exception as e:
    print(f"失败: {e}")
    import traceback
    traceback.print_exc()

print("\n" + "="*50)
print("测试 3: answer_relevancy")
print("="*50)
try:
    answer_relevancy.llm = ragas_llm
    print("调用 answer_relevancy.score()...")
    result = answer_relevancy.score(dataset)
    print(f"结果: {result}")
except Exception as e:
    print(f"失败: {e}")
    import traceback
    traceback.print_exc()

print("\n" + "="*50)
print("测试 4: 完整 evaluate()")
print("="*50)
try:
    from ragas import evaluate
    metrics = [context_relevancy, faithfulness, answer_relevancy]
    print("调用 evaluate()...")
    score = evaluate(dataset, metrics=metrics, llm=ragas_llm)
    print(f"结果: {score.to_dict()}")
except Exception as e:
    print(f"失败: {e}")
    import traceback
    traceback.print_exc()

print("\n所有测试完成!")
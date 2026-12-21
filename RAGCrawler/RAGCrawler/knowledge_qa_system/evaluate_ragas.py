import os
import sys
import json
import time
from typing import List, Dict, Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 必须先加载 .env
from dotenv import load_dotenv
load_dotenv()

# 设置环境变量 - 让 RAGAS 内部也使用这些配置
os.environ["OPENAI_API_KEY"] = os.getenv("DASHSCOPE_API_KEY", "")
os.environ["OPENAI_BASE_URL"] = os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")

print(f"配置:")
print(f"  API: {os.getenv('DASHSCOPE_BASE_URL')}")
print(f"  Model: {os.getenv('DASHSCOPE_MODEL', 'qwen-turbo')}")

HAS_RAGAS = False
try:
    from ragas import evaluate
    from ragas.metrics import answer_relevancy, context_relevancy, faithfulness
    from datasets import Dataset
    from langchain_openai import ChatOpenAI
    from ragas.llms import LangchainLLMWrapper
    HAS_RAGAS = True
except ImportError as e:
    print(f"导入失败: {e}")

def get_knowledge_bases():
    from knowledge_qa_system.utils.local_rag_client import get_datasets
    return get_datasets()

def create_chat_and_qa(dataset_id: str, questions: List[str]) -> List[Dict[str, Any]]:
    from knowledge_qa_system.utils.local_rag_client import (
        create_local_chat,
        update_local_chat,
        chat_completion_local,
    )
    
    results = []
    
    try:
        create_result = create_local_chat(f"RAGAS Eval {int(time.time())}")
        if create_result.get("code") != 0:
            print(f"创建对话失败: {create_result.get('message')}")
            return results
        
        chat_id = create_result.get("data", {}).get("id")
        if not chat_id:
            print("创建对话失败: 未返回 chat_id")
            return results
        
        update_result = update_local_chat(chat_id, {"dataset_ids": [dataset_id]})
        if update_result.get("code") != 0:
            print(f"关联知识库失败: {update_result.get('message')}")
            return results
        
        print(f"创建对话成功: {chat_id}")
        
        for question in questions:
            try:
                response = chat_completion_local(
                    chat_id,
                    [{"role": "user", "content": question}],
                    stream=False
                )
                
                if response.status_code == 200:
                    resp_data = response.json()
                    data_section = resp_data.get("data", {})
                    
                    answer = data_section.get("answer", "")
                    references = data_section.get("reference", []) or data_section.get("references", [])
                    
                    contexts = []
                    for ref in references:
                        if isinstance(ref, dict):
                            contexts.append(ref.get("content", ""))
                        elif isinstance(ref, str):
                            contexts.append(ref)
                    
                    results.append({
                        "question": question,
                        "answer": answer,
                        "contexts": contexts,
                    })
                else:
                    print(f"请求失败 ({response.status_code}): {question[:50]}")
                    results.append({
                        "question": question,
                        "answer": "",
                        "contexts": [],
                    })
            except Exception as e:
                print(f"问题处理失败: {question[:50]}... Error: {str(e)}")
                results.append({
                    "question": question,
                    "answer": "",
                    "contexts": [],
                })
                
    except Exception as e:
        print(f"创建对话异常: {str(e)}")
    
    return results

def run_ragas_evaluation(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not HAS_RAGAS:
        raise ImportError("ragas 未安装")
    
    try:
        # 创建 ChatOpenAI 实例，使用 qwen-turbo
        model = os.getenv("DASHSCOPE_MODEL", "qwen-turbo")
        api_key = os.getenv("DASHSCOPE_API_KEY")
        base_url = os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
        
        print(f"\n创建 LLM (model={model})...")
        llm = ChatOpenAI(
            model=model,
            api_key=api_key,
            base_url=base_url,
            temperature=0,
            max_retries=2,
        )
        
        # 测试 LLM
        print("测试 LLM...")
        test_resp = llm.invoke("Say 'OK'")
        print(f"LLM 测试成功: {test_resp.content}")
        
        # 创建 RAGAS LLM wrapper
        ragas_llm = LangchainLLMWrapper(llm)
        
        dataset = Dataset.from_list(results)
        
        # 设置指标
        metrics = [answer_relevancy, context_relevancy, faithfulness]
        
        print("\n开始评测...")
        # 直接传入 llm 参数
        score = evaluate(
            dataset,
            metrics=metrics,
            llm=ragas_llm,
        )
        
        return score.to_dict()
        
    except Exception as e:
        import traceback
        error_msg = f"{str(e)}"
        traceback_msg = traceback.format_exc()
        print(f"\n评测失败: {error_msg}")
        print(f"\n详细错误:\n{traceback_msg}")
        return {"error": error_msg, "traceback": traceback_msg}

def print_evaluation_report(results: Dict[str, Any]):
    print("\n" + "="*60)
    print("RAGAS 评测报告")
    print("="*60)
    
    if "error" in results:
        print(f"错误: {results['error']}")
        return
    
    scores = results.get('scores', {})
    print("\n各项指标得分 (0-1):")
    print(f"  ✅ 答案相关性: {scores.get('answer_relevancy', 'N/A')}")
    print(f"  ✅ 上下文相关性: {scores.get('context_relevancy', 'N/A')}")
    print(f"  ✅ 忠实度: {scores.get('faithfulness', 'N/A')}")
    
    avg_score = sum([v for v in scores.values() if isinstance(v, (int, float))]) / len(scores) if scores else 0
    print(f"\n  📊 平均得分: {avg_score:.2f}")

def list_knowledge_bases():
    print("\n正在获取知识库列表...")
    datasets = get_knowledge_bases()
    
    if not datasets or datasets.get('code') != 0:
        print("没有找到知识库")
        return []
    
    kb_list = datasets.get('data', [])
    if not kb_list:
        print("没有找到知识库")
        return []
    
    print(f"\n找到 {len(kb_list)} 个知识库:")
    for i, kb in enumerate(kb_list, 1):
        kb_id = kb.get('id', '')
        name = kb.get('name', '')
        doc_count = kb.get('document_count', kb.get('doc_count', 0))
        print(f"  {i}. ID: {kb_id}")
        print(f"     名称: {name}")
        print(f"     文档数: {doc_count}")
    
    return kb_list

def main():
    if not HAS_RAGAS:
        print("请先安装 ragas: pip install ragas")
        sys.exit(1)
    
    kb_list = list_knowledge_bases()
    if not kb_list:
        sys.exit(1)
    
    if len(sys.argv) >= 2:
        dataset_id = sys.argv[1]
    else:
        idx = input("\n请输入要评测的知识库序号或ID: ")
        try:
            idx = int(idx) - 1
            dataset_id = kb_list[idx].get('id', '')
        except (ValueError, IndexError):
            dataset_id = idx
    
    print(f"\n正在测试知识库: {dataset_id}")
    
    test_questions = [
        "What is the main topic discussed in the documents?",
        "What are the key findings mentioned?",
        "What research methods were used?",
    ]
    
    print(f"测试问题数量: {len(test_questions)}")
    print("\n创建对话并获取问答结果...")
    
    results = create_chat_and_qa(dataset_id, test_questions)
    
    if not results:
        print("没有获取到问答结果")
        sys.exit(1)
    
    print(f"\n获取到 {len(results)} 个结果")
    
    evaluation = run_ragas_evaluation(results)
    print_evaluation_report(evaluation)
    
    report_path = f"ragas_report_{dataset_id}_{int(time.time())}.json"
    with open(report_path, 'w', encoding='utf-8') as f:
        json.dump(evaluation, f, ensure_ascii=False, indent=2)
    
    print(f"\n报告已保存到: {report_path}")

if __name__ == "__main__":
    main()
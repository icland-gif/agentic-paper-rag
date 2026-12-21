import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

# 使用阿里云 DashScope
api_key = os.getenv('DASHSCOPE_API_KEY')
base_url = os.getenv('DASHSCOPE_BASE_URL', 'https://dashscope.aliyuncs.com/compatible-mode/v1')
model = os.getenv('DASHSCOPE_MODEL', 'qwen3.7-plus')

print(f"API Key: {'已配置' if api_key else '未配置'}")
print(f"Base URL: {base_url}")
print(f"Model: {model}")

if not api_key:
    print("错误: 未配置 DASHSCOPE_API_KEY")
    sys.exit(1)

try:
    import openai
    client = openai.OpenAI(api_key=api_key, base_url=base_url)
    
    print("\n正在测试阿里云 DashScope API 连接...")
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": "Hello"}],
        max_tokens=10,
        timeout=30
    )
    print(f"API 测试成功!")
    print(f"回复: {response.choices[0].message.content}")
    
except Exception as e:
    print(f"API 测试失败: {str(e)}")
    print("\n可能的原因:")
    print("1. API Key 无效或已过期")
    print("2. 网络连接问题")
    print("3. 账户余额不足")
    print("4. 模型名称错误")
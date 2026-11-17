"""AI agent：調查統計方法偵測出的異常事件，產生事件報告。

- prompts.py  系統提示詞與事件描述
- tools.py    agent 能用的工具（查指標、搜尋 log、查部署紀錄）
- runner.py   agent 主迴圈：呼叫 LLM → 執行工具 → 把結果送回去，直到它提交報告
- mock_llm.py 假的 LLM，沒有 API key 或跑測試時使用（不花錢、結果固定）
"""

# 通用电路分析回复排版回归

- 判定：Pipeline 和聊天 API 的离线集成回归通过。基线 `964772a` 加本次工作区提示词改动。
- 命令：`.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/integration/test_pipeline_branches.py tests/integration/test_chat_api.py`
- 读数：`23 passed in 1.33s`。
- 首次运行遇到 Windows 临时目录权限错误，随后在沙箱外完成离线回归。
- 未执行真实模型答题和浏览器视觉验收。离线测试验证分支、工具回环和 API 契约。

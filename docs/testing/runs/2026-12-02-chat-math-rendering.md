# 聊天公式排版回归

- 判定：基于 `03c633f` 的工作区改动通过 Pipeline 与聊天 API 离线集成回归。
- 命令：`.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/integration/test_pipeline_branches.py tests/integration/test_chat_api.py`
- 读数：`23 passed in 1.64s`。
- 使用 Node 和实际 KaTeX 检查独立公式、行内下标、分式、代码块及解析失败回退。本机服务的首页和公式脚本均返回 HTTP 200。
- 未调用真实模型，也未做浏览器截图对照。

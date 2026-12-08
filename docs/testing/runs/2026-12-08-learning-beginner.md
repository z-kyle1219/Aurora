# 零基础自述提取回归

- 判定：`Passed`（API-INT-020，`661e2e7` 工作区修改）。
- 命令：`.venv/Scripts/python.exe -m pytest -q --basetemp=.pytest-learning-beginner-20261208 tests/integration/test_chat_api.py`。
- 读数：22 passed。
- 使用离线模型替身验证提取失败后的记录写入。真实模型漏记原因未验证。

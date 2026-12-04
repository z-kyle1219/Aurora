# 2026-12-04 聊天分层重构回归

- 判定：基于 `75ad338` 和本次工作区补丁，离线回归通过。
- 命令：`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider`。
- 读数：158 passed, 5 deselected, 9 xfailed。
- 未执行真实模型评测，沿用默认离线过滤。

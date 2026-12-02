# 会话标题离线回归

- 判定：基于 `879d331` 的工作区改动通过离线回归。
- 命令：`.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`。
- 读数：`149 passed, 5 deselected, 9 xfailed`。
- 未使用真实模型生成标题，也未进行浏览器视觉验收。

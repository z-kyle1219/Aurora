# 问答阶段计时验收

- 判定：离线回归通过。基线为 `d498d85`，包含本次工作区改动。
- 全量命令：`python -m pytest -q -p no:cacheprovider --basetemp <独立临时目录>`。
- 读数：169 passed，5 deselected，9 xfailed。
- 连续两问复现：`python -m pytest -q tests/integration/test_chat_api.py -k "api_int_018 and locate" -o log_cli=true --log-cli-level=INFO`。使用合成索引和模型替身，真实模型及部署延迟未测量。

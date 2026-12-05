# Kimi 复核日志验证

- 基准 revision 为 `c8c79d2`，验证对象为该 revision 上的本次工作区改动。
- 使用项目虚拟环境执行 `pytest -q -p no:cacheprovider tests/integration/test_chat_api.py -k api_int_016 --tb=short`，1 passed、14 deselected。
- 使用本地配置请求 Moonshot 中国站模型列表，返回 HTTP 401。未调用真实识图接口。

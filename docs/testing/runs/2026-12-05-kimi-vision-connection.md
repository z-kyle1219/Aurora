# Kimi 视觉连接验证

- 基准 revision 为 `c8c79d2`，验证对象为该 revision 上的工作区改动。
- 使用合成 PNG 验证 Moonshot 中国站的视觉接口。默认模型改用实际返回可解析结果的 `kimi-k3`。
- 离线执行 `pytest -q -p no:cacheprovider tests/integration/test_chat_api.py -k api_int_016 --tb=short`，1 passed、14 deselected。
- 未执行真实电路图识别质量验收。

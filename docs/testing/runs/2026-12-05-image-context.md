# 图片题面与改写预算验收

- 基准 revision 为 `ea0779f`，验收对象为该 revision 上的工作区改动。
- 使用项目虚拟环境执行 `pytest -q -p no:cacheprovider --basetemp <系统临时目录> --tb=short`。测试进程使用 Windows 默认临时目录权限。
- 离线结果为 162 passed、5 deselected、9 xfailed。
- 未调用真实 DeepSeek 或 Kimi。模型意图判断质量未在线验收。

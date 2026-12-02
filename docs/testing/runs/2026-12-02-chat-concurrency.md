# 跨会话并发回归

- 判定：基于 `dd7cecd` 的工作区改动通过离线回归。
- 命令：`.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`。
- 读数：`149 passed, 5 deselected, 9 xfailed`。
- Node 模拟确认生成中可新建、发送和切换，两个会话按相反顺序完成时回复归属正确。
- 本机服务通过就绪检查。未调用真实模型或执行浏览器端到端测试。

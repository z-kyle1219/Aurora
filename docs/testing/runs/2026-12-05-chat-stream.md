# 聊天流式输出验收

- 基准 revision 为 `bbf2989`，验收对象为工作区改动。
- 使用项目虚拟环境运行 `pytest -q -p no:cacheprovider --basetemp <系统临时目录> --tb=short`，测试进程使用 Windows 默认临时目录权限。166 passed、5 deselected、9 xfailed。
- 未通过真实模型或 nginx 入口验收。

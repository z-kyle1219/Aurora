# 2026-12-04 检索增强解题回归

- 判定：离线回归通过。基线为 `85b9376`，包含本次工作区改动。
- 命令：`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp <系统临时目录>`。
- 读数：155 passed, 5 deselected, 9 xfailed，退出码 0。
- 未执行范围：默认排除的在线用例，未调用真实 DeepSeek 或加载真实 BGE。
- 环境例外：工作区内的临时目录触发 Windows 权限错误，改用系统临时目录后完成验证。

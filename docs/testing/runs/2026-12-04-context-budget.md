# 2026-12-04 上下文预算回归

- 判定：基于 `0174c6e` 和本次工作区补丁，离线回归通过。
- 命令：`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider`。
- 读数：158 passed, 5 deselected, 9 xfailed。
- 未执行真实模型评测，沿用默认离线过滤。
- 沙箱内首次运行遇到 pytest 临时目录的 Windows 权限错误，随后在沙箱外重跑取得上述结果。

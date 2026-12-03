# 账号设置回归

- 基于 `d84f705` 的账号设置工作区离线回归通过。
- 使用项目虚拟环境运行 `pytest -q -p no:cacheprovider --basetemp <临时目录>`。
- 读数：151 passed, 5 deselected, 9 xfailed。
- Windows 沙箱下，测试进程将 pytest 创建的临时目录设为继承父目录权限。

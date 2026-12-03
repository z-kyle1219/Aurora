# 账号与聊天软删除回归

- 判定：基于 `d84f705` 的软删除工作区离线回归通过。
- 命令：用项目虚拟环境调用 `pytest.main(["-q", "-p", "no:cacheprovider", "--basetemp", 临时目录])`。
- 读数：151 passed, 5 deselected, 9 xfailed。
- Windows 沙箱不允许访问 pytest 以 `0700` 创建的临时目录，本次在测试进程内改用父目录权限。
- 未迁移现用聊天库，未运行真实模型或在线评测。

# 运放摆幅学习画像验收

基线 `283a59f` 加工作区改动。使用仓库虚拟环境运行 `pytest -q --basetemp .test-profile-normal -p no:cacheprovider`，仅在测试进程中用默认权限创建临时目录，以绕过 Windows 沙箱对 pytest 临时目录的访问限制。

167 passed，5 deselected，9 xfailed。API-INT-019 通过。

真实模型、图片识别和浏览器操作未执行。

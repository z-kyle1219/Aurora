# 图片追问与 Kimi 复核验收

- 基准 revision 为 `c82ed44`，验收对象为该 revision 上的本次工作区改动。
- 使用项目虚拟环境执行 `pytest -q -p no:cacheprovider --basetemp <系统临时目录> --tb=short`。Windows 环境拒绝访问 pytest 默认以 `0o700` 创建的临时目录，测试进程内改用 Windows 默认目录权限。
- 离线结果为 160 passed、5 deselected、9 xfailed。
- 使用合成 PNG 直连 Kimi 时收到 `APIConnectionError`，未验证实际鉴权与视觉返回。真实电路图上的复核效果未验收。

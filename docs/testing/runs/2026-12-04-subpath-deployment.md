# nginx 子路径部署回归

- 判定：离线回归通过。基线 `1c080a1`，包含本次部署改动。
- 命令：`.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp <系统临时目录>`。
- 结果：156 passed, 5 deselected, 9 xfailed，退出码 0。
- 未执行：真实模型及公网 nginx、TLS、systemd 验证。
- 环境例外：沙箱内 pytest 无法访问自己创建的临时目录。使用授权执行后通过。

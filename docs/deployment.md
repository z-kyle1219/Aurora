# nginx 子路径部署

Aurora 由 systemd 托管，单 worker 监听 `127.0.0.1:8020`。nginx 通过 HTTPS 提供 `/aurora/`，转发时剥离该前缀。邀请用户注册前，为站点配置浏览器信任的 TLS 证书。

## 准备服务

1. 在服务器检出要发布的 revision，安装 Python 3.14，用 `uv sync --locked --no-dev` 安装依赖。
2. 将可发布的知识索引放在 `data/index`，确保服务账号能够加载 BGE 模型。索引和模型缓存需要单独准备。
3. 在仅部署账号可读的 systemd 环境文件中设置 `DEEPSEEK_API_KEY`。开放传图时同时设置 `VISION_API_KEY`、`VISION_MODEL` 和 `VISION_BASE_URL`。
4. 将 SQLite 数据库放在服务账号可写的持久目录，发布前备份。

systemd 服务配置示例，路径和域名按部署环境替换。

```ini
[Service]
User=aurora
WorkingDirectory=/opt/aurora
EnvironmentFile=/etc/aurora.env
Environment=AURORA_ALLOWED_HOSTS=example.com
ExecStart=/opt/aurora/.venv/bin/python -m aurora.api --port 8020 --root-path /aurora --database /var/lib/aurora/chat.sqlite3
Restart=on-failure
```

在现有 HTTPS 虚拟主机中加入以下配置。保留 `proxy_pass` 尾部的斜杠以剥离前缀，并由 nginx 设置转发协议。

流式答题响应以 `X-Accel-Buffering: no` 关闭 nginx 缓冲。部署后通过实际 HTTPS 地址验证正文增量能在回答结束前到达。

```nginx
location = /aurora {
    return 308 /aurora/;
}

location /aurora/ {
    client_max_body_size 7m;
    proxy_read_timeout 180s;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_pass http://127.0.0.1:8020/;
}
```

## 发布验证

1. 执行 `nginx -t`，重载配置并重启 Aurora 服务。
2. 确认 `/aurora/ready` 返回 200。这会检查索引加载和 DeepSeek 密钥配置。
3. 使用 HTTPS 验证登录、附件上传、重新打开历史原图及追问。检查登录响应设置了 `Secure` Cookie。
4. 重启服务后再次打开历史，确认 SQLite 数据目录可持久化。

收到 `local_access_only` 时，检查请求 Host、`AURORA_ALLOWED_HOSTS` 和反代协议。若原图地址缺少 `/aurora/` 前缀，检查 systemd 是否传入 `--root-path /aurora`。

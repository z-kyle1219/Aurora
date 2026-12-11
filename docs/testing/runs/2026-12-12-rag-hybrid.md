# 混合检索验收

- 判定：离线回归通过。基线为 `d6c3713`，验证包含本次混合检索的工作区改动。
- 命令：`python -m pytest -q -p no:cacheprovider --basetemp <独立临时目录>`。
- 读数：169 passed，5 deselected，9 xfailed。另用本地缓存 BGE 和教材索引调用 `retrieve()`，PN 结形成证据排第 2。
- 未执行：真实聊天 API 和独立题集效果评测。

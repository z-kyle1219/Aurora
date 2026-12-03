# Aurora 聊天 API v1 设计稿

状态：本机聊天、昵称注册和登录已实现。

## 1. 从学生的操作出发

学生点击「新建对话」创建会话，问“反相比例电路的输出怎么算？”，然后在同一会话追问“那把 R1 换成 20k 呢？”。刷新页面、退出后重新登录同一账号或服务重启后，只要会话未删除，用户仍可用原 ID 读取已保存的历史并继续追问。

账号持有会话，会话包含多轮消息。一次发送请求同步完成一轮问答。课件检索、分类和工具计算由 `pipeline.run()` 编排。

## 2. HTTP 接口

业务路由统一使用 `/api/v1`。请求和响应使用 JSON，`204` 响应无正文。

| 方法与路径 | 成功响应 | 用途 |
| --- | --- | --- |
| `POST /api/v1/sessions` | `201`，`{"session_id":"<uuid>"}` | 创建空会话，由服务端生成 ID |
| `GET /api/v1/sessions` | `200`，`{"sessions":[{"session_id":"<uuid>","title":"<主题标题>","pinned":<bool>}]}` | 列出当前用户的会话及其标题，置顶的排在前面 |
| `PATCH /api/v1/sessions/{session_id}` | `200`，`{"session_id":"<uuid>","title":"<标题>","pinned":<bool>}` | 重命名或置顶/取消置顶会话 |
| `POST /api/v1/sessions/{session_id}/messages` | `200`，本轮助教回答 | 提问或追问 |
| `POST /api/v1/sessions/{session_id}/images` | `200`，识别结果与 `image_id` | 保存图片并识别电路图 |
| `GET /api/v1/sessions/{session_id}/images/{image_id}` | `200`，原图字节 | 校验会话归属后返回图片和对应的媒体类型 |
| `GET /api/v1/sessions/{session_id}/messages` | `200`，`{"messages":[...]}` | 按写入顺序读取聊天记录，新会话返回空数组 |
| `DELETE /api/v1/sessions/{session_id}` | `204` | 删除会话和历史 |
| `GET /health` | `200`，`{"status":"ok"}` | 检查服务进程能否响应 |
| `GET /ready` | `200`，`{"status":"ready"}` | 检查本地索引和服务配置的初始化状态 |

发送消息的请求体为 `{"content":"那把 R1 换成 20k 呢？"}`。`content` 必须是字符串且去除首尾空白后非空。校验通过后，原始文本进入 Pipeline 和会话历史。

图片识别请求为 `{"image":"data:image/png;base64,...","content":"可选的学生问题"}`，支持 PNG、JPEG、WebP，解码后最大 5 MB。返回 `image_id`、`text`、`uncertainties` 和表示存在关键歧义的 `requires_confirmation`。有效图片和附言在识别前写入历史，识别完成后追加描述，视觉服务失败时追加失败提示。

确认描述仍使用消息接口，请求体为 `{"image_id":"…","content":"可选的更正"}`。API 组合原问题、识别描述及以学生更正为准的补充文字，再调用 Pipeline。成功时同一事务保存完整问答并标记已确认。已确认或不可用的描述返回 `409`。

模型根据首轮问答生成主题标题，并与历史一同保存。未命名的会话返回 `title: null`，下次成功回答时可再次尝试。列表与发送响应都返回 `title`。命名调用禁用 SDK 重试，超时配置为三秒。

学生也可以手动重命名或置顶会话：`PATCH` 的请求体为 `{"title":"..."}` 或 `{"pinned":true}`，可以只传其中一个字段，也可同时传。标题合并连续空白后截到 60 个字符，空字符串表示清除手动命名，下一次成功回答时会重新生成；已经手动命名的会话不会被模型覆盖。置顶会话写在 `pinned_at` 上，列表按置顶时间倒序排在前面，其余仍按创建时间倒序。

成功响应示例。这里走运放计算分支，检索来源为空。

```json
{
  "role": "assistant",
  "content": "R1 改为 20kΩ 后，反相增益按 -Rf/R1 重新计算。",
  "circuit_type": "opamp",
  "title": "反相放大器增益",
  "retrieval_sources": []
}
```

`circuit_type` 使用现有五类标签 `opamp`、`feedback`、`power`、`concept`、`fallback`。`retrieval_sources` 是从 `hits` 转换的对象数组，每项只含 `source` 和可空的 `heading`。它表示检索命中来源，不能证明回答引用了该片段。内部 `trace`、改写文本、分类理由和相似度不进入公开响应。

普通历史消息包含 `role` 和 `content`。图片消息另含 `kind: "image"`、`image_id` 和同源图片读取路径 `image`。识别描述使用 `kind: "image_description"`，带有相同的 `image_id` 和 `confirmed` 状态。失败消息使用 `kind: "image_error"`。确认产生的用户消息以 `display_content` 记录界面上显示的更正或确认文案。本轮回答的分类和检索来源只在发送响应中提供。

## 3. 状态与写入

- SQLite 的 `sessions` 保存会话元数据并按 `owner_id` 建索引，`messages` 按会话内序号保存消息，`attachments` 保存图片字节、媒体类型和大小。文字提问只查消息数据。删除会话会一并删除消息和附件。
- 首次启动时，应用在一个事务中迁移旧 `sessions.history`，按原顺序生成序号，将 Base64 原图解码成 BLOB，最后移除旧列。新记录的 `created_at` 为 UTC Unix 毫秒，旧记录时间未知时保留为空。升级前应停止旧服务并备份数据库。

- 持久存储保存会话 ID、`owner_id`、有序的聊天消息、主题标题和置顶时间。每次提问时从已保存的文字问答构造独立的 `Session`，交给 `pipeline.run(content, store, session=session)`。Pipeline 成功后，API 将本轮问答作为一个事务保存，提交成功后才返回 `200`。能力边界提示与空索引提示同样成对保存。
- 本机使用 FastAPI 和单 worker Uvicorn。不同会话可同时生成。每个会话内的发送、图片识别和删除互斥。先处理发送时，问答保存后再处理删除。先处理删除时，随后的发送返回 `404`。读取历史和创建新会话可在生成时进行，读取只返回已保存的轮次。
- 显式删除结束聊天会话的生命周期。退出登录只结束访问资格，服务重启后从持久存储读回原会话和历史。
- 启动时加载一个进程内只读 `VectorStore`。索引无法加载时，`/ready` 和发送接口返回 `503`。成功加载但无内容的索引保留现有降级回答。`/ready` 不调用模型探测上游。

## 4. 身份与访问权限

- 命令行启动的服务仅监听本机，并要求登录。注册和登录使用 `POST /api/v1/auth/register` 和 `POST /api/v1/auth/login`，请求 JSON 为 `{"nickname":"…","password":"…"}`，成功设置有效期七天的 HttpOnly Cookie。用 `GET /api/v1/auth/me` 查询昵称，用 `POST /api/v1/auth/logout` 撤销当前登录。
- 服务端使用账号 ID 写入和检查会话的 `owner_id`。应用工厂保留固定开发身份作为测试入口。
- 列表只返回当前用户的会话。读取历史、发送消息和删除会话都按当前身份校验归属。会话 ID 只用于定位记录，所有者由服务端确定。

## 5. 失败响应

错误正文统一为 `{"error":{"code":"session_not_found","message":"会话不存在或已失效"}}`。前端依据 `code` 处理，公开消息不包含堆栈、模型凭据或本机路径。

| 状态码 | `error.code` | 触发条件 |
| --- | --- | --- |
| `422` | `invalid_request` | 请求体缺字段、类型错误或内容为空白 |
| `401` | `authentication_required` | 缺少有效登录态 |
| `401` | `invalid_credentials` | 登录时昵称不存在或密码不匹配，统一提示「昵称或密码错误」 |
| `403` | `local_access_only` | 本机服务收到非回环 Host 或跨源请求 |
| `404` | `session_not_found` | 会话不存在、已删除或属于其他用户 |
| `503` | `service_not_ready` | 索引或必要配置未就绪 |
| `502` | `upstream_error` | 可识别的上游请求或模型响应失败 |
| `500` | `internal_error` | 未预期的服务端错误 |

请求校验失败、服务未就绪、生成失败或保存事务失败时，已保存的历史保持原样。HTTP 响应可能在事务提交后丢失，前端遇到超时应先读取历史，再由用户决定是否重发。首版每次成功提交都会新增一轮，暂不提供重试去重。

## 6. 实施和验收

使用离线测试验证登录、退出、会话归属，以及问答历史的恢复。

定稿后，按 [测试计划](testing/TEST_PLAN.md) 登记稳定 Test ID，再实现离线接口测试。验收至少覆盖以下场景。

- 同一会话连续两轮，第二轮看到第一轮上下文，历史按 `user / assistant` 成对追加。
- 服务重启后，原 ID 可以读历史并继续追问。接入登录后，退出再登录同一账号能从列表找回会话，其他账号不能读、写或删。
- 保存事务失败时不留下半轮消息。
- 不同会话历史隔离。并发发送保持问答成对，发送与删除竞争时已删除的会话不会恢复。
- 非法请求、未知会话、索引未就绪和上游失败返回约定的状态码，失败轮次不写入历史。
- 空索引正常返回可见提示并写回历史。检索结果只公开来源字段，响应不包含内部工具跟踪。

## 7. 前端对接约定

本轮回答下方展示发送响应中的 `retrieval_sources`。刷新后只恢复问答文字。课件原文的定位和读取接口留待后续设计。

当前源码边界见 [代码库概览](codebase-overview.md)。

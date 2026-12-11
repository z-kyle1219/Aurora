# Aurora 代码库现状说明

本文档描述 Aurora 当前代码已经实现的架构、运行链路和工程边界，面向需要阅读、维护或评估本项目的开发者。

结论以 `src/aurora/`、`scripts/`、`pyproject.toml` 和 `data/eval_set.json` 的实际代码与配置为依据。文中使用以下状态标记：

- **已实现**：当前代码中存在完整实现。
- **未实现**：当前仓库没有对应实现。
- **未知**：仅靠静态代码无法确认，需要实际环境或外部服务验证。

本文档是静态分析结果，不代表外部模型调用、索引重建或评测已经在当前环境中执行成功。

核对范围：全文初始静态分析基于 commit `cf01520`（2026-11-18）；业务实现事实已复核至 commit `62e642d`（2026-11-20）。测试当前状态见 `docs/testing/TEST_STATUS.md`，后续文档修订见 Git 历史。

## 1. 项目定位

Aurora 是一个面向《模拟电子技术》课程的命令行智能助教原型。它将用户问题分类后分派到不同处理链路：数值计算题进入 Tool Use，知识问答进入 RAG，超出课程范围的问题进入固定降级回答。

当前核心编排入口是 `aurora.pipeline.run()`。聊天服务使用 FastAPI 和 Uvicorn，根路由提供同源聊天页面。公网入口可通过 [nginx 子路径反代](deployment.md) 提供。账号、登录态和聊天会话保存在 SQLite，HTTP 层按账号隔离会话。完整 Pipeline 也可由 demo 和评测脚本调用。


## 2. 技术栈

| 分类 | 当前实现 |
| --- | --- |
| 语言与构建 | Python `>=3.14`、`uv_build`、`uv.lock` |
| 生成模型 | DeepSeek OpenAI 兼容接口，默认模型 `deepseek-chat` |
| 模型 SDK | `openai` |
| 环境配置 | `python-dotenv` + 环境变量 |
| Embedding | `sentence-transformers` + `BAAI/bge-small-zh-v1.5` |
| 向量计算 | NumPy |
| 向量存储 | 自研内存矩阵，使用 `vectors.npy` 和 `chunks.json` 持久化 |
| Agent 编排 | 项目内同步 Python 函数，没有使用 LangChain 或 LangGraph |
| 评测 | 关键词匹配、LLM-as-judge、多次采样多数投票 |

## 3. 目录结构

```text
aurora/
├── src/aurora/             核心 Python 包（含 py.typed 类型标记）
├── scripts/                建库、演示、交互与评测入口
├── knowledge/              人工整理的公式卡片
│   └── pages/              14 张教材切图（Git 忽略）
├── data/                   评测集和本地生成的向量索引
├── docs/                   架构图与项目说明
├── .env.example            DeepSeek 配置示例
├── .python-version         本地 Python 版本声明
├── pyproject.toml          包元数据、Python 版本和直接依赖
└── uv.lock                 依赖锁文件
```

各目录的实际职责如下：

- `src/aurora/`：包含配置、LLM 调用、Router、RAG、Tool Agent、Session、问题改写和评测裁判。
- `scripts/`：全部可直接执行的入口。项目没有在 `pyproject.toml` 中注册 console script。
- `knowledge/`：`formula_cards.md` 保存 8 张人工公式卡片，建库时与课件 Chunk 混合写入同一个索引；`pages/` 当前保存 14 张教材切图并被 Git 忽略。
- `data/`：`eval_set.json` 保存 12 条评测用例；`data/index/` 是可重建且被 Git 忽略的索引产物。
- `docs/`：不参与运行时调用。
- `../courseware_md/`：位于仓库外部的课件 Markdown 目录，是 `scripts/build_index.py` 的输入依赖。

## 4. 模块地图

### 4.1 编排与模型调用

| 模块 | 主要接口 | 职责 |
| --- | --- | --- |
| `pipeline.py` | `run()` | 统一编排：问题改写、分类、分派、Session 写回和结果汇总 |
| `rewrite.py` | `rewrite_question()` | 在请求预算内使用近期完整问答和关联题面，将追问改写为独立问题 |
| `router.py` | `route()` | 通过强制 function calling 返回问题类型 |
| `agent.py` | `run_agent()` | 执行模型与本地工具之间的多轮调用回环 |
| `rag.py` | `ask_rag()` | 检索、拼接上下文并调用模型生成回答 |
| `companion_v0.py` | `ask()`、`ask_stream()` | 早期直连模型的单轮/流式聊天能力 |
| `config.py` | `get_client()` | 读取 DeepSeek 配置并创建 OpenAI 兼容客户端 |
| `vision.py` | `extract_circuit()` | 在聊天 API 输入边界将图片提取为可检查的文字草稿，不参与 Pipeline 编排 |

### 4.2 知识库与检索

| 模块 | 主要接口 | 职责 |
| --- | --- | --- |
| `chunker.py` | `chunk_text()`、`chunk_file()` | 清洗课件文本并按约 600 个中文字符切块 |
| `card_loader.py` | `load_cards()` | 将 Markdown 公式卡片解析为 `Chunk` |
| `embedder.py` | `encode_passages()`、`encode_query()` | 使用同一 BGE 模型编码文档和查询 |
| `vector_store.py` | `VectorStore` | 保存 Chunk 与向量，通过点积完成 top-k 检索；`add()` 当前没有调用方 |

### 4.3 工具与评测

| 模块 | 主要接口 | 职责 |
| --- | --- | --- |
| `tools.py` | `calculate_expression()`、`execute_tool()` | 使用 AST 白名单计算数学表达式并分派工具 |
| `tools.py` | `validate_opamp_output()` | 检查运放计算结果是否超过电源电压 |
| `session.py` | `Session` | 保存进程内多轮消息历史 |
| `judge.py` | `judge_answer()`、`judge_hallucination()` | 使用结构化 LLM 调用评估答案和幻觉 |

## 5. 完整问题处理链路

完整 Pipeline 的调用关系如下：

```text
demo / eval 脚本
    │
    ▼
pipeline.run(question, store, session)
    │
    ├─ Session.context() 读取历史
    ├─ rewrite_question() 生成 standalone question
    ├─ router.route() 返回主意图、电路类型和可选追问
    │
    ├─ explain / study ─► 直接生成概念解释或学习建议
    ├─ locate ──────────► 根据检索片段核对资料出处
    ├─ analyze 缺条件 ──► 返回具体追问
    ├─ opamp ──────► run_agent() ─► execute_tool() ─► 物理校验 ─► 最终回答
    ├─ feedback ───► ask_rag()，使用决策树提示词
    ├─ power ──────► ask_rag()，使用链式流程提示词
    ├─ concept ────► ask_rag()，使用默认 RAG 提示词
    └─ fallback ───► fallback_answer()，不检索、不调用生成模型
    │
    ├─ Session.add_turn() 写入原始问题和最终回答
    ▼
统一结果 dict
```

### 5.1 输入与上下文

`pipeline.run()` 接收：

- `question: str`：用户本轮原始问题。
- `store: VectorStore | None`：RAG 使用的向量库。
- `top_k: int`：检索返回数量，默认 3。
- `session: Session | None`：可选多轮状态，仅允许关键字传参。

未传 `Session` 时，函数会创建临时 Session。因此默认调用仍是单轮行为。

### 5.2 上下文改写

`rewrite_question()` 在没有历史和关联题面时直接返回原问题。有上下文时，先保留当前问题和关联题面，再从最近一轮起装入最多六轮完整问答，随后调用 DeepSeek 生成 `standalone` 问题。图片追问的 Router 同时收到学生原话、关联题面和改写结果，以原话判断意图。

改写结果只用于 Router 和 RAG 查询，不进入生成侧，也不写入 Session。生成回答仍使用原始问题和真实历史，避免改写过程中发生的数值或条件偏差污染最终答案。

`opamp` 分支同样会执行改写，但 `standalone` 只供 Router 分类；该分支不参与检索，因此这次改写不会被后续查询消费，属于纯额外调用开销。

### 5.3 Router

`route()` 使用 `tool_choice` 强制模型调用 `route_circuit`。一次调用返回主意图
`intent`（`explain`、`locate`、`study`、`analyze` 或 `out_of_scope`）
和电路类型 `circuit_type`。分析题缺关键条件时可附带 `clarification`。
以下电路标签用于题目分析和兼容缺少有效意图的结果：

| 标签 | 处理链路 |
| --- | --- |
| `opamp` | Tool Agent + 运放输出校验 |
| `feedback` | RAG + 负反馈决策树提示词 |
| `power` | RAG + 稳压电源链式流程提示词 |
| `concept` | RAG + 默认学伴提示词 |
| `fallback` | 固定降级回答 |

Router 输出是普通字典：

```python
{
    "circuit_type": "concept",
    "confidence": 0.0,
    "reason": "...",
}
```

模型未返回 tool call、JSON 无法解析或标签不在枚举中时，Router 回退到 `concept`。代码没有根据 `confidence` 设置二次确认或降级阈值。

### 5.4 分支执行与统一收口

Pipeline 优先按意图分派。概念解释和学习指导使用原问题和历史直接答复。
资料定位使用 `ask_rag()`，没有可用索引时说明无法核对。分析题有追问时直接返回，
运放分析走带电压校验的 Agent。负反馈、稳压及差分对等分析题由 Pipeline 调用 `rag.retrieve()` 和 `rag.build_context()`，再把用户原话、历史和资料文本交给 `run_agent()`。负反馈和稳压在通用分析提示词上追加专题规则，差分对等使用通用规则。模型可直接给出定性结论，也可发起计算器调用。无可用索引或命中时仍可解题。该分支可同时返回检索 `hits` 和工具 `trace`。`out_of_scope` 返回固定模板。

通用分析提示词将已知量、输出定义和代入计算放在独立 LaTeX 公式块中，在正文中用行内公式标注变量。聊天页用本地 KaTeX 生成 MathML，并居中显示独立公式。

Router 收到显式但非法的意图时抛出 `RuntimeError`，终止分派。
所有分支在统一收口点检查回答是否为非空文本，通过后调用 `Session.add_turn()` 并返回结果。
结果在有有效意图时附带 `intent`，有具体追问时附带 `clarification`。

```python
{
    "circuit_type": str,
    "confidence": float,
    "reason": str,
    "standalone": str,
    "answer": str,
    "trace": list[dict] | None,
    "hits": list[SearchResult] | None,
}
```

## 6. RAG 实现

### 6.1 离线建库

`scripts/build_index.py` 完成以下步骤：

1. 从仓库上一级的 `courseware_md/*.md` 读取课件。
2. `chunk_file()` 丢弃所有码点大于等于 `U+E000` 的字符，替换表格竖线，并过滤 PPT 占位行。这个范围不仅包含 Unicode 私有区，也会删除落在该码点范围内的全角标点、全角数字和全角运算符。例如 `输出＝１５Ｖ，正常` 会被清洗为 `输出正常`。
3. 只保留含汉字的正文，并按约 600 字封装为 `Chunk`。
4. `load_cards()` 将 `knowledge/formula_cards.md` 中每个二级标题解析成一个额外 Chunk。
5. `encode_passages()` 批量生成归一化向量。
6. `VectorStore.save()` 写入 `data/index/vectors.npy` 和 `chunks.json`。
7. 使用第一块文本进行一次自身检索并打印相似度。脚本不对分数做断言，分数高低也不影响退出码。

当前本地索引包含 24 个 Chunk，但该目录被 Git 忽略，不能视为仓库可交付内容。

### 6.1.1 教材索引（第二条建库链路）

`scripts/ocr_textbook.py` + `scripts/build_textbook_index.py` 生成 `data/index-textbook/`，
与默认索引**并存**：磁盘格式相同，`VectorStore.load()` 通用，`aurora.api` 通过 `--index` 切换。

1. `ocr_textbook.py` 用 pymupdf 渲 300 dpi 灰度页 + tesseract `chi_sim`，逐页写 `data/textbook_ocr/pages/pNNN.txt`，可断点续跑。
2. `textbook_chunker.build_textbook_chunks()` 以 [教材目录及印刷页码](../data/textbook_toc.txt) 为章节依据，
   读取分页文本时应用按印刷页码限定的 OCR 校正规则。按页范围取文、在起止页用标题行裁剪，再按语义单元打包成 `Chunk`；`source` 带教材名与印刷页码，`heading` 带章/节。
3. 区域定位会先跳过页顶 2 行再匹配标题 —— 本书书眉直接印「当前节标题」，与正文标题一字不差。
4. 「习题」区域不做整段入库，只拆单题并保留题面自足的代表题，题面依赖电路图的题排除。
5. `build_textbook_index.py` 把教材块 + 课件块 + 公式卡片一起向量化落盘，并用模型自带 tokenizer 统计块长、`VectorStore.load()` 自检行数。

运行 `uv run scripts/report_textbook_coverage.py`，从构建报告生成本地 `data/index-textbook/COVERAGE.md`。
运行 `uv run python -X utf8 scripts/verify_textbook_index.py`，使用本地 Embedding 检查检索结果。
UTF-8 模式可避免 Windows 的 GBK 输出无法显示部分 OCR 字符。这两个脚本均不调用聊天 API。


### 6.2 在线检索与生成

`ask_rag()` 的数据流为：

```text
standalone query
  → encode_query() 添加 BGE 查询前缀并向量化
  → BGE 向量点积与 BM25 关键词分别召回
  → RRF 融合两路排名，返回前 top-k 个 SearchResult
  → build_context() 拼接来源和正文
  → 原始问题 + 历史 + 检索上下文发送给 DeepSeek
  → 返回 answer 和 hits
```

文档向量和查询向量均做归一化，因此 `VectorStore.search()` 直接使用矩阵点积作为余弦相似度。
BM25 使用片段标题和正文，中文连续文本按相邻双字切分，字母与数字转小写并去掉下划线。关键词倒排索引首次检索时在内存构建，复用现有磁盘索引。两路各取最多 `max(20, top_k)` 个候选，RRF 常数为 60。结果按融合排名返回，`SearchResult.score` 仍表示余弦相似度。

当前 RAG **未实现**以下能力：

- 相似度最低阈值。
- rerank。
- metadata filter。
- 来源权限或可信等级。
- 对知识文本中提示注入内容的隔离。

因此，只要索引非空，系统就会返回 top-k 片段，即使最高分仍然较低。

## 7. Tool Use 与校验回环

### 7.1 工具定义

当前 `TOOLS` 只包含 `calculate_expression`。工具 schema 要求一个字符串参数 `expr`，支持基本四则运算、幂、取模、常量 `pi/e` 和有限的数学函数。

### 7.2 安全执行

`calculate_expression()` 不使用 `eval()`，而是通过 `ast.parse(..., mode="eval")` 解析表达式，再由 `_eval_node()` 递归放行白名单节点。

以下输入会被拒绝：属性访问、下标、列表和字典、任意函数名、变量赋值及其他未显式允许的 AST 节点。

`execute_tool()` 负责名称分派、参数检查和异常转换。`ValueError`、`ZeroDivisionError`、`OverflowError`、`SyntaxError` 与 `TypeError` 都会转成 `计算失败：…` 字符串交还模型处理，不再穿出工具边界：复数结果 → `计算结果不是实数`，`ast.parse()` 语法错误 → `表达式语法错误`，参数个数或类型不匹配（如 `sqrt()` 少传参数）→ `参数不匹配，请检查函数参数个数与类型`。因此工具层的预期错误不会中断 Pipeline（DEF-02，已关闭）。

`_eval_node()` 执行函数调用时只读取 `node.args`。`node.keywords` 非空时显式抛出 `ValueError("不支持关键字参数，请改用位置参数，例如 round(3.14159, 2)")`，不静默丢弃——静默丢弃会让 `round(3.14159, ndigits=2)` 退化成 `round(3.14159)` 并返回 `3`，算出错误数值且无任何提示。工具 schema 的 `description` 同步声明「只支持位置写法」，让模型第一次就传对（DEF-01，已关闭）。

### 7.3 Agent 回环

`run_agent()` 最多执行 5 轮：

1. 发送 `messages` 和工具 schema。
2. 模型返回一个或多个 tool call。
3. 代码解析每个工具参数并执行本地函数。
4. 可选 validator 检查工具结果。
5. 工具结果和校验警告以 `tool` 消息发回模型。
6. 模型继续调用工具，或返回最终文本。

每次工具调用都会记录为 trace：

```python
{
    "tool": "calculate_expression",
    "arguments": {"expr": "..."},
    "result": "5",
    "warning": None,
}
```

### 7.4 运放物理校验

Pipeline 只在 `opamp` 分支为计算器挂载 `validate_opamp_output()`。该函数将工具结果解析为浮点数，检查绝对值是否超过 `SUPPLY_VOLTAGE`，超过时生成饱和与钳位警告。

当前 `SUPPLY_VOLTAGE` 固定为 `15.0`，不会从用户问题中提取实际电源电压。这是当前行为边界，不是动态电路参数。

## 8. Session 与多轮状态

本机聊天 API 通过 `aurora.api` 提供 HTTP 路由、请求校验、鉴权和错误映射。`chat_service.py` 持有进程内会话锁，编排图片识别、调用 Pipeline 和生成标题。它通过 `chat_storage.py` 读取有序文字历史，为每次提问构造临时 `Session`。仓储负责 SQLite 查询与事务，将图片确认、成对问答和标题一起提交。图片字节保存在 `attachments`，由独立接口读取。HTTP 边界和旧库迁移见 [API 设计稿](api-design.md)。

账号、登录凭证、会话、消息和附件用 `deleted_at` 保留已删除记录。账号注销时由数据库在同一事务内标记关联数据，模型调用结束后在写事务内再次检查会话是否仍有效。

Web 的「学习画像」展示账号的目标、知识技能、实验任务和偏好，记录存入 SQLite 的 `learning_records` 表。管理弹窗通过 `POST /api/v1/learning/manage` 查询画像或按用户指令更新记录，请求独立于普通聊天会话。旧版运放状态在启动时迁移为技能记录。普通 Web 聊天在得到有效回答后调用独立的模型请求提取学习记录，限定本轮用户原话为证据，上一问和纠正提示用于消解指代。问答提交成功后，仓储对照提取时的记录版本合并变更，保护期间发生的编辑或删除。提取和学习记录保存失败时保留问答。自动记录的 JSON 载荷可含来源类型、原话和会话 ID。Pipeline 在分流后筛选相关记录，用于生成提示，偏好作为默认值。注销账号时同时清除学习记录。

`Session` 是一个只包含 `history` 的 dataclass：

```python
@dataclass
class Session:
    history: list[dict] = field(default_factory=list)
```

`add_turn()` 按 `user`、`assistant` 顺序成对追加消息；`context()` 原样返回完整历史。长期历史只保存自然语言问答，不保存 Tool Agent 内部的 `tool_calls` 和 `tool` 消息。

当前状态管理具有以下边界：

- 只存在于当前 Python 进程内。
- 没有 session ID 或用户 ID。
- 没有数据库、文件持久化或恢复机制。
- 没有并发控制、锁或跨进程共享。
- 没有过期机制、窗口截断、摘要压缩或 token 预算。
- `context()` 返回内部列表本身，不是副本；调用方可以绕过 `add_turn()` 直接修改状态。

`scripts/demo_multi_turn.py` 使用同一个 Session 连续执行三轮，并通过 `len(session) == 6` 检查问答是否成对写回。这是演示脚本中的运行时断言，不是独立自动化测试。

## 9. 数据结构与接口约定

### 9.1 消息

模型消息遵循 OpenAI 兼容格式：

```python
{"role": "user", "content": "..."}
{"role": "assistant", "content": "..."}
{"role": "system", "content": "..."}
{"role": "tool", "tool_call_id": "...", "content": "..."}
```

约定上，Session 只写入 `user` 和 `assistant` 的纯文本消息；`Session` 本身不校验 `role` 或消息结构。

### 9.2 检索对象

`Chunk` 包含：

- `text: str`：正文。
- `source: str`：来源文件名或公式卡片名称。
- `heading: str`：最近识别到的标题。

`heading` 由“清洗后不超过 30 个字符且首字符为数字”的启发式规则识别，可能把普通短句误判为标题，不可作为可靠定位信息。

`SearchResult` 包含：

- `chunk: Chunk`。
- `score: float`。

`VectorStore` 依靠位置约定关联 `chunks[i]` 与 `vectors[i]`，代码没有额外校验两者数量和维度是否一致。

### 9.3 契约强度

除 `Chunk`、`SearchResult` 和 `Session` 外，Router、Pipeline、trace 和评测结果主要使用普通字典。当前没有 `TypedDict`、Pydantic 模型、运行时 schema 校验或接口版本字段。

## 10. 配置管理

聊天 API 先保存原图与学生附言，再由 `vision.py` 调用 OpenAI 兼容视觉服务。主模型报告关键疑点且配置了 Kimi 时，Kimi 独立读取原图。两份题面在空白归一化后相同且 Kimi 未报告关键疑点时，解除确认。普通发送可自动绑定唯一一张无关键疑点的待处理图片，合成后的文字问答写入 Pipeline 的纯文本 `Session`。视觉识别质量尚无真实图片基线。

`config.py` 在模块导入时执行 `load_dotenv()`，然后读取：

- `DEEPSEEK_API_KEY`：必填。
- `DEEPSEEK_BASE_URL`：默认 `https://api.deepseek.com`。
- `DEEPSEEK_MODEL`：默认 `deepseek-chat`。

图片识别另需 `VISION_API_KEY`、`VISION_MODEL`，可设置 `VISION_BASE_URL` 指向兼容服务。它们在每次识别时读取，缺失时图片识别失败，不影响纯文字提问。

缺少 API key 时，`get_client()` 抛出 `RuntimeError`。`.env` 已加入 `.gitignore`，仓库只保留 `.env.example`。

环境变量值在模块导入时确定，同一进程内后续修改环境变量不会自动刷新这些模块常量。`get_client()` 每次调用都会创建新的 `OpenAI` 实例，并未缓存或复用客户端。

## 11. 异常处理与日志

聊天 API 在工作线程执行同步 Pipeline，并通过有界队列发送 SSE。直答与 RAG 转发模型正文增量，Agent 在工具与校验回环结束后发送完整正文。SQLite 提交成功后发送完成事件。模型截断或流未正常结束时，本轮不写入问答。

当前异常处理是各模块局部处理，没有统一异常层：

- `config.py`：缺少 key 时主动失败。
- `router.py`：无 tool call、JSON 解析失败和非法标签时回退到 `concept`。
- `agent.py`：非法工具 JSON 按空参数执行；截断且无内容时抛出 `RuntimeError("模型输出达到长度限制")`，截断但已有内容时按正常回答返回（已定案为与前者一致抛异常，尚未修复，DEF-08），其他无内容响应抛出 `RuntimeError("模型没有返回有效内容")`；达 `max_rounds` 时记录失败并抛出 `RuntimeError`，本轮不写入会话。
- `tools.py`：将 `ValueError`、`ZeroDivisionError`、`OverflowError`、`SyntaxError` 与 `TypeError` 统一转换为可返回给模型的 `计算失败：…` 字符串；复数结果、关键字参数、超长表达式与超限幂运算均以 `ValueError` 拒绝，`TypeError`（参数不匹配）不会穿出工具边界。
- `rewrite.py`：异常、空结果或超过 500 字时回退原问题；正常结果会剥离首尾空白和引号。
- `rag.py`：空索引时返回提示文本；该用户可见降级回答会由 Pipeline 写入 Session（已定案保留此行为）。
- `judge.py`：结构化参数无法解析时返回默认评测结果。

除问题改写层外，网络异常、鉴权失败、限流、超时、响应结构变化、索引文件缺失和 embedding 模型加载失败通常会直接向上传播。项目没有统一重试、超时、熔断、错误码或用户级错误响应。

`rewrite_question()` 用 `try/except Exception` 兜底，任何异常、空结果或超过 500 字均回退原问题（`rewrite.py:98-119`，commit `cf01520`）。

聊天 API 通过 Uvicorn 输出结构化事件。每个 HTTP 请求生成独立 ID，通过 `X-Request-ID` 返回，并与本次请求中的分支及失败日志关联。Agent 的失败摘要记录原因和轮次，调试级别额外输出失败前的工具 trace。图片识别和文字答题拥有各自的请求 ID。

按 `X-Request-ID` 筛选 `chat_timing` 事件可查看各阶段的 `elapsed_ms` 和 `status`。阶段包括 `rewrite`、`route`、`retrieve`、`model_first_text` 和 `persist_turn`。流式首段从发起生成到收到第一段正文计时，同步生成以收到完整正文为准，工具回环包含此前的模型调用和工具执行。静态答复不产生模型首段事件。

冷启动复现时，重启进程后先问“请在教材里定位 PN 结的形成原理并注明出处”，确认日志分支为 `locate_rag`。保持同一进程，再发一次同类请求。首次构建关键词索引时会出现 `build_keyword_index`，该耗时已包含在 `retrieve` 内。使用两个响应各自的请求 ID 对照日志。

Kimi 复核通过 `kimi_review_skipped`、`kimi_review_started`、`kimi_review_failed` 和 `kimi_review_completed` 记录跳过原因、上游错误类型与 HTTP 状态，以及题面匹配和剩余关键疑点。请求日志不记录密钥、原图或题面。

## 12. 测试与评测现状

仓库已建立 pytest 阶段 0 基础设施、阶段 1 纯逻辑用例、阶段 2 协议失败路径用例、阶段 3 编排/多轮集成用例与阶段 4 离线 E2E：默认离线 marker 过滤、OpenAI 客户端/Socket/BGE 三层防线、严格脚本 Fake、微型合成数据，以及单元、集成、五分支 Pipeline 和三轮 Session 闭环测试。pytest 作为开发依赖安装，版本由 `uv.lock` 锁定；AI Evaluation 只建立了裁判元评估（`EVL-META-001`）的实现，尚未在线执行，其余评估作业未建立；CI 仍未建立。当前判定、例外及证据入口以 `docs/testing/TEST_STATUS.md` 为准。

### 12.1 快速评测

`scripts/eval.py` 遍历 `data/eval_set.json`：

- Router 预测标签与标注字符串相等，视为分类正确。
- 最终回答包含任一期望关键词，视为答案正确。

关键词命中是启发式判断，不能验证完整推理或排除包含关键词的错误答案。

### 12.2 LLM 评测报告

`scripts/eval_report.py` 提供：

- 多次采样。
- 分类结果多数投票。
- LLM-as-judge 的 `correct/partial/wrong` 判分。
- RAG 回答幻觉判断。
- 引用命中率。
- Pipeline 延迟。

引用命中率与幻觉率仅对实际返回检索结果的 RAG 题统计，汇总分母是 RAG 题数，不是全部评测题数。

生成模型与裁判默认复用同一个 DeepSeek 模型，因此评测结论存在同源模型偏差。评测还依赖真实 API、可加载的本地 embedding 模型和已构建索引，结果不具备完全离线和确定性。脚本只将报告打印到终端，当前仓库没有保存历史评测报告产物。

### 12.3 裁判元评估（EVL-META-001）

`src/aurora/judge_meta.py` 与 `scripts/eval_judge_meta.py` 让裁判去判一批带双标标注的样本，衡量的是**裁判本身**而不是助教：

- 数据集 `data/eval/meta/judge_agreement_v1.json`：40 条，`correct/partial/wrong/hallucinated` 各 10 条；当前 `annotation.status` 为 `human_double_annotated`，两位人工标注者的 `judgment` 与 `hallucinated` 标签全部一致，无需仲裁。
- 输出 agreement、Cohen's κ、各类 precision/recall/F1 与混淆矩阵；幻觉二分类单独一套；同源偏差按「裁判模型家族 vs 回答生成模型」分组，单列一致性、宽松度与幻觉漏报率。
- 所有指标都对照 gold：人工双标完成后是人工仲裁结果，草稿状态下是草稿标签，报告会按 `annotation.status` 切换措辞（「裁判 vs 人工 gold」或「裁判 vs 草稿 gold」）。不设任何质量百分比门槛，只出报告与需人工复核的样本清单。
- 在线入口要求显式 `online` + `ai_eval` marker 与进程环境中的 API key，脚本不读取 `.env`；`--validate-only` 可离线校验数据集格式。标注状态不为 `human_double_annotated` 时，在线用例直接失败、脚本默认拒绝执行（`--allow-draft-labels` 仅用于链路验证），报告自身也会标注「不可引用」。统计口径由 `EVL-UNIT-004`~`EVL-UNIT-008` 离线保护。

### 12.4 当前测试结论

测试当前判定与证据入口以 `docs/testing/TEST_STATUS.md` 为准，具体执行读数保留在其指向的 run 中，覆盖缺口见 `docs/testing/TEST_PLAN.md` §10。本文不复述通过数量，避免重复维护。

## 13. 已知技术债务与风险

本节仅记录当前实现事实及其影响，不给出改造方案。

### 13.1 入口与能力不一致

Web 聊天由 `api.py` 经 `chat_service.py` 调用完整 Pipeline。命令行可通过 `demo_router.py` 和 `demo_multi_turn.py` 查看分流与多轮效果，评测入口是 `eval.py` 和 `eval_report.py`。

### 13.2 可选参数与实际前置条件不一致

`pipeline.run()` 将 `store` 标注为 `VectorStore | None`，但 `feedback`、`power` 或 `concept` 分支会把它直接传入 `ask_rag()`。当 `store=None` 且 Router 选择 RAG 分支时，检索会访问 `None.search()` 并失败（已定案为进入 RAG 分支前抛显式 `ValueError`，尚未修复，DEF-05）。

### 13.3 外部调用的可靠性边界

一次多轮 RAG 请求可能依次发生“问题改写、Router、答案生成”三次同步 LLM 调用。代码没有设置显式超时、重试、并发限制或缓存。问题改写失败会回退原问题并继续执行；Router 或答案生成失败仍会中断整次 Pipeline，且本轮不会写入 Session。

### 13.4 状态与上下文增长

Session 保留完整历史。改写、直答、RAG 和 Agent 在组装请求时，从最新轮次向前最多保留 6 个完整问答。当下一对消息放不下时停止。输入预算按序列化后的消息和工具定义估算，默认上限为 48 KiB，生成调用的输出上限为 4096 token。Agent 每次调用时重新计入本轮工具调用和结果。Router 也校验输入预算。关联题面按整份传入，必需内容超过预算时返回 413。

系统提示、本轮原问题、已选课件片段和本轮工具消息完整保留。若这些必需内容已超过预算，模型请求前会抛出异常，聊天 API 返回 HTTP 413，失败轮次不会进入历史。窗口外的旧条件可能无法用于追问。输入估算与模型实际 token 数有差异，API 仍会完整加载已保存的文字历史。

### 13.5 检索质量边界

向量检索没有最低相关性阈值，并且索引规模较小时仍固定返回 top-k。无关问题可能得到相关性较弱的课件片段，最终是否拒答完全依赖提示词和生成模型。

### 13.6 工具资源消耗

AST 白名单阻止了任意 Python 代码执行。`calculate_expression()` 现在会在解析前拒绝超过 300 字符的表达式，`_eval_pow()` 限制指数绝对值不超过 1000，并按「底数位数 × 指数」估算整数幂结果规模（上限约 10 万 bit），超限均转成模型可读的 `计算失败：…`。仍未限制的是单次加减乘除能产生的大数规模、总计算墙钟时间与内存占用。

### 13.7 物理参数固定

运放输出校验使用全局固定值 `SUPPLY_VOLTAGE = 15.0`。即使用户题目提供其他电源电压，validator 仍按 ±15V 判断。

### 13.8 接口缺乏运行时约束

多个跨模块接口使用普通字典和 `None` 约定，字段缺失、类型变化或第三方响应格式变化可能在较深调用层才暴露为异常。

### 13.9 建库可复现性

完整课件位于仓库外部的 `../courseware_md/`，生成索引和 `knowledge/pages/` 教材切图又被 Git 忽略。仅获取当前仓库的开发者无法保证重建出与现有本地索引完全一致的内容，也无法取得当前本地的 14 张教材切图。

### 13.10 评测覆盖与独立性

当前评测集只有 12 题，覆盖五个 Router 类型，但不足以代表边界表达、工具异常、检索噪声、长对话和外部服务故障。使用同一模型生成和裁判也会降低评测独立性。

## 14. 已实现、未实现与未知汇总

### 已实现

- LLM Router 五类分流。
- RAG 离线建库与在线检索生成。
- 单一数学计算工具及 function-calling 回环。
- 运放输出电压校验警告。
- 进程内多轮 Session。
- 本机聊天 HTTP API，支持 SQLite 会话恢复、按账号过滤、跨会话并发和同一会话内的顺序写入。共享的本地 Embedding 模型串行编码。
- 本机聊天前端，支持多轮问答、历史恢复和常用 Markdown 安全渲染。
- 多轮问题改写。
- 固定降级回答。
- 脚本式分类、答案、幻觉、引用和延迟评测。
- 阶段 0/1/2/3/4 离线 pytest 套件（当前判定与证据入口见 `docs/testing/TEST_STATUS.md`）。

### 未实现

- 对外部署的账号服务。
- 完整 Pipeline 的流式输出。
- 跨进程会话并发管理。
- 统一结构化日志、监控和显式调用重试策略。
- 相似度阈值、混合检索和 rerank。
- CI 自动执行与 AI Evaluation 尚未整阶段建立（见 `docs/testing/TEST_STATUS.md`）。
- 通用工具注册、外部工具和并行工具执行。

### 未知

- 当前 `.env` 中的 DeepSeek 配置是否有效。
- 当前 API 账户的可用性、限额和实际响应兼容性。
- 当前机器能否成功加载或重新下载 BGE 模型。
- 现有本地索引是否与当前仓库外课件完全同步。
- 当前评测脚本的实际通过率和性能数据。

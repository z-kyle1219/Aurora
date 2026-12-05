# Aurora ⚡ 电路智能助教

一个面向《模拟电子技术》课程的 **Agent 作品项目**：先判断学生问的是哪类电路，再分派到对应的解题链路——能算的交给工具算，该查的走检索，不会的诚实降级。

> 项目名取自「极光」：太阳的带电粒子流穿越太空，在磁场中化作流光。既是电，也是自然，也寓意「在迷惘中点亮知识」。

**重点不在"能聊天"，而在"解题流水线可被评测"**：每一次分类、每一次工具调用、每一次校验都有记录，能算出准确率。

代码级架构、完整调用链、接口约定、测试现状与已知风险见 [代码库现状说明](docs/codebase-overview.md)。

**文档口径**：代码级复核范围见 [代码库现状说明](docs/codebase-overview.md)；测试当前判定以 [测试状态](docs/testing/TEST_STATUS.md) 为准，执行读数保留在其指向的 run 中。这里不复述通过数量，避免多处维护。

---

## 本机聊天 API

HTTP 层使用 FastAPI 和 Uvicorn。启动后可打开 [本机 Swagger 文档](http://127.0.0.1:8000/docs) 查看接口。

公网部署见 [部署说明](docs/deployment.md)：以子路径 `/aurora/` 挂在既有 nginx 站点上，systemd 托管单进程，
访问来源由 `AURORA_ALLOWED_HOSTS` 显式放行（留空则只允许本机）。

从仓库根目录运行 `uv run python -m aurora.api`，然后打开 [本地聊天页](http://127.0.0.1:8000/)。会话保存在已忽略的 `data/local/chat.sqlite3`。真实提问依赖现有 DeepSeek 配置和 `data/index`，可通过 `GET /ready` 检查启动时的索引及配置状态。路由、请求示例和首版边界见 [API 设计稿](docs/api-design.md)。

聊天页支持上传 PNG、JPEG 或 WebP 电路图（最大 5 MB）。识别完成后可直接输入「继续做这个题」。最近一轮文字问答后有多张待处理图片时，点击目标图片下的「使用这张图」。有关键疑点时，可在输入框补充更正后点击该按钮。原图和识别消息在刷新页面或重启服务后可恢复。图片识别需在 `.env` 配置 `VISION_API_KEY`、`VISION_MODEL` 和视觉服务的 `VISION_BASE_URL`，服务须兼容 OpenAI `image_url` 输入。可选的 `KIMI_API_KEY` 用于复核关键疑点，接口和模型可通过 `KIMI_BASE_URL` 和 `KIMI_VISION_MODEL` 配置。

首次打开聊天页，请用唯一昵称和至少 8 个字符的密码注册。注册后自动进入聊天，再次访问可用同一昵称和密码登录。历史按账号隔离，旧开发身份的历史不会自动迁移。

聊天页的「删除账号」需要重新输入密码。确认后所有设备退出登录，聊天和图片无法再通过该账号访问，SQLite 保留被标记删除的记录。升级已有数据库前，请先停止旧服务并备份。

排查答题失败时，用 `uv run python -m aurora.api --log-level debug` 启动服务。从浏览器网络面板读取失败响应的 `X-Request-ID`，在服务终端查找同一 ID 的日志。默认输出请求和失败摘要，调试级别额外输出失败时的工具参数、结果和校验警告。

## 能力边界

回答生成时可以切换或新建对话，并在其他对话中继续提问。侧栏会标记「回答中」，返回原对话可查看进度和结果。新对话在首次提交文字或图片时创建会话记录。

对晶体管差分对等课程内电路，通用分析可调用计算器代入公式。器件模型、工作区和波形由模型分析。聊天页将 LaTeX 公式排成行内数学符号或居中的独立公式块。消息下方的「复制」可复制提问文字或助教回复的 Markdown 原文。

Aurora 可以直接解释通用概念、提供模电学习建议，也可以查询已建索引的教材或课件出处。
电路分析缺少会影响结论的条件时，会先请你补充题干或连接方式。

Aurora 目前只做模拟电子技术的五个分支，边界写死在这里，超出就降级：

| 类型标签 | 覆盖内容 | 处理方式 |
|---|---|---|
| `opamp` | 集成运放运算电路：比例、求和、积分、微分，求具体输出电压 | function calling 调用计算工具 + 电压合理性校验回环 |
| `feedback` | 负反馈组态判断、深度负反馈 `A_f ≈ 1/F`、反馈对性能的影响 | 解题时检索课件并使用负反馈专题规则，按需调用计算器 |
| `power` | 直流稳压电源：变压器→整流→滤波→稳压 | 解题时检索课件并使用稳压专题规则，按需调用计算器 |
| `concept` | 虚短虚断、电流源、放大器一般概念及无专用类型的电路 | 概念直接解释，分析题检索课件并按需调用计算器 |
| `fallback` | 数字电路、时序逻辑、编程等超纲问题 | 不检索、不硬编，直接说明能力范围 + 给学习路径 |

**能力限制**：图片识别依赖外部视觉模型，模糊连接、极性和数值需要学生核对；尚未对真实电路图片建立质量基线。手写公式 OCR 不单独提供。

---

## 架构

![Aurora 架构：入口与会话层 → 实时问答主链（改写 / Router / 7 条分支 / 收口）→ 能力层 → 旁路与离线依赖](docs/architecture-v3.png)

入口只有一个：`rewrite_question()` 先把追问还原成独立问题，`route_circuit` 一次给出主意图与电路类型，
再按「意图优先」分派——解释/学习建议直答、缺条件先追问、资料定位走检索核对、超纲降级；
`opamp` 走工具 + 电压校验回环，`feedback` / `power` / `concept` 的分析题走「检索 + 工具」的通用分析链路，
概念问答走 RAG + 专题提示词。七条分支在同一个收口点写回 Session 并返回统一结果 dict。

图分四个分区：**①入口与会话层**（聊天页 → 认证与会话所有权 → FastAPI 路由 → SQLite）、**②实时问答主链**（Session → 改写 → Router → 7 条分支 → 收口）、**③能力层**（Agent 回环 / RAG 三步 / 工具与校验）、**④旁路与离线依赖**（图片预处理、离线双索引、评测）。实线为在线调用，虚线为可选旁路或离线依赖。

矢量源文件是 `docs/architecture-v3.svg`（改图直接改它，PNG 由它 2x 渲染）；`docs/architecture-v1.png` 是最早的「五条链路」版本，留作对比。

分层的意义：**能力层只做一件事、能单独测；编排层只做决策。**

| 层 | 模块 | 职责 |
|---|---|---|
| 编排层 | `pipeline.py` | 拿到类型标签后走哪条路、挂哪个校验器 |
| 能力层 | `router.py` | 给问题贴类型标签（LLM 分类） |
| 能力层 | `rag.py` | 检索 → 拼上下文 → 生成 |
| 能力层 | `tools.py` | 计算工具（ast 白名单）+ 物理合理性校验 |
| 能力层 | `agent.py` | function calling 调用回环 |
| 数据层 | `chunker.py` / `card_loader.py` / `embedder.py` / `vector_store.py` | 切块 → 向量化 → 余弦检索 |

---

## 技术栈与关键选型

| 决策 | 选择 | 理由 |
|---|---|---|
| 生成模型 | DeepSeek `deepseek-chat` | OpenAI 兼容接口，换 `base_url` 即可，不绑定 SDK |
| Embedding | `BAAI/bge-small-zh-v1.5`（512 维，本地） | 中文效果好、离线免费、无 API 依赖 |
| 向量检索 | **手写 numpy 余弦**，不用 Chroma / FAISS | 归一化后余弦退化为点积，`30 行代码`能讲清原理；数据量小，性能不是瓶颈 |
| Agent 框架 | **手写 agent loop**，不用 LangChain / LangGraph | 几十行就能跑通回环，先理解本质再谈对比 |
| 安全求值 | `ast` 白名单，拒绝 `eval()` | 模型输出是半可信输入，必须做语法白名单 |
| 环境 | `uv` + Python 3.14 | 依赖锁定（`uv.lock`），环境可复现 |

---

## 目录结构

```
aurora/
├── src/aurora/
│   ├── config.py          # 读 .env → 返回 DeepSeek 客户端
│   ├── companion_v0.py    # W1 学伴 v0：纯提示词对话（含流式版）
│   ├── chunker.py         # 课件 markdown 切块（清乱码 / 认标题 / 600 字封口）
│   ├── card_loader.py     # 公式卡片解析（字段无关，每张卡 = 一个 chunk）
│   ├── embedder.py        # bge 向量化（文档不加前缀 / 查询加 BGE 前缀）
│   ├── vector_store.py    # 手写向量库：add / search / save / load
│   ├── rag.py             # RAG 编排：检索 → 拼上下文 → 生成
│   ├── rewrite.py         # 多轮改写：把「那 R1 换成 20k 呢」还原成独立问题
│   ├── session.py         # 进程内多轮状态（history 成对追加）
│   ├── judge.py           # 评测裁判：答案判分 + 幻觉判断（结构化 LLM 调用）
│   ├── tools.py           # 计算工具 + TOOLS schema + 执行分发 + 运放校验
│   ├── agent.py           # function calling 调用回环 + 校验钩子
│   ├── router.py          # 五类分流（LLM 分类，tool_choice 强制结构化）
│   └── pipeline.py        # 编排层：改写 → Router 分流 → 五条链路分派
├── tests/                 # pytest：unit / integration / e2e / online 四层 + conftest 三层防线
├── docs/                  # 架构图、代码库现状说明、testing/（测试计划·状态·缺陷）
├── scripts/
│   ├── build_index.py     # 离线建库：切块 + 卡片 → 向量化 → 落盘
│   ├── build_textbook_index.py  # 教材版建库：教材 OCR 块 + 课件 + 卡片 → data/index-textbook
│   ├── ocr_textbook.py    # 教材扫描件 OCR 预处理（分页文本，断点续跑）
│   ├── verify_textbook_index.py # 教材索引检索验收（本地 Embedding，不调 API）
│   ├── report_textbook_coverage.py # 生成逐章逐节覆盖清单
│   ├── demo_rag.py        # RAG 问答演示
│   ├── demo_tools.py      # tool use 演示（正常计算 / 超压校验回环）
│   ├── demo_router.py     # Router 演示（五类各一题看分流）
│   ├── demo_multi_turn.py # 多轮演示：同一个 Session 连跑三轮
│   ├── eval.py            # 快速冒烟：分类准确率 + 关键词命中
│   ├── eval_report.py     # 正式评测：多次采样 + LLM-as-judge + 幻觉/引用/延迟
│   └── list_test_ids.py   # 测试台账：比对 TEST_PLAN 的用例 ID 与 tests/ 实现，列出缺口
├── knowledge/
│   ├── formula_cards.md   # 公式卡片（8 张，教材复现）
│   └── pages/             # 教材切页 PNG（体积大，已 gitignore）
├── data/
│   ├── eval_set.json      # 评测集（12 题，覆盖 5 类）
│   ├── textbook_toc.txt   # 教材目录及印刷页码，用于切块与覆盖统计
│   ├── textbook_ocr/      # 教材 OCR 分页文本产物（已 gitignore，可重建）
│   ├── index/             # 默认向量库产物（课件 + 卡片，已 gitignore，可重建）
│   └── index-textbook/    # 教材版向量库产物（教材 + 课件 + 卡片，已 gitignore，可重建）
├── AGENTS.md              # 协作约束与已知边界（改代码前先读）
└── .env.example / pyproject.toml / uv.lock
```

---

## 快速开始

**前置**：Python 3.14+、[uv](https://docs.astral.sh/uv/)、一个 DeepSeek API Key。
课件源文件放在项目**上一级**的 `courseware_md/`（10 个 markdown）。

```bash
cd aurora

# 1. 配置密钥
cp .env.example .env        # Windows: copy .env.example .env
#    编辑 .env，填入 DEEPSEEK_API_KEY

# 2. 安装依赖
uv sync

# 3. 建向量库（首次会下载 bge 模型约 100MB，之后走缓存）
uv run scripts/build_index.py

# 4. 跑演示
uv run scripts/demo_rag.py      # RAG 问答
uv run scripts/demo_tools.py    # 工具调用 + 校验回环
uv run scripts/demo_router.py   # 五类分流（推荐先跑这个，一眼看懂全局）

# 5. 跑离线测试（三级断网防线，不需要 API key、不加载真实模型）
uv run pytest -q

# 6. 跑评测（需要 API key）
uv run scripts/eval.py
```

### 教材索引（可选，另一套向量库）

教材是扫描件，需要先 OCR 再入库；产物与默认索引并存，互不覆盖。

```bash
# 1. 教材 OCR（需要 Tesseract 和 chi_sim 语言包）
uv run scripts/ocr_textbook.py

# 2. 将教材正文、课件和公式卡片写入 data/index-textbook/
uv run scripts/build_textbook_index.py

# 3. 用教材索引启动服务（不传 --index 时使用 data/index）
uv run python -m aurora.api --index data/index-textbook
```

教材原件 `电子技术基础_模拟部分(第六版)_康华光.pdf` 需放在项目上一级，不随仓库分发。
建库与检索检查的实现见[教材索引建库链路](docs/codebase-overview.md#611-教材索引第二条建库链路)。

> 无 VPN 时下载模型可先设 `HF_ENDPOINT=https://hf-mirror.com`。

### 示例输出（开发时的运行记录）

`opamp` 链路的校验回环，输入 `ui = -3V`、增益 `-10`，算出 `30V` 超过 `±15V` 电源：

```
- 调用 calculate_expression({"expr": "-(100/10)*(-3)"}) → 30
  [!] 校验警告: 算出的 30V 已超出运放电源电压 ±15V，说明运放饱和，
      实际输出会被钳位在 +15V。请基于钳位后的值修正结论。
→ 最终结论：uo = +15V（运放已进入饱和区）
```

---

## 评测

`scripts/eval.py` 跑完整流水线（Router → 分派 → 生成），逐题对比标注。

| 指标 | 首版结果 | 判分方式 |
|---|---|---|
| 分类准确率 | 12 / 12 | 类型标签字符串精确对比 |
| 答案正确率 | 12 / 12 | 期望关键词命中（启发式） |

**这两个 100% 需要打折看**：测试集是照着当前能力手写的（12 题、5 类各 2~4 题），答案判分是关键词命中，`"整流"`、`"平滑"` 这类词很容易被顺带命中。它证明的是"链路通了、没跑偏"，**不能**当成泛化能力。

正式评测走 `scripts/eval_report.py`：每题多次采样取多数投票，答案正确率换成 LLM-as-judge 的 `correct/partial/wrong`，另加幻觉率、引用命中率与 Pipeline 延迟。它仍有同源偏差（生成与裁判是同一个模型），但比关键词命中可信。`eval.py` 保留为「30 秒冒烟」。

---

## 设计要点（面试常问的三个问题）

**1. 为什么手写向量检索，不用 Chroma / FAISS？**
向量入库时已 `normalize_embeddings=True`，模长都是 1，余弦相似度退化为点积；一次 `vectors @ query` 就是矩阵乘法（底层 BLAS），30 行代码拿走"检索"这个黑盒。数据量在千级以下时，引入向量数据库只增加依赖，不增加能力。

**2. 为什么计算必须走工具，而不是让模型算？**
LLM 做多位数乘除会出错，而且错误是"看起来合理"的——这是最难排查的一类幻觉。所以提示词里写成铁律：凡涉及算术必须调用工具，工具结果即标准答案，模型不得重算。

**3. 工具算完为什么还要校验？**
工具只保证"算术没错"，不保证"物理上说得通"。运放输出 30V 而电源只有 ±15V，算术正确、结论错误。所以 `agent.py` 预留了 `validators` 钩子：工具返回后先过一遍物理约束，不通过就把警告作为 `tool` 消息回传给模型，让它自己修正结论。**这条回环才是"校验"和"聊天"的区别。**

---

## 已知局限

诚实列出来，也是下一步的待办：

- **测试只盖住了静态逻辑**：阶段 0/1 已落地（pytest 基础设施 + `tools`/`chunker`/`card_loader`/`vector_store`/`session`/`config`）；阶段 2 及之后尚未整阶段建立，Router、Rewrite、Judge、Agent 的畸形响应与失败路径以及 E2E、CI 仍是缺口，部分后续用例提前完成。现状与例外以 `docs/testing/TEST_STATUS.md` 为准。
- **答案判分是两套标准**：`eval.py` 用关键词命中（会误判），`eval_report.py` 用 LLM-as-judge（同源偏差）。都不到「能对外报准数字」的程度。
- **多轮接了但不受控**：`run(question, store, *, session=...)` 已把 history 透传给 `run_agent()` 和 `ask_rag()`，改写层只用最近两轮；但 Session 只在进程内、历史全量进 prompt，没有窗口截断 / 摘要 / token 预算，问深了延迟和费用线性上涨。
- **检索无相似度阈值**：永远返回 top-3，问完全无关的问题也会硬塞片段进来，是幻觉入口。
- **Router 的置信度没用上**：`route()` 返回了 `confidence`，编排层没据此降级或反问澄清。
- **校验器是演示级**：电源电压硬编码 `15V`，没有从题干抽取参数。
- **聊天前端仅供本机使用**：支持多轮问答和历史恢复，登录和多人访问待接入。
- **无日志 / 无成本统计**：`trace` 只在内存里，没落盘，也没统计每次问答的耗时与 token。

---

## 下一阶段设计：从解题流水线到教学闭环（未实现）

现在 Aurora 回答「这题怎么算」；下一阶段要回答「这个学生会什么、为什么不会、下一步怎么教」。
设计稿先落在这里，代码在 `feature/coach-loop` 分支上做，主线保持五条链路可交付。

**思路一句话**：Aurora 不扩成「什么电子问题都能聊」的助手，也不扩多 Agent / 全学科 / 社交人格；
它的深度只加在两处——**教学决策**和**技术正确性**。

### 先改入口：question → Turn

诊断的前提是「看见学生怎么答的」，而 `pipeline.run()` 现在只接收问题、不接收作答：

```
Turn = 提问(ask) | 作答(attempt) | 求提示(hint) | 求全解(solve)
```

`ask` 走现有五条链路不变；`attempt` 才触发诊断。同时 `run()` / `run_agent()` 要接收
`Session`（history + 当前知识点 + 提示层级 + 本轮尝试次数）——`ask_rag` 已支持 history，
接进编排层即可，这一步不做，画像无处落脚。

### 三层数据，只有中间那层是新的

| 层 | 载体 | 回答什么 | 现状 |
|---|---|---|---|
| 状态层 | `episode.jsonl` + 掌握度状态 | 这个学生做过什么 | 待建 |
| 索引层 | `knowledge_map.json`（12~14 行） | 测什么、按什么聚合 | 待建 |
| 内容层 | 8 张公式卡 + 16 块课件 | 讲什么、拿什么当判据 | 已有，本期不加卡 |

索引层不是新卡片，是给代码用的登记表：卡片进向量库喂模型，知识点表**不进**向量库、只当 key。

```json
{ "kp_id": "kp_sum", "name": "求和运算电路", "prereq": ["kp_vs"],
  "evidence": ["公式卡片：求和运算电路（反相加法器）"] }
```

`prereq` 是回退图的边：两次符号错 → 退到 `kp_vs`（虚短虚断），而不是把求和重讲一遍。
现有材料够用（8 张卡对应 8 个点，课件补滤波/稳压/电流源），唯一缺口是**整流**（9.2 缺失，9.1 只有一句作用描述）。

### 掌握状态用四态，不用分数

```
未知 → 未接触 → 听过 → 能模仿 → 能独立
```

每格附 `evidence_count`、`last_seen`、最近错因分布。单一 0~100 分答不了「为什么我是 62 分」，
也给不出下一个教学动作。`未知` 必须是一等状态——第一次见面不能默认「不会」。

### 教学决策：规则表定动作，LLM 只负责措辞

| 条件 | 动作 |
|---|---|
| 未接触 + 提问 | 讲最小例子，可以给答案 |
| 听过 + 作答正确 | 追问变式，不给答案 |
| 能模仿 + 计算/符号错 | 只指出错在哪一步，让他重算 |
| 能独立 + 概念错 | 回退前置知识点，换类比 |
| 连续 2 次同类错 | 降到 L2 提示 + 换表征（公式 → 例题） |
| 一次通过 | 记 evidence，排 3 天后复习 |

好处是可审计（日志写「连续 2 次符号错 → 降到 L2」）、可评测。模型只在最后一步把动作渲染成自然语言，
不参与「教什么」的判断——否则「教学决策」四个字就退化成「让模型扮演老师」。

### 提示阶梯：唯一能证明教学有效的量尺

```
L0 复述题目条件 → L1 只点方法 → L2 给第一步式子 → L3 给完整列式 → L4 全解 + 复盘
```

opamp 链路有唯一正确答案，「降一级提示后学生是否做对」是可量化的教学增益，比任何画像截图都有说服力。

### 校验从「结果体检」升级为「逐错定位」

`validate_opamp_output` 现在只比数值和硬编码 ±15V。教学要回答「错在哪一步」：
题目参数抽取 → 结构化 problem → 正确表达式 → 与学生表达式比对（Rf/R1 反了？符号错？忘了钳位？）。
抽 `verify.py`，判据优先用卡片里的公式做符号比对——**8 张卡从「上下文」升级为「裁判」**，
检索不到才退回 LLM judge；feedback / power 没有数值答案，正好靠这条补上技术正确性。

### 落地顺序（每个都能单独跑、单独讲）

1. history 穿透 + `Session`（解锁后面全部）
2. `knowledge_map.json` 最小版（8 行）+ `eval_set.json` 加 `kp_id`（即题库）
3. `episode.jsonl` 追加写，一行一次作答
4. 掌握度推导（纯规则，可单测，不调 LLM）
5. 决策表 + 提示阶梯——**只在 opamp 一条链路上做透**
6. `verify.py` 覆盖 feedback / power
7. 模拟学生评测：诊断准确率 / 动作合理性 / 学习增益

### 明确不做

- 不扩多 Agent、不全学科、不做社交人格；
- 不做自由闲聊式教学、不做自动出题（固定小题库够用）、不做跨课程迁移；
- 闭环放 `feature/coach-loop` 分支，主线保持客户可交付状态。

### 评测别再踩同一个坑

现有 12/12 是照着自己能力出的题 + 关键词命中，只能证明「链路通」。新评测用剧本化的模拟学生
（故意犯单位看错 / 符号反 / 用错公式 / 正确四类错），离线跑 100 轮，三个指标要能画出曲线——
**闭环不是画出来的，是跑出来的**。

---

## Roadmap

- [x] **W1 学伴 v0**：纯提示词对话，跑通"messages 构造 → 调模型"
- [x] **W2 RAG**：课件切块 → bge 向量化 → numpy 余弦检索 → 引用回答
- [x] **W2 收尾 公式卡片**：教材公式页无法可靠 OCR，改"切页保真图 + 读图转写"成 8 张结构化卡片，与课件块混入同一向量库
- [x] **教材正文索引**：[建库与启动步骤](#教材索引可选另一套向量库)
- [x] **W3 tool use**：`calculate_expression`（ast 白名单）+ function calling 回环 + 运放电压校验回环
- [x] **W3 Router**：LLM 分类五类分流，校验器按类型自动挂载；12 题评测集跑通
- [x] **W4 正式评测**：`eval_report.py` 多次采样取多数 + LLM-as-judge 判分 + 幻觉率 / 引用命中率 / 延迟
- [x] **W4 测试阶段 0/1**：离线 pytest 基础设施（客户端 / Socket / BGE 三层防线）+ 纯逻辑用例
- [ ] **W4 测试阶段 2+**：Router / Rewrite / Judge / Agent 的畸形响应与失败路径；后续编排、E2E 与 CI 接入（部分用例已提前完成，见测试状态）
- [ ] **W4 观测**：混淆矩阵 + 日志落盘（trace / 耗时 / token 成本）
- [ ] **W4 可演示**：Streamlit 界面 + 多轮会话（`Session` 已就绪，差的是界面与持久化）
- [ ] **W4 对比实验**：`feature/langgraph` 分支用 LangGraph 重写同一流程，对比代码量、可调试性与延迟
- [ ] **W5 教学闭环**：提问 → 作答 → 诊断 → 决策 → 提示 → 校验 → 回写画像 → 复习调度（设计见上一节）

---

## 数据来源

- 课件：大连理工大学《模拟电子技术》课程 PPT（10 份），经 markitdown 转为 markdown 作为检索语料。
- 教材：《电子技术基础·模拟部分》（第六版，康华光），扫描件（无文字层）。正文经 OCR 进入 `data/index-textbook`，
  公式与电路图仍以读图转写的公式卡片为准；原件不随仓库分发。

仅供教学与个人学习使用。

# Rin 二代记忆引擎 · 使用说明

从[项目首页](../../README.md)进入，或阅读[设计导读](../../docs/architecture.md)。本页介绍二代引擎接口及 Windows 桌面适配器的接入边界。原文、权限、索引和交付历史保存在本地 SQLite 库。独立示例不经过桌面端。

## 先用临时库走一遍

从仓库根目录运行 `python -B -X utf8 examples/quickstart.py`，或在 `src/` 目录下用 Python 3.11 及以上版本执行下列代码。下面的示例只用标准库，无监听、外部模型、凭据和一代依赖。退出后自动清理临时库。

```python
from contextlib import closing
from tempfile import TemporaryDirectory
from rin2.engine import Engine
from rin2.store import Message

with TemporaryDirectory() as home:
    with closing(Engine(home)) as engine:
        engine.s.configure("A", record=True, recall=True)
        engine.s.configure("B", recall=True)
        ids = engine.append("A", "author", [
            Message(1, "t1", "user", "PINE51 交付 PDF 和 CSV。", "2026-03-01T10:00:00+08:00"),
            Message(2, "t2", "user", "更正，取消 CSV，保留原件。", "2026-03-01T10:01:00+08:00"),
            Message(3, "t2", "final", "只完成 PDF 草稿，尚未验收。", "2026-03-01T10:02:00+08:00"),
        ])
        engine.finish("A", "author")

    with closing(Engine(home)) as engine:
        question = "PINE51 最新要求是什么？"
        first = engine.prompt("A", "reader", "turn1", question)
        assert [p["id"] for p in first["items"]] == ids
        assert not engine.wait("A", "reader")["items"]
        assert not engine.prompt("B", "blocked", "turn1", question)["items"]
        engine.s.share("A", "B", True)
        shared = engine.prompt("B", "shared", "turn1", question)
        assert [p["id"] for p in shared["items"]] == ids
        engine.s.share("A", "B", False)
        assert not engine.compact("B", "shared")["items"]
        for part in first["items"]:
            print(part["position"], part["speaker"], part["text"])
```

预期按顺序显示原计划、取消 CSV 并保留原件的更正、只到草稿且尚未验收的说明。开关和共享结果由断言核实。

## 可信调用方的职责

- 为每个配置单独分配私有目录。直接调用只用一个 `Engine` 管理这份库。多进程走共享服务。项目根目录与会话号须由宿主核实，禁止由模型选窗口。项目、会话和请求标识不可借用其他来源的值。
- `configure` 整体替换四个布尔权限。省略即关闭。`record` 允许新增原文，`recall` 允许召回，`embedding` 允许使用本地向量，`remote` 允许在已审定范围内调用官方模型。记录关闭后旧原文仍在。跨项目共享另用 `share(来源, 接收方, True/False)`，两方均须有召回权限。共享只提供历史证据，不转移执行授权。
- `Message` 的 `pos` 从 1 开始且在来源会话内稳定递增。`phase` 只能为 `user`、`commentary` 或 `final`。时间须带时区，未知可传 `None`。只提交获准、已核对的双方可见文本，不传推理、工具日志、附件或凭据。原文相同位置重复提交会去重，冲突会拒收。原文 ID 和左闭右开的字符范围定位节选。
- `append` 返回后原文已经提交，可立即按字面找回。结束用 `finish`。已提交的原文和已关闭的段分别驱动向量与建图。默认 4,096 字符、空闲 900 秒或结束、成功压缩关段。单条长消息在本地保持完整。非自动模式下超过 8,192 字符的段暂不建图，自动模式对独立长消息使用经检查的节选。服务的 `inspect` 返回 `graph_over_limit` 计数。断网或进程中断后，重启或显式 `recover()` 只补办仍获准的任务。
- `prompt` 的请求号按用户轮次唯一，同一轮重试沿用原号。`mode` 可取 `all`、`local`、`turn`、`off`，分别表示授权范围、本项目、仅当前轮和拒查。末两项均不拉取历史。权限由可信入口明确给出。中文限制语是额外保护，不能保证识别所有表达。
- `wait` 每轮一次，优先取未展示的相关片段。缺失、超时或不可用时保留不确定性。短答结束不会追发。单次最多 5 条、4,800 个 UTF-8 字节，整轮最多 7,200 字节，包含证据头和缺口提示。预算不足时核对 `status` 和 `more`。此预算计量 `render` 生成的历史上下文，MCP 协议及工具状态另计。
- 自动模式下，本地 BGE-M3 在原文之后为已就绪的 5W1H + Extra 线索补建向量，不重跑旧图。检索时共用一个查询向量。先保留字面和原文向量合并后的顺序，最多 12 个候选，剩余位置按线索相似度补入去重后的原文。线索独立过相同的相似度门槛，同一原文只取最高分，线索文字不进入交付内容。
- 交付历史初始为 `unknown`。仅有独立送达或失败依据才用 `delivery.acknowledge` 确认。采用情况由独立评测核实。压缩只重置当前会话的展示记录。删除由来源项目的可信管理端调用 `engine.s.delete(project, mid)`，会同步去掉引用并拒绝原位置重放。示例无需执行删除。

## 日常检索采样

自动服务把新增观测写入本机二代库的 `recall_samples` 表。沿用现有入口和模型调用，不扫描旧会话，不另存提问、原文、线索文字、向量或模型答复。采样本身不外发。服务目录下的 `no-sampling` 空文件可单独停采，移除后从新提问恢复。原有归档、召回和权限开关保持独立。

- `origin` 关联已归档提问的消息编号，建图事件关联参与建图的末条原文。自动入口通常先检索后归档，每轮最多暂存 128 个事件。只有会话、轮次和提问正文匹配且权限仍有效才落盘。拒查、受限或未确认的提问不留检索样本。确认前服务退出可能丢失该轮样本。删除原文时同时清理以它为来源或引用它的采样事件。
- `stamp` 为观测时间，`data` 为版本化 JSON。`rank` 按顺序记字面、原文向量和线索向量各自返回的候选编号、分数、筛选结果、最终顺序、线索补位及耗时。保留迟到结果，未进入各路返回列表的原文没有逐条淘汰记录。
- `batch` 记入口、状态、字节、预算、选取结果及节选区间。空工具回调跳过。按批号关联 `history` 核对提交状态，按编号关联 `messages.stamp` 可计算记忆年龄和重复频率。疑似纠正也覆盖委婉质疑，例如「我不记得自己说过要导出 CSV」。这个标记只供抽查，不会改变检索结果，也不能据此判定回答质量。一次提交也不能证明模型收到了或采用了该条记忆。
- `graph`、`hop` 记录建图和分跳实际调用，`tokens` 为接口返回的输入、输出用量，缺失时为 `null`。`publish` 和 `walk` 记录发布和整次探索结果。按来源和 `run` 关联不同步骤。未计 Codex 订阅用量。采样写入失败时保留原有检索流程，`inspect` 的 `sampling_errors` 显示本次进程的累计异常数。
- 新的 `graph` 样本用 `failure_reason` 记录固定的失败原因，如 `invalid cue length`、`duplicate or empty normalized cue` 或 `unsafe index field`。未知异常只记类别，提交成功记 `null`。旧样本缺少此字段时原因未知。重试另记一条，不覆盖首次失败。输入超长在调用前被拦截时，`attempted` 为 `false`，用量为空。

<a id="desktop"></a>

## Codex 接入边界

**独立引擎、离线示例都可以跳过本节。** 这里提供 Windows 桌面适配器的参考源码。仓库没有自动安装器、工作区信任记录或可直接套用的钩子配置。先阅读[数据边界](../../docs/privacy.md)。

### 自动接入前要确认什么

1. **基础工作区和一代档案必须匹配。** 设 W 为宿主传入并登记的工作区根目录。[绑定代码](binding.py)会读写 W 下已有的 `archive/rin.sqlite`，用它同步暂停状态和整轮跳过标记。缺库时绑定会失败。这里只共享控制状态，不会借此召回一代原文。
2. **留意副本的目录布局。** [一代命令行](../rin.py)默认使用 `src/archive/`，[一代 Stop 钩子](../rawlog.py)也以 `src/` 为项目根。如果 W 是仓库顶层，`W/archive/` 和 `W/src/archive/` 是两个位置。仅修改 CLI 的 `--home` 无法改变钩子对根目录的核验。验证两代联动时，可在隔离副本中把 `src/` 作为 W，在其中用[一代导入流程](../../docs/legacy.md)和合成材料初始化 `W/archive/`，所有入口使用同一个 W。其他目录布局需要先适配路径并复核暂停和跳过行为。
3. **二代配置放在工作区外。** `service.initialize` 只建立基础配置与权限。自动接入还要由可信宿主配置 `automatic`、`codex_home`、项目根映射、可见消息来源、钩子与 MCP 工具。应核对工作目录、线程、轮次及日志头是否一致。示例只需合成数据和临时库。
4. **先做隔离验证。** 在仓库根目录运行 `python -B -X utf8 -m unittest tests.integration.test_chat_scope`。该测试用临时库和模拟模型，部分用例还替换了一代控制接口，不能据此断定桌面端已经安装。接入后用合成消息另测正常记录、拒记整轮、下一轮恢复、暂停与恢复。核对两代档案及外发候选，确认后再考虑真实资料。

<a id="rin-roots"></a>

### 可选的 Rin 目录授权

[目录适配器](roots.py)供 Windows 桌面宿主使用，默认关闭。假设同一台电脑上有以下目录。

```text
Rin/
  Reports/
    drafts/
  Charts/
Rin-Memory/
```

首次从 `Reports` 提问时，本机窗口询问是否接入整个 `Rin`。确认后，从下一次提问起记录合格原文，授权前的会话内容不会补录。`drafts` 属于 `Reports`，`Charts` 有自己的项目身份。两个项目和以后新增的子项目都能与基础项目 A 及其他获准目录双向共享可召回的原文。各会话的候选、等待和离线状态分开维护。新项目的暂停记录状态保存在二代库内，同项目共享。

程序按本机真实路径查找最外层完整名为 `Rin` 的目录，忽略大小写。`Rin-Memory` 不匹配。不同位置的同名目录分别确认。选择“不接入”会记住拒绝，关窗则留待下次确认。DeepSeek 外发默认关闭，勾选后仍要逐条检查来源和权限。

**接入条件**　只在可信个人目录中使用。先按上节准备自动适配器，使用单一基础项目 `A` 和工作区外的私有服务目录 `home`。在服务停止时，用 `roots.setup(home)` 初始化目录授权表，再在服务配置中启用 `rin_roots` 和 `automatic`。宿主需要 Python 的 Tk 支持，并应在用户级注册一套钩子和 MCP，避免和项目级入口重复。源码副本不代改宿主配置。

**撤销**　可信管理程序可以对已存在的根目录调用以下接口。撤销保留本地原文，不会收回之前已展示的内容。需要重新询问时将 `"deny"` 换成 `"ask"`，再次接入仍须由用户确认。

```python
from rin2 import roots

root, project = roots.locate(workspace)  # workspace 为已核实的本机绝对目录
roots.decide(home, roots.identity(root), "deny")
```

在仓库根目录运行 `python -B -X utf8 -m unittest tests.integration.test_roots`，可用合成目录验证批准前隔离、并发接入、跨项目召回与撤销。测试替代了传输和人工选择，不会弹出真实授权窗口。

### 宿主事件与调用方式

| 宿主入口 | 本地动作 |
|---|---|
| `UserPromptSubmit` | 校验工作区、会话和来源。若单独获准记录则先提交可确认的原文，再自动召回。 |
| `PostToolUse` | 通过常连 MCP 的 `pull_if_ready` 检查增量。只传会话号与工具名，跳过两个记忆工具自身。 |
| `wait_for_memory()` | 无参数。适配器核验 MCP 的线程元数据，证据不足时主动等一次，默认上限 20 秒。 |
| `SessionStart` 的 `compact` | 成功压缩后按当前有效候选恢复原文。行动前仍须核对最新文件状态。 |
| `Stop`、`Interrupt`、`SessionEnd` | 在获准线程补交可见消息，标中断缺口、取消当前追查或结束分段。 |

1. [共享服务](service.py)用 `initialize` 在项目之外创建专用目录和明确的项目授权。首次有效请求按需启动，只绑定 `127.0.0.1` 临时端口。配置目录含本地连接凭据及原文库，须限制为当前用户可访问。此原型不提供数据库加密或同一系统用户内的进程隔离。
2. [适配器](adapter.py)通过绝对路径执行 `python -I -B -X utf8 <host.py> hook <私有目录>` 或将 `hook` 换成 `mcp`。列工具不启动服务。测试进程由实验脚本关闭。空闲策略建议首次使用后常驻，显存优先时可配置 `idle` 秒。仅对专用 Ollama 使用 `manage_model=True`，关闭时会请求卸载模型。
3. 正式配置由 [binding](binding.py) 校验用户提交事件、当前根、线程和精确来源，从可核实的当前位置开始。仅有宿主已完成的可见消息才提交入库，中断前未落盘的片段可能缺失。引擎不自行查找会话文件。暂停跨重启保留，恢复后按新边界记录。隔离实验可用 [permit](capture.py) 手动绑定。
   本地内容逐条检查。普通过滤只在原位置留缺口，同轮后续可见消息继续检查，重复回调不补录。可以保存对隐私风险、过滤规则等的讨论。明确拒记、暂停及含凭据或无法核实为纯文本的用户输入仍按原有范围保护。
   用户输入获准外发后，每条助手回复独立检查。单条回复未入库或仅留本地，不影响后续回复。用户输入未获准时，同轮回复仍不得自动外发。
   外发检查允许“隐私保护”“邮箱过滤规则”“示例邮箱仍被过滤”等明确用语。仅助手解释“用户拒绝外发时，整轮禁止外发”这类条件句时，才跳过该句的指令匹配。仍检查全文中的联系方式、凭据及其他限制。同一条消息混有受限内容时整条不发，单说“这段有隐私风险”也只留本地。
4. 本地语义检索使用专用 Ollama 的 `bge-m3:latest`。可选 NumPy 加速较大库。外部模型只使用 [DeepSeek 官方直连实现](deepseek.py)和当前用户 Windows 凭据管理器的 `Rin2/DeepSeek`。
   `deepseek-flash` 建图使用 low 思考，输出上限 16384 token，默认网络超时 120 秒，含推理字段的完整响应上限 256 KiB。图数据本身仍按 64 KiB 和原有结构规则校验。多跳选路关闭思考，输出上限 2048 token，默认网络超时 15 秒，响应上限 64 KiB。
5. 正式配置启用 [approval](approval.py)。项目授权范围内允许普通对话、反馈和项目用语。已完成的用户消息须与提交时摘要匹配。可见中间回复和最终回复须通过同轮用户授权和自身检查。建图和选路分别绑定来源、用途和授权版本，当前问题与补查的上一轮用户问题分别检查。自动路径检查全文后，每条超过 768 字符的消息只交付首尾节选并标明省略，超长单条也能按节选建图。模型只交索引或动作和 ID，本地核权取原文。不会追溯批准旧消息。
   只向获准的官方接口提交。离线、拒查、禁发、附件、凭据、工具输出、可疑私人信息和无法可靠分离的混合内容按整条跳过。文本规则可能误判或漏判，不能保证识别所有自然语言。明确要求仅本地时请在当轮说明。旧实验配置可用 `reviewed_queries`，可信直调仍须显式授权。
6. 一代选段工具未随本副本提供。二代不发现、不迁移日常档案。二代库结构版本为 3，旧实验库 1、2 只能迁移最近一次已知请求号。

## 复核

运行方法见[验证与实验](../../docs/evaluation.md)。

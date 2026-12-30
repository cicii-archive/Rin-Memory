# 第一代本地档案工具

[首页](../README.md) / 第一代　·　[第二代引擎](../src/rin2/README.md)

第一代 Rin Archive Lite 通过命令行读写选定资料，并提供日记、约定、工作交接和原文核对。第二代使用独立的库。单独体验第二代不需要先导入第一代数据。

## 用一份合成摘录试读

在仓库外新建一个空目录作为实验目录，准备 UTF-8 文本 `sample.txt`。

```text
M01 · 用户：本次交付 PDF 和 CSV。
M02 · Rin：已记录两种格式。
M03 · 用户：更正，只交 PDF。
```

下面用 PowerShell 从仓库根目录运行。将 `$folder` 设为放置摘录的实验目录。`--home` 放在子命令前，避免使用源码旁边的默认档案目录。

```powershell
$folder = Read-Host '请输入实验目录的完整路径'
$store = Join-Path $folder 'demo-store'
python -B -X utf8 src/rin.py --home $store import A01 (Join-Path $folder 'sample.txt') --title '交付变更'
python -B -X utf8 src/rin.py --home $store search '更正' --kind message --context
python -B -X utf8 src/rin.py --home $store read A01 M03
```

最后一条命令应返回只交 PDF 的更正。命令清单见 `python -B -X utf8 src/rin.py --help`。副本中的第一代示例发言人统一为「用户」和「Rin」。请勿直接将个人版本的旧库与这份副本混用。

## 常用入口

| 目的 | 命令 | 说明 |
| --- | --- | --- |
| 手动定位证据 | `search`、`read` | 用来源和消息编号回查原话 |
| 标注与核对约定 | `mark`、`resolve` | 人工核实生效时间、关联和撤销关系 |
| 记录与续接工作 | `handoff`、`resume` | 同主题交接可用 `--reply-to` 接续上一条 |
| 原文与日记 | `raw`、`remember`、`note` | 区分逐字材料与主观感想 |
| 拷贝与恢复 | `backup`、`restore`、`export` | 导出内容也含私有信息，保存在仓库外 |

## 标准输入示例

以下各行分别是 `handoff`、`remember` 和 `mark` 的合成 JSON 格式。使用前先核对命令帮助、目标库和出处。写入命令需要在已有库上运行。

```json
{"privacy":"ordinary","origin":"Work","topic":"样例交付","result":"只生成 PDF 草稿","evidence":"未做最终校验","next":"核对页码"}
```

```json
{"privacy":"ordinary","date":null,"title":"一次更正","body":"保留原始要求可以追溯变更。","messages":[["用户","更正，只交 PDF。"]]}
```

```json
{"topic":"交付格式","kind":"set","source":"message/A01/M03","event":"2026-01-01","effective":"2026-01-01","parents":[],"privacy":"ordinary"}
```

工作区接入时建议只启用一条日常主动召回路径。第一代可以保留手动回查和独立归档，避免同一段原文重复送入上下文。

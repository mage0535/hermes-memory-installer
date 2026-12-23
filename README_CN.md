<div align="center">

# Memory Sidecar v4.0.0

v4.0.0 正式推出 **双模架构（`hermes_memory/` 标准 Python 包）**：
- **Lite 零依赖极简模式（30 秒开箱）**：单文件 SQLite + **CJK 2-gram FTS5** + **双时态知识更新（`valid_from` / `valid_to` / `superseded_by`）** + **程序性技能记忆（`memory_procedure`）** + **睡眠期离线整合（Sleep-Time Compute）** + **stdio / Streamable HTTP 双协议 MCP Server**，无需 PostgreSQL 或 Docker。
- **Pro 生产集群模式**：无缝扩展至 **PostgreSQL 16–18 + Hindsight 1.4+ + GBrain 0.60+ + KMM**，面向 **Hermes + OpenMausBot + OpenClaw + Claude Code + Cursor** 多智能体协同。

**面向 Hermes、OpenMausBot、OpenClaw、Claude Code、Codex、Cursor 的可发布外挂记忆体。**

[![Version](https://img.shields.io/badge/version-4.0.0-blue?style=flat-square)](https://github.com/mage0535/hermes-memory-installer/releases/tag/v4.0.0)
[![Stars](https://img.shields.io/github/stars/mage0535/hermes-memory-installer?style=flat-square&logo=github&label=stars)](https://github.com/mage0535/hermes-memory-installer/stargazers)
[![Python](https://img.shields.io/badge/python-3.9+-blue?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)

[**English**](README.md) | [**架构说明**](ARCHITECTURE_CN.md)

</div>

## 这是什么

Memory Sidecar 是一个运行在智能体旁边的外置记忆系统。它不修改智能体核心代码，而是读取智能体的数据目录，归档会话、沉淀长期知识，并在后续任务中把相关记忆重新注入上下文。

`v3.5.2` 是当前公开版的稳定性、记忆质量评估与可观测性增强版本，重点解决：

- 多智能体安装路径统一由 `AGENT_HOME` 驱动
- 会话、Hindsight、gbrain、知识笔记的分层召回
- 公开仓库去除服务器路径、密钥和真实业务数据
- 运行健康检查、告警队列、webhook 转发和 dashboard 可视化
- 安装器保留 Embedding 模型选择：默认模型、常用模型、自定义模型

## 开发原因

很多智能体的记忆能力依赖当前会话窗口或单个本地文件，长期使用后会出现三个问题：

- 重要上下文随着会话结束而丢失。
- 项目文档、历史决策、知识库与当前任务召回脱节。
- 记忆管线故障时缺少健康检查、告警和回归验证。

Memory Sidecar 的目标是把记忆能力从智能体主进程中解耦出来，形成一个可以安装、验证、监控、迁移的外置记忆层。

## 设计思路

项目采用 sidecar 架构：智能体继续使用自己的运行目录，Memory Sidecar 只读取必要数据并写入独立索引和上下文产物。

核心设计原则：

- 不侵入智能体核心代码。
- 通过稳定数据边界适配多种智能体。
- 使用热层、温层、冷层、知识层联合召回。
- 把运行健康状态输出为机器可读指标。
- 公开仓库只保留可复用逻辑，不包含任何私有部署数据。

## 实现目标

- 归档会话到可检索的长期存储。
- 从 Hindsight、gbrain、FTS5 和知识笔记中融合召回。
- 自动运行维护、压缩、孤页修复、健康检查和验收检查。
- 对 action-needed 状态生成本地队列并可转发到外部通知系统。
- 通过静态 dashboard 和 token-gated dashboard server 查看运行状态。
- 支持多 profile 隔离测试，降低多智能体共用主机时的串写风险。

## 依赖要求

- Python `3.9+`（已验证至 `3.14`）
- PostgreSQL `16+`（已验证至 PostgreSQL `18`）与 `pgvector`
- [Hindsight](https://github.com/hindsightai/hindsight)（支持 `HINDSIGHT_URL`，默认 `http://localhost:8890`）
- [gbrain](https://github.com/garrytan/gbrain)（支持 `GBRAIN_URL`，默认 `http://localhost:8787`）
- 一个包含 `state.db` 和会话文件的智能体数据目录

适配目标包括：

- Hermes Agent
- OpenMausBot（多机器人 Markdown 工作区 + `mcpServers` 原生接入）
- Claude Code
- Codex / Codex 风格本地智能体
- Cursor 风格共享数据目录

## 原生 MCP Server（即插即用）

`scripts/memory_sidecar_mcp.py` 是零外部依赖的 JSON-RPC 2.0 stdio MCP 服务，提供 5 个统一记忆工具：

- `memory_recall(query, scope, bot_id?, budget, limit)`：并发融合召回 Hindsight 1.4+（结合 `scores`/`proof_count`）、CJK 2-gram FTS5 与内存倒排 KMM 笔记，自动跨层 RRF 去重融合
- `memory_remember(fact, source, bot_id?, tags?)`：经密钥安全门禁校验后写入共享温层（确定性 SHA-256 幂等 ID）
- `memory_entity(name)`：联合 gbrain 0.60+、Hindsight 与本地 FTS5 返回结构化实体卡片
- `memory_forget(memory_id, reason)`：可审计软遗忘（tombstone 过滤）
- `memory_health()`：并发探测 Hindsight、gbrain、Embedding 服务与同步新鲜度

在任意支持 MCP 的客户端（OpenMausBot / Claude Code / Cursor / Hermes）配置中直接挂载：

```json
{
  "mcpServers": {
    "memory-sidecar": {
      "command": "python3",
      "args": ["/path/to/hermes-memory-installer/scripts/memory_sidecar_mcp.py"]
    }
  }
}
```

## OpenMausBot 多机器人增量同步

`scripts/openmausbot_memory_sync.py` 以只读方式扫描各机器人 `workspaces/<uuid>/memory/` 专题笔记与按日日志：

- O(1) `(mtime_ns, size)` stat 快路径跳过未修改文件，文件删改时自动回收孤儿块
- 三重安全门禁：高敏文件名黑名单、段落级密钥正则拦截、`<!-- memory-sidecar-recall -->` 防回声循环去重
- 自动冷温分层（专题笔记与 3 天内日志进共享 Hindsight 温层 + CJK FTS5；超过 3 天历史日志归入冷层）

## Hermes + OpenMausBot 组合部署

一条命令为两个 agent 安装同一套共享记忆：**一个启动器、一个 Lite 库**（Pro 模式下是**同一个 Hindsight bank**）。Hermes 会话里记住的事实，OpenMausBot 的机器人也能召回，反之亦然。

```bash
sudo python3 -m hermes_memory.deploy --dry-run                       # 检测 + 预览，不做任何修改
sudo python3 -m hermes_memory.deploy                                 # 确认后执行（Lite 模式）
sudo python3 -m hermes_memory.deploy --hindsight-url http://127.0.0.1:8890 --bank hermes   # Pro：共享 Hindsight bank
sudo python3 -m hermes_memory.deploy --rollback latest               # 恢复配置、移除定时任务（数据保留）
```

它会自动检测 Hermes（`config.yaml`）和 OpenMausBot（从 systemd 单元解析数据目录、运行用户与组），安装到 `/opt/hermes-memory-sidecar`，并创建 setgid 且组可写的共享数据目录，让两个服务用户都能写入。同一个启动器会分别注册到 OpenMausBot 的 `config.json`（`mcpServers`）和 Hermes 的 `config.yaml`（`mcp_servers`，以托管块插入，保留原有注释），然后安装同步与夜间整理定时任务，最后分别以 root 和 OpenMausBot 服务用户身份验证 MCP `tools/list`。如果已存在非本工具管理的 `memory-sidecar` 条目，会报告为冲突，且不执行任何修改。部署后请重启 OpenMausBot 以加载新服务。

## 快速安装

```bash
git clone https://github.com/mage0535/hermes-memory-installer.git
cd hermes-memory-installer

export AGENT_HOME="$HOME/.hermes"
./install.sh
```

非交互安装：

```bash
./install.sh --noninteractive --agent-home "$HOME/.my-agent"
```

安装后建议执行：

```bash
python3 "$AGENT_HOME/scripts/session_to_gbrain.py" --resume
python3 "$AGENT_HOME/scripts/memory_maintenance_cycle.py"
python3 "$AGENT_HOME/scripts/sidecar_acceptance_check.py"
```

## 安装模式

安装器支持三种依赖辅助模式：

- `--install-mode 3`：默认模式，优先尝试自动依赖引导。
- `--install-mode 2`：半自动模式，输出推荐命令并引导用户逐步完成。
- `--install-mode 1`：仅检测模式，不修改系统。

安装器支持中英文输出：

```bash
./install.sh --lang zh
./install.sh --lang en
```

## Embedding 模型选择

Embedding 用于语义召回：它把文本转换成向量，让“意思相近但文字不同”的内容也能被召回。没有 Embedding 时，系统仍可使用 FTS5、Hindsight、gbrain 关键词和知识笔记索引；启用 Embedding 后，跨语言和语义相似召回质量通常更好。

安装器会记录所选模型，但 Embedding 服务本身需要单独部署。

默认推荐模型：

- `intfloat/multilingual-e5-small`：默认推荐，体积适中，适合中英文混合和多语言项目。

常用内置模型：

- `BAAI/bge-small-zh-v1.5`：中文优先，轻量，适合内存较小环境。
- `paraphrase-multilingual-MiniLM-L12-v2`：成熟 sentence-transformers 生态，多语言覆盖好。
- `Alibaba-NLP/gte-multilingual-base`：质量更高，内存需求也更高。
- `sentence-transformers/LaBSE`：跨语言对齐较强，适合中文查询英文资料。
- `BAAI/bge-m3`：召回能力强，但模型较大，需要更多内存和磁盘。

也可以通过 `--embedding` 直接指定模型，或在交互安装时输入自定义模型 ID。

## 已安装脚本

公开安装器会部署 28 个运行、支持和可观测性脚本到 `$AGENT_HOME/scripts/`。

主要入口：

- `session_to_gbrain.py`
- `memory_governance_rebuild.py`
- `memory_guardian.py`
- `memory_family_registry.py`
- `tiered_context_injector.py`
- `memory_maintenance_cycle.py`
- `sidecar_acceptance_check.py`
- `archive_sessions.py`
- `auto_session_summary.py`
- `gbrain_deorphan_index.py`
- `memory_observability_report.py`
- `memory_storage_cross_check.py`
- `runtime_drift_check.py`
- `gbrain_stale_maintenance.py`
- `alert_queue.py`
- `alert_webhook_receiver.py`
- `metrics_dashboard.py`
- `metrics_dashboard_server.py`
- `openmetrics_exporter.py`
- `slo_rollup.py`
- `profile_isolation_soak.py`
- `synthetic_recall_benchmark.py`
- `hindsight_security_audit.py`

支持模块：

- `state_db_schema.py`
- `knowledge_notes.py`
- `recall_samples.py`
- `langsmith_monitor.py`
- `langsmith_task_wrapper.py`
- `langsmith_trend_report.py`

## 外部通知

`alert_queue.py` 会把健康检查结果标准化为本地告警队列。`alert_webhook_receiver.py` 提供真实 webhook 入口，并支持通过私有环境变量转发到外部系统。

告警文本支持语言自适应：

- 优先读取 `payload.lang` / `payload.preferred_lang` / `payload.user_lang`
- Telegram 场景下，bot 已学习到的 `chat_id -> lang` 会优先于默认语言
- 如果 payload 没指定，则回退到 `MEMORY_ALERT_LANG`、`MEMORY_UI_LANG` 或系统 locale
- 当前默认支持 `zh` 和 `en`

Telegram 说明：

- 只有在用户至少给 bot 发过一条消息后，Telegram 才会在更新里提供该用户的 `language_code`
- `telegram_language_sync.py` 会读取这些更新，缓存 `chat_id -> lang`，之后告警推送会自动复用这个语言
- 多接收人配置可参考 `config/alert_recipients.example.json`，生产实际文件放在 `$AGENT_HOME/private/alert-recipients.json`

公开仓库不会硬编码任何第三方 webhook 地址或 token。生产环境可在私有文件中配置：

```bash
MEMORY_ALERT_FORWARD_URL="https://example.com/webhook"
MEMORY_ALERT_FORWARD_KIND="telegram"   # generic/slack/feishu/lark/dingtalk/telegram
MEMORY_ALERT_QUEUE_MAX_LINES="5000"
```

Telegram 还需要：

```bash
MEMORY_ALERT_TELEGRAM_CHAT_ID="..."
```

## Dashboard

新增增强能力：

- `alert_webhook_receiver.py` 支持 dead-letter 重放，用于外部通知系统短暂故障后的补发。
- `metrics_dashboard_server.py` 支持 token-gated HTML、`/api/status` JSON 和 `/metrics` OpenMetrics。
- `slo_rollup.py` 汇总接受率、告警队列增长、dead-letter 重放成功率和召回延迟分位数。
- `synthetic_recall_benchmark.py` 提供不含私有数据的召回回归基准，可用于 CI。

`metrics_dashboard.py` 会生成静态 HTML 状态页。`metrics_dashboard_server.py` 可以在本机提供 token-gated 访问，默认绑定 `127.0.0.1`，避免把记忆指标暴露到公网。

常用运维命令：

```bash
hermes-memory status
hermes-memory slo-rollup
hermes-memory openmetrics
```

仓库内置的 Grafana 面板：

- [docs/grafana/hermes-memory-home.json](docs/grafana/hermes-memory-home.json)：运维首页
- [docs/grafana/hermes-memory-openmetrics-dashboard.json](docs/grafana/hermes-memory-openmetrics-dashboard.json)：OpenMetrics 详细指标面板

可直接落地的 Prometheus / Grafana 部署模板位于 [deploy/observability/README.md](deploy/observability/README.md)。

这套部署模板还包含：

- `prometheus-rules.yml`：默认告警规则
- `provision_dashboards.py`：通过 Grafana API 导入面板，并把首页设置为默认主页

反向代理模板见 [docs/dashboard-reverse-proxy.md](docs/dashboard-reverse-proxy.md)。发布前检查清单见 [docs/release-checklist.md](docs/release-checklist.md)。

## Knowledge-and-Memory-Management

如果你希望把“知识采集、知识整理、知识接入记忆体”做成完整工作流，建议配套使用 [Knowledge-and-Memory-Management](https://github.com/mage0535/Knowledge-and-Memory-Management)。

两个项目的边界：

- `hermes-memory-installer`：负责记忆体 sidecar 运行时、安装、召回和健康检查。
- `Knowledge-and-Memory-Management`：负责知识来源、知识整理、笔记同步和上游知识生产。

组合使用时，KMM 产出整理后的知识资产，Memory Sidecar 把这些资产变成智能体可召回的上下文。

## 验证

仓库验证包括：

- 单元测试和回归测试
- 安装器回滚测试
- 多层召回测试
- 多 profile 隔离测试
- 公开仓库卫生检查

部署后的主要验收命令：

```bash
python3 "$AGENT_HOME/scripts/sidecar_acceptance_check.py"
```

## 可复现评测基准（`LongMemEval-Lite-Bilingual-v4.0`）

随时运行 `python3 -m hermes_memory.eval_bench` 复现：

| 评测维度 | 得分 | 说明 |
|---|---|---|
| 中英双语情景召回 Recall@3 | **1.000** | CJK 2-gram + 中英边界切分 |
| 双时态知识更新准确率 | **1.000** | 同 `fact_key` 新事实自动覆写旧事实 |
| 程序性/工作流记忆召回 Recall@3 | **1.000** | 结合成功/失败反馈强化排序 |
| 拒答准确率（Abstention） | **1.000** | 缺失或已遗忘事实准确返回 `abstained: true` |
| P95 召回延迟（Lite SQLite） | **~1.5 ms** | 零外部网络开销 |

## 更新记录

### v4.0.0（开发中，2026-12-22 起）

- **双模 `hermes_memory/` 标准包**：同时提供 **Lite 零依赖单文件版**（SQLite + CJK FTS5 + 双时态 + 程序性记忆）与 **Pro 生产集群版**（PG18 + Hindsight 1.4+ + GBrain 0.60+ + KMM）。
- **6 工具双传输 MCP Server（`hermes_memory.mcp_server`）**：支持 stdio 与 Streamable HTTP（`--http --port --token`），新增 `memory_procedure` 沉淀可复用排障/运营打法。
- **睡眠期计算（`hermes_memory.sleep_consolidator`）**：夜间离线去重、冲突覆写与过期低价值条目巡检。
- **统一工作区连接器（`hermes_memory.connectors`）**：一套只读采集逻辑同时兼容 OpenMausBot、OpenClaw、Claude Code 与 Hermes。
- **权威基准套件（`hermes_memory.eval_bench`）**：内置 LongMemEval-Lite 中英双语评测（含拒答率）并纳入 GitHub Actions CI。
- **LLM 睡眠期夜间提炼（`--llm-extract`）**：支持调用任意 OpenAI 兼容端点，将近期多机器人日志离线提炼为双时态事实与程序性打法，全程经密钥门禁拦截。
- **可选 `sqlite-vec` 混合向量检索**：`LiteMemoryStore` 自动探测 `sqlite-vec` 与 `MEMORY_LITE_EMBEDDING_URL`，将语义向量相似度与 CJK 2-gram FTS5 做 RRF 融合（无依赖时零报错降级）。
- **跨机 Streamable HTTP MCP 与 stdio 桥接器**：加固 `POST /mcp` 常量时间 Bearer Token 鉴权并新增 `hermes_memory.mcp_http_proxy`，支持跨机（OLD Hermes / 本地 Claude Code / Cursor）安全直连主记忆大脑。
- **接手审计修复（2026-12-23）**：健康检查如实反映 Hindsight 状态；工具异常返回 `isError` 而非中断会话；正确读取 Hindsight 1.4 重排分数；跨层同一分片融合去重；`memory_forget` 与同步裁剪同时删除 Hindsight 副本；同步推送失败自动重试；兼容 `KMM_NOTES_ROOT`；夜间蒸馏不能再覆盖人工事实。
- **Hermes + OpenMausBot 组合部署（`hermes-memory-deploy`）**：两个 agent 共用一个启动器和记忆库，支持预览、冲突拒绝与回滚。

### v3.7.0 (2026-12-22)

- **性能优化**：KMM 笔记内存 CJK 倒排索引提速 **28.5x**，`openmausbot_memory_sync.py` 引入 O(1) stat 快路径，SQLite 只读连接缓存，`memory_recall` / `memory_health` 升级为 `ThreadPoolExecutor` 并发扇出。
- **可靠性与安全**：新增文件缩减/删除时的孤儿块自动回收、SQLite `DELETE` 模式适配跨用户只读、FTS5 控制字符防护、跨层 RRF 内容指纹去重、`memory_remember` 确定性 SHA-256 ID 与段落级密钥拦截。
- **打包与精简**：新增 `pyproject.toml`，移除 2 个零引用遗留脚本（净减 `456` 行）。

### v3.6.0 (2026-12-22)

- 新增零依赖 **CJK 2-gram FTS5** 分词（`scripts/cjk_fts.py`）与中英边界切分，并接入 `memory_governance_rebuild.py`。
- 新增原生 stdio **MCP Server**（`scripts/memory_sidecar_mcp.py`），提供 5 个统一记忆工具并利用 Hindsight 1.4+ `scores`/`proof_count`。
- 新增 **OpenMausBot** 只读增量同步器（`scripts/openmausbot_memory_sync.py`）与三重安全门禁。
- 新增 `.gitattributes` 统一 LF 行尾，升级 CI 矩阵至 Python `3.10` / `3.12` + `memory_eval`。

### v3.5.2 (2026-12-22)

- 新增公开合成与生产私有双注册表评估（`memory_eval`）、独立治理策略元数据（`governance`）、默认 dry-run 的 `gbrain_edges` 补边规划与 `memory_ops` 运维报告。
- 新增统一路径解析（`runtime_paths.py`），并支持通过 `HINDSIGHT_URL` / `GBRAIN_URL` 适配跨机/双机部署。
- 修复上游仓库链接（`hindsightai/hindsight`、`garrytan/gbrain`），更新 PostgreSQL `16–18` 兼容说明与 Prometheus `v3.17.0` / Grafana `13.4.1` 模板。

### v3.5.1 (2026-06-26)

- 统一安装器、CLI、文档和发布说明版本号。
- 新增本机 action-needed webhook receiver。
- 支持 Telegram、Slack、飞书/Lark、钉钉等外部通知格式。
- 新增 webhook 入站队列轮转。
- 新增 token-gated dashboard server。
- 新增双 profile 隔离长跑测试。
- 保留 Embedding 默认模型、常用模型和自定义模型选择。

### v3.5 (2026-06-19)

- 完成 GitHub 公开发布整理。
- 统一安装器、CLI、架构文档和手册中的版本号。
- 明确通用 sidecar 与宿主专用运维脚本的边界。
- 补充 KMM 的定位和集成说明。
- 清理公开发布面并补齐许可证文件。

### v3.2 (2026-06-08)

- 增加可观测性报告能力。
- 收敛运行时和环境变量配置。
- 优化 sidecar 文档和目录结构。

### v3.1.0 (2026-06-02)

- 简化为三层记忆架构。
- 移除旧 agentmemory bridge。
- 改用 `AGENT_HOME` 驱动多智能体安装。

## 致谢

参考和依赖项目：

- [Hermes Agent](https://github.com/NousResearch/hermes-agent)
- [Hindsight](https://github.com/hindsightai/hindsight)
- [gbrain](https://github.com/garrytan/gbrain)
- [Knowledge-and-Memory-Management](https://github.com/mage0535/Knowledge-and-Memory-Management)

感谢生产使用者、GitHub 用户、社区交流群和技术讨论中的反馈。当前版本中的安装降级、Embedding 选择、召回质量校验、多智能体隔离和告警可观测性改进，都来自持续使用过程中的问题反馈和优化建议。

## 许可证

MIT。

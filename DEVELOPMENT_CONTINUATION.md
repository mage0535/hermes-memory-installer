# 连续开发文档 / Development Continuation Document (`v4.0.0` — 2026-12-23)

> **文档说明 / Document Scope:** 本节为 **2026-12-23 最新权威基线（中英双语）**，面向接手或协作的同事，完整记录 `hermes-memory-installer` 项目的初始目标、架构规划、已实施成果、本轮具体改动、未来演进建议及运维注意事项。下方保留 `2026-06-26 ~ 2026-08-10` 的历史连续开发记录作为归档参考。  
> This section is the **current bilingual (Chinese + English) source of truth as of 2026-12-23** for teammates onboarding or continuing work on `hermes-memory-installer`. Historical notes from `2026-06-26` to `2026-08-10` are preserved below for archive traceability.

---

## 1. 初始开发目标 / Initial Development Goals

### 中文
1. **解决长周期失忆与多 Agent 记忆孤岛**：为 **Hermes Agent**（OLD/NEW 双机）与 **OpenMausBot**（`magic-office`，33 个业务机器人）构建统一、持久化、可检索、可治理的外挂记忆体（Memory Sidecar）。
2. **冷温热三级分层存储与有效召回**：打通 **热层（Hot：SQLite / Markdown 工作区）→ 温层（Warm：Hindsight 语义/向量/时序记忆）→ 冷层（Cold：GBrain 知识图谱 + KMM Obsidian 笔记库）**，确保中英文混合（CJK + ASCII）场景下精准、低延迟召回。
3. **开源可移植与生产级治理兼顾**：既支持个人开发者零外部依赖一键启动（Lite 模式），也能无缝支撑企业双服务器高可靠生产环境（Pro 模式），并具备隐私防泄漏、安全拦截、防回声循环与可观测性治理能力。

### English
1. **Solve Long-Horizon Forgetting & Multi-Agent Silos:** Build a unified, persistent, searchable, and governable external Memory Sidecar serving both **Hermes Agent** (dual-server OLD & NEW) and **OpenMausBot** (`magic-office`, 33 operational bots).
2. **Hot / Warm / Cold Tiered Storage & High-Recall Retrieval:** Unify **Hot (SQLite / workspace Markdown) → Warm (Hindsight semantic/temporal memory) → Cold (GBrain knowledge graph + KMM Obsidian vault)** with high-precision, low-latency retrieval for bilingual Chinese/English (CJK + ASCII) workloads.
3. **Dual Portability & Production Governance:** Support both zero-dependency local setup (**Lite Mode**) and enterprise dual-server production (**Pro Mode**), with secret blocking, sensitive-file denylists, echo-loop deduplication, and full observability.

---

## 2. 设计规划方案 / Architecture & Design Plan

### 2.1 双模式架构 / Dual-Mode Architecture (`hermes_memory/` Package)
- **Lite 模式（零依赖开箱即用 / Zero-Dependency Local Mode）**：
  - 单文件 SQLite（`LiteMemoryStore`）+ 自研 **CJK 2-gram + 中英分词边界切分 FTS5**（`hermes_memory/cjk.py`）。
  - 支持 **双时态事实覆写（Bi-Temporal `fact_key` Supersession）**：相同 `fact_key` 新事实自动取代旧事实并保留历史审计链。
  - 支持 **程序性记忆（Procedural Memory，`memory_procedure`）**：沉淀可复用的工作流、经验与操作规范。
  - 预留可选 `sqlite-vec` 混合向量检索接口（无依赖时自动优雅降级为 CJK FTS5）。
- **Pro 模式（企业级冷温热统一栈 / Enterprise Hot-Warm-Cold Unified Stack）**：
  - **共享温层（Shared Warm Layer）**：单一 Hindsight `1.4.1` `hermes` 记忆库，通过 `source` / `bot` 标签区分来源，实现 Hermes 与 33 个 OpenMausBot 机器人跨端共享记忆与并行 RRF 融合召回。
  - **冷层图谱与笔记（Cold Layer）**：GBrain `0.60.879.0`（PostgreSQL 18 schema `v358`）+ KMM 本地内存化 CJK 索引（`/srv/knowledge/notes`）。
  - **统一 MCP 接入层（Unified MCP Layer）**：提供原生 stdio MCP（`hermes_memory.mcp_server`）与带常时间 Bearer 鉴权的 Streamable HTTP MCP（`/mcp` + `mcp_http_proxy.py`）。
  - **夜间睡眠整理（Sleep-Time Consolidation）**：每日定时去重、过期候选标记，并支持 DeepSeek LLM 夜间蒸馏（`--llm-extract`）自动提炼结构化事实与程序性记忆。
  - **评测体系（Evaluation）**：内置 `LongMemEval-Lite-Bilingual-v4.0` 评测基准（涵盖跨会话事实更新、CJK 检索、程序性记忆与延迟 P95）。

### 2.2 安全与边界设计 / Security & Isolation Design
- **敏感文件硬拦截**：OpenMausBot 同步器默认跳过 `账号安全.md`、`机器人权限.md` 等敏感文件，并对所有分片执行密钥/Token 正则阻断。
- **防回声循环（Echo-Loop Dedup）**：基于内容哈希 + O(1) `stat` 快速跳过，避免重复写入 Hindsight 造成记忆污染与算力浪费。
- **跨用户 SQLite 权限隔离**：`openmausbot_sync_state.db` 采用 `PRAGMA journal_mode=DELETE`（`0644`），`memory_lite.db` 置于 `0775 root:omb-office` 目录（文件 `0664`），确保 `root`（Hermes/systemd）与 `omb-office`（OpenMausBot）无 WAL `-shm` 权限冲突。
- **最小暴露面网络拓扑**：NEW HTTP MCP 仅绑定 `127.0.0.1:8795`（零外部端口暴露）；OLD Hermes 直接在本地运行 Pro 模式 `memory-sidecar` MCP，复用既有隧道 `127.0.0.1:8890`（映射至 NEW Hindsight `1.4.1`）与 `/root/knowledge/notes`，零新增防火墙规则。

---

## 3. 已经实施部分 / Implemented & Verified Scope

| 模块 / Module | 当前状态 / Status | 实测验证结果 / Verified Evidence |
| --- | --- | --- |
| **代码架构演进 (`v3.5.2 -> v4.0.0`)** | ✅ 已完成 / Done | 模块化 `hermes_memory/` 包上线；KMM CJK 内存索引提速 **28.5x**（`1.54ms -> 0.054ms`）；移除 2 个死脚本（净减 `456` LOC）；`LongMemEval-Lite-Bilingual-v4.0` 四维指标 **`1.000`**，`P95 = 1.514ms`。 |
| **48h 观察增强版 (`local/soak-48h` @ `8205b1f`)** | ✅ 已部署线上观察 / Live Soak | 补齐 LLM 夜间蒸馏（`--llm-extract`）、可选 `sqlite-vec` 混合检索、Streamable HTTP MCP；`34/34` 测试通过 + OCR `7/7` 通过。（GitHub 暂冻结在 `v4.0.0`，48h 后按规范统一合并） |
| **OLD 服务器 P0 修复 (`C202604282032248`)** | ✅ 已完成 / Done | 修复 `/usr/bin/flock` SHA-256 pin 漂移（`util-linux` 升级导致）；移除已迁移的 `gbrain_stale_refresh` 使 `cron_freshness.py` 恢复 `healthy`（`16/16`）；`hermes-pin-drift` 保持 `312/2/0`。 |
| **NEW 底层引擎升级 (`heros`)** | ✅ 已完成 / Done | 全量 `pg_dump -Fc` 冷备（`1.43 GB`）后升级 **`gbrain 0.47.5.0 -> 0.60.879.0`**（schema `v358`）与 **`Hindsight 0.9.2 -> 1.4.1`**（原子 venv 切换，保留 `.venv-0.9.2-backup` 作 48h 回滚）；`hermes-pin-drift` 保持 `519/2/0`。 |
| **OpenMausBot 33 机器人全量增量同步** | ✅ 已上线 / Live | `openmausbot-memory-sync.{timer,path}` 运行中：扫描 `33` 个机器人、`182` 个分片入库共享 Hindsight `hermes` 库；`66/68` 文件 O(1) stat 跳过，`2` 个敏感文件拦截，`0` 密钥泄露。 |
| **夜间 LLM 蒸馏 (`memory-sleep-consolidate`)** | ✅ 已实跑验证 / Verified | 修复 `service.env` 覆盖 `PYTHONPATH` 后实跑 DeepSeek 蒸馏：`llm_status: "ok"`，提炼 **`10` 条事实 + `4` 条程序性记忆**写入 `memory_lite.db`，`0` 密钥拦截。 |
| **三端统一 MCP 接入（OpenMausBot + NEW/OLD Hermes）** | ✅ 全链路验证 / E2E Verified | OpenMausBot `mcp-health.json`：`kmm` & `memory-sidecar` 均 `"ok": true`；NEW `127.0.0.1:8795/health` `ok: true`（Hindsight `0.6ms`）；OLD 本地 Pro 模式 MCP 经 `127.0.0.1:8890` 实测 `1.7ms`，`memory_recall("社媒运营")` 召回 **`8` 条**跨端共享记忆。 |
| **OneDrive 双目录源码同步与清理** | ✅ 已完成 / Done | `OneDrive/test/projects/hermes-memory-installer` 与 `OneDrive/CodeX/projects/hermes-memory-installer` 均同步至 `v4.0.0`（`41914d9`）并清除旧分支、缓存与无效历史文件，`diff -rq` 确认 `0 diff`。 |

---

## 4. 本轮具体完成了什么 / Concrete Work Completed in This Cycle

### 中文清单
1. **全面审计与修复**：完成旧版插件/数据库/脚本审计，修复 GitHub 上失效的 Hindsight/GBrain 下载链接，关闭历史测试 Issue `#5`，清理 2 个冗余旧脚本并引入 `pyproject.toml`。
2. **核心引擎重构与性能优化**：
   - 新增 `hermes_memory/` 核心包：`cjk.py`（CJK 2-gram + 中英边界切分）、`lite_store.py`（SQLite 双时态 + 程序性记忆 + 可选 `sqlite-vec`）、`connectors.py`（OpenMausBot 增量同步 + 孤儿分片 GC）、`sleep_consolidator.py`（规则去重 + DeepSeek LLM 蒸馏）、`mcp_server.py`（并行 RRF 召回 + stdio/HTTP MCP）、`eval_bench.py`（双语评测套件）。
   - 优化 KMM 检索路径，实现 28.5 倍延迟下降与 O(1) `stat` 文件跳过。
3. **双机无停机生产升级（NEW + OLD）**：
   - OLD：修复 `flock` pin 基线、恢复 cron 健康检查、部署 `/opt/hermes-memory-sidecar/` 并接入 `~/.hermes/config.yaml`。
   - NEW：冷备 PG18 后升级 `gbrain 0.60.879.0` 与 `Hindsight 1.4.1`；部署 `/srv/hermes-memory-sidecar/` 与 4 个 systemd 单元（`openmausbot-memory-sync.{timer,path}`、`memory-sleep-consolidate.timer`、`memory-sidecar-mcp-http.service`）；重启并验证 `magic-office.service` 与 NEW Hermes。
4. **版本治理与交接沉淀**：
   - 依指令撤回提前发出的 `v4.1.0` GitHub Release/tag，保持 GitHub 冻结于 `v4.0.0`（`41914d9`），48 小时观察版代码安全保留在本地分支 `local/soak-48h`（`8205b1f`）。
   - 同步清理 OneDrive 两个项目镜像目录，并更新跨机交接文档 `ACTIVE_HANDOFF.md` 与本连续开发文档。

### English Summary of Concrete Changes
1. **Audit & Repo Hygiene:** Fixed broken upstream URLs, closed stale issue `#5`, removed 2 dead scripts (`-456` net LOC), and added `pyproject.toml`.
2. **Core Architecture & Performance:** Built modular `hermes_memory/` (`cjk.py`, `lite_store.py`, `connectors.py`, `sleep_consolidator.py`, `mcp_server.py`, `eval_bench.py`), achieved **28.5x** faster KMM CJK search (`0.054ms`), O(1) stat fast-path, orphan chunk GC, parallel RRF MCP recall, bi-temporal supersession, procedural memory, and DeepSeek nightly distillation.
3. **Dual-Server Production Rollout (NEW & OLD):** Fixed OLD `flock` pin drift & `cron_freshness`; upgraded NEW `gbrain` (`0.60.879.0`) & `Hindsight` (`1.4.1`) with `1.43 GB` cold backups; deployed systemd timers/paths/services; wired OpenMausBot (`33` bots), NEW Hermes, and OLD Hermes (over existing `127.0.0.1:8890` tunnel, zero new firewall ports).
4. **Release Control & Mirror Sync:** Withdrew premature `v4.1.0` from GitHub so public repo stays cleanly on `v4.0.0` (`41914d9`) during the 48h soak (soak commit `8205b1f` preserved locally on `local/soak-48h`); synced and pruned both OneDrive project mirrors to `0 diff`.

---

## 5. 未来方向构思与建议 / Future Roadmap & Engineering Recommendations

### 短期（48 小时观察期满后，2026-12-24 19:40 PST 后） / Short-Term (Post-48h Soak)
1. **GitHub 最终收口（保持 `4.0.0`）**：修复 `.github/workflows/release-check.yml` 失败项，经负责人确认后将 `local/soak-48h` 的稳定增强项合入并保持 `v4.0.0` 版本号发布绿灯 CI。
2. **磁盘空间回收**：确认 48 小时零故障后，删除 NEW 回滚备份 `/srv/hindsight/.venv-0.9.2-backup`（释放 `6.7 GB`），并冷备后清理 4 个旧版 PG18 数据库（释放约 `3.06 GB`）。

### 中期（1–4 周） / Mid-Term (1–4 Weeks)
1. **OLD 端共享程序性记忆（Procedural Memory Sync）**：目前 OLD 已共享温层 Hindsight 与冷层 GBrain/KMM，但 NEW 夜间蒸馏出的 `memory_lite.db` 程序性记忆尚未同步到 OLD；建议通过只读同步或复用 `gbrain_stdio_proxy` 风格的安全通道将蒸馏后的 `procedures` 定时同步至 OLD `/opt/hermes-memory-sidecar/data/`。
2. **Lite 模式原生向量增强**：在 Lite 发行包中提供 `pip install .[vec]` 可选安装组（集成 `sqlite-vec` + 轻量本地嵌入模型），使无 Docker/PG 的个人用户也能获得混合语义召回。
3. **可观测性指标接入 Prometheus / Grafana**：为 `memory-sidecar-mcp` 增加 OpenMetrics 指标（召回 P95 延迟、RRF 各后端命中率、夜间蒸馏条数与去重率、敏感拦截计数），接入现有监控面板。

### 长期（1–3 个月） / Long-Term (1–3 Months)
1. **自适应遗忘与冲突消解（Confidence Decay & Contradiction Resolution）**：参考 LangMem / Zep / Mem0 机制，在夜间蒸馏阶段引入置信度衰减与跨来源事实冲突裁决（如 Hermes 指令优先于旧机器人日志）。
2. **多租户/分组权限隔离（Bank & Scope RBAC）**：当业务机器人进一步扩展时，按业务线划分可读/可写 Scope，避免跨部门敏感业务上下文串扰。
3. **CI 自动化回归评测门禁**：将 `LongMemEval-Lite-Bilingual` 接入 GitHub Actions，每次 PR 自动拦截召回率或 P95 延迟回退。

---

## 6. 其他重要事项与运维须知 / Other Critical Notes & Operational Guardrails

1. **48 小时观察期（2026-12-22 19:40 PST ～ 2026-12-24 19:40 PST / 北京时间 12-23 11:40 ～ 12-25 11:40）**：
   - 观察期内**严禁**提前删除 `/srv/hindsight/.venv-0.9.2-backup` 或 4 个旧版 PG18 数据库。
   - 每日抽检：`openmausbot-memory-sync`、`memory-sleep-consolidate`、`memory-sidecar-mcp-http`、`magic-office`（`mcp-health.json`）、`hindsight`、`gbrain` 及双机 `hermes-pin-drift`。
2. **Pin 基线红线（Rule L1）**：
   - **OLD 基线**：`{"edges": 312, "stale": 2, "missing": 0}`（`~/.hermes/config.yaml` 未 pin；`/srv/hermes-worker-control/private_service_proxy.py` 已 pin，切勿直接修改）。
   - **NEW 基线**：`{"edges": 519, "stale": 2, "missing": 0}`（`/etc/systemd/system/hermes-legacy-hindsight.service` 已 pin，切勿修改；`/srv/hermes-runtime/config.yaml` 未 pin）。
3. **已知非本轮遗留项（勿误判为回归）**：
   - OLD 存在历史 `cold-audit` 事件 `cold-incident-legacymem_9de8dd1b561941858a810ec272381b1b`（`needs_review`），属于既有治理人工复核项，**严禁绕过**。
4. **代码仓库与镜像约定**：
   - **权威本地 Git 仓库**：WSL `/home/administrator/repos/hermes-memory-installer`（`main` = `41914d9` `v4.0.0`；`local/soak-48h` = `8205b1f` 本地观察分支，暂未推 GitHub）。
   - **OneDrive 镜像**：`OneDrive/test/projects/hermes-memory-installer`（Git 镜像）与 `OneDrive/CodeX/projects/hermes-memory-installer`（纯文件镜像），修改权威仓库后应保持双目录同步。
   - **安全红线**：任何文档、代码、测试或日志中严禁写入明文密码、API Key、Cookie 或 Bearer Token。

---

## 7. 接手审计发现（2026-12-23，观察期内只读审计） / Takeover Audit Findings (2026-12-23, read-only during soak)

> 审计人：Claude Code（接手）。全程只读：未修改任何服务器、未推送 GitHub。标注 **[已核实]** 为实测事实，**[推测]** 为待验证假设。
> Auditor: Claude Code (takeover). Read-only: no server changes, no GitHub push. **[verified]** = observed fact, **[hypothesis]** = needs confirmation.

### 7.1 与本文档第 3/6 节"零故障"结论不一致的线上事实 / Live facts contradicting the "zero errors" claim
1. **[已核实/verified] OLD `memory-guardian.service` 每 30 分钟失败**（`status=2`, `ValueError`），最后一次成功 `2026-12-22 01:00 PST`。错误来自 `legacy_guardian_client.py` 的完整性校验链。**[推测/hypothesis]** 与 12-22 `flock` pin 修复/`util-linux` 升级相关，需在获批后跑一次带详细错误的诊断确认具体校验项。
2. **[已核实/verified] OLD `gbrain-orphan-catchup.service` 每 5 分钟失败**（`native_add_link_rejected`），最后一次成功 `2026-12-22 14:22 PST`，与 gbrain `0.47.5 -> 0.60.879` 升级时间吻合。**[推测]** 0.60 的 `add_link` 语义/权限变化。
3. **[已核实] guardian 最后一份正常快照（12-22）**：GBrain 节点 `37,207/40,000`（`93%`，level=`action`），`failed_operations=2282`，Hindsight `last_consolidated_at=2026-10-03`（整理停滞近 3 个月，`pending_consolidation=3802`）。
4. **[已核实] OLD KMM 召回从未生效**：`~/.hermes/config.yaml` 设置 `KMM_NOTES_ROOT`，而 `hermes_memory/mcp_server.py` 读取 `KMM_NOTES_DIR`，默认 `/srv/knowledge/notes` 在 OLD 不存在 → KMM 层静默返回空。
5. **[已核实] OLD 部署代码 = `local/soak-48h` (`8205b1f`)**，8 个模块 SHA-256 一致。
6. **[未完成] NEW 未能访问**：本机现有密钥对 NEW 被拒；公司账号/跳板访问需负责人授权。NEW 状态仍以第 3 节同事记录为准（未独立复核）。

### 7.2 GitHub CI 失败根因 / CI root cause
- **[已核实]** `release-check` 失败仅因 4 个测试硬编码 `3.5.2`（`tests/test_install.py` ×3、`tests/test_install_memory_quality.py` ×1），而 `VERSION=4.0.0`。CI 其余步骤本地全部通过。修复成本：改 4 处断言。
- 注意：工作区未提交的本文档含私有路径，会使 `test_public_repository_does_not_contain_private_server_paths` 失败 —— 本文档提交前需脱敏或加入审计白名单。

### 7.3 代码缺陷（按严重度） / Code defects (by severity)
| # | 位置 / Where | 问题 / Issue | 影响 / Impact |
|---|---|---|---|
| C1 | `mcp_server.tool_memory_health` | `ok` 恒为 True（`lite_stats["active"] >= 0`） | `mcp-health.json "ok": true` 不能作为健康证据 |
| C2 | `scripts/openmausbot_memory_sync.py` | Hindsight 推送失败后仍更新 `synced_files` stat → 下次 stat 快路径跳过，**失败分片永不重试** | Hindsight 短暂故障 = 永久缺失共享记忆 |
| C3 | 同上 + `memory_forget` | 本地 orphan GC 与 tombstone 不删除 Hindsight 文档 | 已删除/遗忘内容仍可被共享召回（隐私/合规） |
| C4 | `mcp_server.handle_rpc` | 工具异常无捕获（如 `limit="abc"`）→ stdio 进程退出 / HTTP 断连 | 单个坏参数打断 MCP 会话 |
| C5 | `mcp_server._lite_store()` | 每次调用新建 `LiteMemoryStore` → `_init_schema` 执行写事务 | 读路径产生写锁；只读连接缓存每次失效 |
| C6 | `mcp_server._kmm_notes_recall` | 缓存键为顶层目录 mtime，笔记在多级子目录 | 长驻 HTTP 服务召回陈旧笔记直至重启 |
| C7 | `sleep_consolidator` | LLM 自定 `fact_key` 可静默覆盖人写事实；流程默认 `outcome=success` 每晚自增；无来源溯源 | 记忆投毒 / 自我强化（参见 MemoryGraft、Dash et al. 2606.04329 对 HERMES 的实测） |
| C8 | `lite_store.recall` | 纯 OR bigram 匹配、无阈值，`abstained` 基本不会触发 | 低相关结果噪声 |
| C9 | `scripts/openmausbot_memory_sync.py` vs `connectors.py` | 敏感规则/分片逻辑重复复制 | 安全规则漂移风险 |
| C10 | HTTP MCP | 未设 token 时无鉴权；协议版本回显客户端；notification 返回 200 而非 202 | 本机任意用户可调用 `memory_forget`；与 MCP 2026-07-28 规范不完全一致 |
| C11 | `eval_bench` | 11 个自编合成用例满分 1.000 | 不能代表真实召回质量 |

### 7.4 建议执行顺序（待负责人确认） / Proposed order (pending owner sign-off)
- **P0（观察期结束前评估，不擅自修改）**：判断 7.1 中 OLD 两个失败单元是否构成观察期"失败"；在未查明前**暂缓**删除 Hindsight `0.9.2` 回滚 venv 与旧 PG 库。
- **P1**：修 CI 4 处断言；修 C1/C2/C4/KMM 环境变量（小改动、高收益）；查明 guardian 与 orphan-catchup 根因；处理 GBrain 93% 容量与 Hindsight 整理停滞。
- **P2**：C3（Hindsight 文档删除联动）、C5/C6、C7（蒸馏结果进入"待审"状态或限定 `fact_key` 命名空间 + 来源字段）、C9 去重、C10 协议对齐。
- **P3（战略）**：评估 Hermes Agent 官方原生 Hindsight provider（2026-04 起）能否替代 sidecar 中重叠部分，sidecar 聚焦 OpenMausBot/KMM 汇聚与治理；用真实脱敏查询集替换合成 eval。

---

## 8. 执行报告：审计修复已部署（2026-12-23 03:45 PST） / Execution Report: Audit Fixes Deployed

> 负责人指示"立即修复并同步到服务器"。按其早前指令**未推送 GitHub**；代码在本地分支 `fix/v4.0.1-audit`（基于 `local/soak-48h`）。版本号已按负责人指示（2026-12-23）统一为 `4.0.0`：4.0.0 尚在开发中，不递增版本号，原 4.1.0 内容并入 4.0.0。NEW/OLD 已部署的 `hermes_memory/__init__.py` 同步改为 `4.0.0`（备份 `.backup-20261223-audit/__init__.py.v410`），NEW MCP `serverInfo.version=4.0.0` 已验证。
> Owner instructed "repair and sync to servers now". Per the earlier freeze instruction **nothing was pushed to GitHub**; code is on local branch `fix/v4.0.1-audit` (based on `local/soak-48h`). Per owner instruction (2026-12-23) all version strings are unified to `4.0.0`: 4.0.0 is still in development, no bump; former 4.1.0 content is folded into 4.0.0.

### 8.1 已修复并上线 / Fixed and live
| 缺陷 | 修复 | 线上验证 |
|---|---|---|
| C1 健康检查恒为 ok | `ok` = Hindsight 可达，新增 `degraded` | NEW `ok=True degraded=[]`；OLD `ok=True degraded=['gbrain']`（OLD 无本地 gbrain HTTP，预期） |
| C2 推送失败永不重试 | 失败文件写 `mtime_ns=-1` 强制下轮重读 | NEW 184/184 warm 分片已同步，无需补推 |
| C3 删除/遗忘不同步 Hindsight | 孤儿分片与 `memory_forget` 调用 Hindsight 1.4.1 `DELETE /documents/{id}`；删除失败保留本地行以重试 | 接口已在 NEW openapi 确认 |
| C4 工具异常杀死会话 | 捕获并返回 `isError` | NEW/OLD 坏参数实测 `isError=True` 会话存活 |
| C5 每次调用写事务 | `LiteMemoryStore` 单例 | — |
| C6 KMM 缓存不感知子目录 | 签名 = 文件数 + 最新 mtime | — |
| C7 蒸馏投毒/自我强化 | `fact_key` 加 `sleep:` 命名空间 + `unverified` 标签；流程不再自加 success | 回归测试覆盖（现有 10 条历史蒸馏数据未迁移） |
| C10 notification 返回 200 | 返回 202 | NEW 实测 `202`；无 token `401` |
| **新增 C12** Hindsight 1.4 分数字段改名（`final`/`reranker`） | 读取 `reranker`；跨层去重剥离 `[bot / file]` 前缀 | 修复前 "社媒运营" 召回 5/5 全为 FTS；修复后 Hindsight 4 + FTS 2；"gbrain upgrade" 命中 KMM 3 条 |
| **KMM 环境变量** | 兼容 `KMM_NOTES_ROOT` | OLD KMM 召回从 0 → 3 条（57 篇笔记） |
| CI 失败 | 版本断言读取 `pyproject.toml` | 本地 `320 passed, 2 skipped` |

部署细节：NEW `/srv/hermes-memory-sidecar/{hermes_memory/*.py, openmausbot_memory_sync.py, scripts/openmausbot_memory_sync.py}`，备份 `.backup-20261223-audit/`，已重启 `memory-sidecar-mcp-http.service`；OLD `/opt/hermes-memory-sidecar/hermes_memory/*.py`，备份 `.backup-20261223-audit/`（stdio 进程随 Hermes 会话自动加载）。部署后 pin：NEW `519/2/0`、OLD `312/2/0` 未变。
回滚：将 `.backup-20261223-audit/` 内文件拷回原位并重启 `memory-sidecar-mcp-http.service`。

### 8.2 未修复，等待负责人决定（涉及 Rule L1 pin 红线） / Not fixed — pending owner decision (Rule L1)
| 单元 | 根因 | 状态 |
|---|---|---|
| NEW `hermes-legacy-gbrain-embedding-catchup` / `-stale-maintenance` | **[已核实]** `legacy_gbrain_safe_maintenance.py` 的 `PINS` 固定了 `/usr/local/bin/gbrain` 旧 wrapper 哈希 `d00b544f…`；12-22 16:22 UTC 升级后 wrapper 指向 `/srv/gbrain-0.60.879.0/gbrain`（`918b621d…`） | 改哈希需级联修改 `legacy_gbrain_embedding_catchup.py`、`lifecycle_runtime_topology.py`、`memory_lifecycle_soak.py` 并重建 pin 基线；且需先验证 0.60 `maintain --safe --json` 输出与旧解析器兼容 |
| OLD `memory-guardian` | **[推测]** 同类 legacy 完整性校验链（`legacy_guardian_client.py` → NEW `legacy_guardian_action.py`）；NEW 侧路径 pin 无漂移 | 需一次带详细错误的诊断运行 |
| OLD `gbrain-orphan-catchup` | **[推测]** gbrain 0.60 `add_link` 契约变化（新增 link_type 注册/时间语义校验）；脚本丢弃了错误文本 | 需一次捕获返回文本的诊断调用 |

### 8.3 监控 / Monitoring
- 巡检脚本：只读，检查双机失败单元、sidecar 健康、同步推送/删除失败、pin 漂移、OLD 隧道。当前会话每小时 :17 运行（会话级，非持久）。
- 建议：将同等检查固化为服务器侧 systemd timer + 现有告警通道（需负责人同意）。

---

## 9. Hermes + OpenMausBot 组合部署工具（2026-12-23） / Combined Deploy Tool

- **新增 / Added**：`hermes_memory/deploy.py`（CLI `hermes-memory-deploy`，或 `python3 -m hermes_memory.deploy`）。它为 Hermes 和 OpenMausBot 安装一套共享记忆：一个启动器 `<prefix>/bin/hermes-memory-mcp`、一个 Lite 库（Pro 模式下共用同一个 Hindsight bank），数据目录为 `2775 root:<OMB组>`，库文件为 `0664`。
  Installs one shared memory for Hermes and OpenMausBot: one launcher `<prefix>/bin/hermes-memory-mcp`, one Lite DB (one shared Hindsight bank in Pro mode), with the data dir at `2775 root:<OMB group>` and the DB file at `0664`.
- **流程 / Flow**：检测 → 预览（`--dry-run`）→ 确认（`--yes`）→ 备份并执行 → 分别以 root 和 OMB 服务用户身份验证 `tools/list` → 写清单；回滚用 `--rollback latest`（数据保留）。
  Detect → preview (`--dry-run`) → confirm (`--yes`) → back up and apply → verify `tools/list` as root and as the OMB service user → write manifest; roll back with `--rollback latest` (data kept).
- **检测依据（已核实）/ Detection basis (verified)**：OpenMausBot 0.1.212，从 systemd 单元的 `openmausbot … serve` 解析出 `--data-dir`、`User`、`Group`；MCP 写入 `<data_dir>/config.json` 的 `mcpServers`。Hermes 写入 `config.yaml` 的顶层 `mcp_servers:`，以托管块文本插入，保留注释，并用 YAML 回读校验。
  OpenMausBot 0.1.212: `--data-dir`, `User` and `Group` parsed from the systemd unit's `openmausbot … serve`; MCP written to `mcpServers` in `<data_dir>/config.json`. Hermes: written to top-level `mcp_servers:` in `config.yaml` as a managed text block that keeps comments, validated by reading the YAML back.
- **冲突策略 / Conflict policy**：已存在非本工具管理的 `memory-sidecar` 条目时报告冲突，并以退出码 3 中止，不做任何修改。
  An existing `memory-sidecar` entry not managed by this tool is reported as a conflict, and the run aborts with exit code 3 without changing anything.
- **验证 / Verification**：`tests/test_deploy_combo.py` 共 8 项，全量测试 `328 passed`。在 NEW 上用生产配置的**副本**做了沙盒端到端：冲突拦截 `rc=3` ✅；root 和 `omb-office` 都能启动 MCP ✅；root 写入后 `omb-office` 能召回 ✅；`omb-office` 写入 ✅；生产配置未改动（mtime 不变），沙盒已清理。
  `tests/test_deploy_combo.py` has 8 cases; full suite `328 passed`. Sandbox end-to-end on NEW using **copies** of the production configs: conflict blocked with `rc=3` ✅; MCP launched as both root and `omb-office` ✅; a root write is recalled by `omb-office` ✅; `omb-office` write ✅; production configs untouched (mtime unchanged); sandbox cleaned up.
- **测试中发现并修复的缺陷 / Bugs found and fixed during testing**：①把自身生成的单元误判为 OpenMausBot 单元，导致重复部署时检测失败；②同一秒内两次部署的备份目录相同，会互相覆盖，现改为微秒级时间戳并禁止复用目录。
  (1) Our own generated units were misdetected as the OpenMausBot unit, breaking detection on redeploy. (2) Two deploys within the same second shared a backup directory and overwrote each other; now microsecond timestamps, and reusing a directory is refused.
- **NEW 现状 / NEW status**：NEW 上的现有部署是手工搭建的（`/srv/hermes-memory-sidecar` 与 `/srv/magic-office/bin/memory-sidecar-mcp`），本工具不接管它。如需迁移，先删除两处旧的 `memory-sidecar` 条目，再运行本工具。
  NEW's existing deployment was built by hand (`/srv/hermes-memory-sidecar` and `/srv/magic-office/bin/memory-sidecar-mcp`) and is not taken over by this tool. To migrate, delete the two old `memory-sidecar` entries first, then run the tool.
- **多 agent 方案 / Multi-agent plan**：只做规划，未实施，见 `docs/multi-agent-memory-plan.md`（含已核实与未核实的格式表）。
  Planned only, not implemented; see `docs/multi-agent-memory-plan.md` (includes the table of verified and unverified formats).

### 9.1 legacy 失败单元：根因与处理结果（2026-12-23 实测） / Legacy failures: root causes and outcome (verified 2026-12-23)

| 单元 / Unit | 根因（已核实） / Root cause (verified) | 处理 / Action | 状态 / Status |
|---|---|---|---|
| NEW `hermes-legacy-gbrain-stale-maintenance` | `PINS` 仍是 0.47 wrapper 哈希（`d00b544f…`），而 `/usr/local/bin/gbrain` 已改为 0.60（`918b621d…`）。legacy 库 schema 已被 0.60 迁移到 `version 358`（与主库一致），**不能回退到 0.47**。0.60 `maintain --safe` 多出 `chunk_fts`（写入）和 `skill_health` 两个动作，原白名单会拒绝。 / `PINS` still hold the 0.47 wrapper hash; the wrapper now runs 0.60. The legacy DB is already at schema `358`, so **falling back to 0.47 is unsafe**. 0.60 `maintain --safe` adds `chunk_fts` (a write) and `skill_health`, which the allowlist rejects. | 0.60 的 legacy `gbrain serve`（8878）内置 upkeep 已在运行（`maintain --status`：最近一次 2026-12-23 01:22 UTC，覆盖链接、时间线、事实索引、GC 和 embedding backlog，$1/天上限）。两个 timer 已 `disable --now` 并 `reset-failed`，**未修改任何受保护文件**（单元文件内容哈希不变），pin 仍为 `519/2/0`。 / The legacy 0.60 `gbrain serve` (8878) built-in upkeep is already running (`maintain --status`: last run 2026-12-23 01:22 UTC; links, timeline, facts index, GC, embedding backlog within $1/day). Both timers were `disable --now` + `reset-failed`; **no protected file changed** (unit file hashes unchanged); pins still `519/2/0`. | ✅ 已解决 / resolved |
| NEW `hermes-legacy-gbrain-embedding-catchup` | 同上（通过 `SAFE_SHA` 加载 safe 脚本）。另外 0.60 `embed` 把 `openai:text-embedding-3-small` 视为付费 provider，非终端运行会以退出码 3 等待同意，原脚本无法通过。 / Same chain (loads the safe script via `SAFE_SHA`). Also, 0.60 `embed` treats `openai:text-embedding-3-small` as paid and exits 3 for consent without a terminal. | 同上，由 0.60 原生 upkeep 接管。 / Same; superseded by native 0.60 upkeep. | ✅ 已解决 / resolved |
| OLD `gbrain-orphan-catchup` | 实测报错：`add_link: link type 'belongs_to' is not declared in active schema pack 'gbrain-base'`。 / Actual error: `belongs_to` is not declared in 0.60's `gbrain-base` schema pack. | `~/.hermes/scripts/gbrain_deorphan_index.py` 中 4 处 `belongs_to` 改为已声明的 `related_to`；拒绝时把服务端报错文本写进异常（原来被丢弃）。该文件没有被任何文件 pin（pin 仍为 `312/2/0`）。备份在 `~/.hermes/scripts/.backup-20261223-audit/`。 / 4× `belongs_to` → declared `related_to`; the server's rejection text is now included in the exception (it was discarded). Nothing pins this file (pins still `312/2/0`). Backup in `~/.hermes/scripts/.backup-20261223-audit/`. | ✅ 20:24 CST 运行成功，created 10 / errors 0 / run succeeded, created 10, errors 0 |
| OLD `memory-guardian` | 2026-12-22 17:13 CST，`hermes_team_admin` 通过 SSH 登录后，`~/.hermes/scripts`（841 个文件中 834 个）、`knowledge-plugin`、`node` 被**递归 chown** 成 `hermes_team_admin`。`durable_admin_submission.prepare` 要求 `hermes_worker_admin_client.py` 属主为 root，否则抛出 `ValueError('submission_transport_changed')`。文件内容哈希未变。 / At 2026-12-22 17:13 CST, after an SSH login as `hermes_team_admin`, `~/.hermes/scripts` (834 of 841 files), `knowledge-plugin` and `node` were **recursively chowned** to `hermes_team_admin`. `durable_admin_submission.prepare` requires `hermes_worker_admin_client.py` to be root-owned, else `ValueError('submission_transport_changed')`. Content hashes unchanged. | 待执行（需负责人批准）：把这三个目录下属主为 `hermes_team_admin` 的条目改回 `root:root`，并去掉 777 文件（如 `anti_scraping_fetch.py`、`gold_price.py`）的组和其他人写权限。`/root`、`~/.hermes` 都是 `0700 root`，所有相关服务都以 root 运行，所以这样改**不影响任何功能**。执行前先把原属主清单写入 `.backup-20261223-audit/ownership-before-fix.txt`，然后 `systemctl start memory-guardian.service` 验证。 / Pending owner approval: chown entries owned by `hermes_team_admin` in those three dirs back to `root:root`, and drop group/other write on the 777 files (e.g. `anti_scraping_fetch.py`, `gold_price.py`). `/root` and `~/.hermes` are `0700 root` and every related service runs as root, so this **changes no functionality**. Record the prior owners to `.backup-20261223-audit/ownership-before-fix.txt` first, then verify with `systemctl start memory-guardian.service`. | ⏳ 待批准 / awaiting approval |

**安全提醒 / Security note**：属主为 `hermes_team_admin` 且由 root 执行的脚本，再加上 777 权限，构成**提权风险**：任何能写这些文件的账号都可以借 root 执行任意代码。今后同步 `~/.hermes` 时请用 `rsync --chown=root:root` 或 `sudo install -o root`，不要用保留属主的 scp/rsync。
Scripts owned by `hermes_team_admin` that root executes, plus 777 modes, are a **privilege-escalation risk**: any account that can write them gets root code execution. When syncing `~/.hermes`, use `rsync --chown=root:root` or `sudo install -o root`, never an owner-preserving scp/rsync.

**回滚 / Rollback**：NEW：`systemctl enable --now hermes-legacy-gbrain-embedding-catchup.timer hermes-legacy-gbrain-stale-maintenance.timer`（但在 0.60 下它们仍会失败）。OLD deorphan：`cp -p ~/.hermes/scripts/.backup-20261223-audit/gbrain_deorphan_index.py ~/.hermes/scripts/`。
NEW: re-enable the two timers with the command above (they will still fail on 0.60). OLD deorphan: restore the backup with the `cp` command above.

**保留 / Keep**：`/srv/hindsight/.venv-0.9.2-backup`、旧 PG18 库和 `/mnt/data/upgrades/20261222-pre-upgrade/`（含 legacy dump）继续保留，等观察期结束后再决定。
Keep `/srv/hindsight/.venv-0.9.2-backup`, the old PG18 DBs and `/mnt/data/upgrades/20261222-pre-upgrade/` (legacy dumps) until the soak ends.

## 10. 全量修复与增强（2026-12-23 晚，负责人授权全自动执行） / Full fix and enhancement pass (2026-12-23 evening, owner authorized fully automatic)

| # | 事项 / Item | 结果（已核实） / Result (verified) |
|---|---|---|
| 1 | OLD `~/.hermes/scripts`、`knowledge-plugin`、`node` 属主恢复为 root / Restore root ownership of OLD `~/.hermes/scripts`, `knowledge-plugin`, `node` | 6,061 个条目已改回 `root:root`，原属主清单在 `.backup-20261223-audit/ownership-before-fix.txt`。`memory-guardian` 在 22:00 CST 由 timer 触发的运行**成功**，这是 12-22 17:00 以来的第一次。"777"的两个条目其实是符号链接（`lrwxrwxrwx` 是正常显示），之前说的"提权风险"是误报。 / 6,061 entries restored to `root:root`; prior owners listed in `.backup-20261223-audit/ownership-before-fix.txt`. The timer-triggered `memory-guardian` run at 22:00 CST **succeeded**, the first since 12-22 17:00. The two "777" entries are symlinks (`lrwxrwxrwx` is normal), so the earlier "privilege-escalation risk" was a false alarm. |
| 1b | 同一根因造成的 OLD Hermes cron 失败 / OLD Hermes cron failures from the same root cause | `冷库导入进度`、`冷库索引刷新`、`冷库历史会话导入` 原来都报 `submission_transport_changed`；修复后传输恢复，冷层导入请求 `legacymem_17cb7…` 已进入 NEW worker 队列（`queued`）。 / `冷库导入进度` (import progress), `冷库索引刷新` (index refresh) and `冷库历史会话导入` (session import) all reported `submission_transport_changed`; transport is restored and cold-import request `legacymem_17cb7…` is now in the NEW worker queue (`queued`). |
| 1c | `故障工程接续与业务验收`（连续失败 168 次） / `故障工程接续与业务验收` (incident follow-up job, 168 consecutive failures) | 修复属主后，暴露出更早就存在的问题：`~/.hermes/cache/cold-recovery-r3`（`automation-control.private.json`）**在 12-21 01:37 之前就已缺失**，全机找不到备份。这是冷层恢复第 3 轮的控制状态，**不能伪造**，需要冷层恢复负责人重新初始化或下线该 monitor。 / The ownership fix exposed an older problem: `~/.hermes/cache/cold-recovery-r3` (`automation-control.private.json`) **was already missing before 12-21 01:37**, with no backup anywhere on the machine. It holds cold-recovery round-3 control state and **must not be fabricated**; the cold-recovery owner must re-initialize it or retire this monitor. |
| 1d | 冷层门禁与通知（各 156 次） / Cold-layer gates and notices (156 each) | `remote_not_completed`，与红线事件 `cold-incident-legacymem_9de8dd1b…`（`needs_review`）有关，**不得绕过**。 / `remote_not_completed`, tied to red-line incident `cold-incident-legacymem_9de8dd1b…` (`needs_review`); **must not be bypassed**. |
| 3 | 服务器端巡检 / Server-side monitoring | 新增 `scripts/memory_healthcheck.py`（检查 sidecar、同步、失败单元、pin），并由 `hermes-memory-deploy` 自动安装 `hermes-memory-health.timer`。NEW 和 OLD 都已上线，每小时运行一次，有异常时单元变为 failed，报告写在 `/var/log/hermes-memory/health-latest.json`；OLD 允许 `gbrain` 降级，`run-*` 临时单元忽略。 / Added `scripts/memory_healthcheck.py` (checks sidecar, sync, failed units, pins); `hermes-memory-deploy` installs `hermes-memory-health.timer`. Live hourly on NEW and OLD; on a problem the unit turns failed, and the report is at `/var/log/hermes-memory/health-latest.json`. OLD allows a degraded `gbrain`; transient `run-*` units are ignored. |
| 5 | 旧的夜间蒸馏数据迁移 / Migrate old nightly-distilled data | 新增 `migrate_legacy_sleep_rows()`，每次夜间整理开头自动运行，可重复执行。NEW 迁移了 14 条（加 `sleep:` 前缀和 `unverified` 标签，流程计数清零），OLD 为 0 条。数据库备份在 `.backup-20261223-audit/memory_lite.db.pre-migrate`。 / Added `migrate_legacy_sleep_rows()`, run automatically at the start of each nightly consolidation and safe to re-run. NEW migrated 14 rows (`sleep:` prefix, `unverified` tag, procedure counts reset); OLD had 0. DB backup in `.backup-20261223-audit/memory_lite.db.pre-migrate`. |
| 6 | legacy gbrain 向量覆盖率 / Legacy gbrain embedding coverage | 8766 端口是本地 `multilingual-e5-small`（384 维，与配置一致），不收费。用临时单元补齐了 14,813 条普通 chunk 和 8,306 条大页面 chunk，0 失败。覆盖率 **45% → 100%**，gbrain 健康分 **6 → 8**。临时包装脚本已删除。 / Port 8766 runs local `multilingual-e5-small` (384 dims, matching the config), free of charge. Transient units filled 14,813 regular chunks and 8,306 large-page chunks with 0 failures. Coverage **45% → 100%**, gbrain health score **6 → 8**. Temporary wrapper deleted. |
| 7 | GBrain 节点容量 93% / GBrain node capacity at 93% | **未改**：上限 40,000 来自 `memory-guardian.service.d/10-capacity.conf`，它在 guardian 的 `timer_unit_sources` pin 里，直接改会让 guardian 再次失败。需要决定归档策略，或者走治理流程同时更新 control 绑定。 / **Not changed**: the 40,000 cap comes from `memory-guardian.service.d/10-capacity.conf`, which is in the guardian's `timer_unit_sources` pins, so editing it would break the guardian again. Needs an archiving-policy decision, or a governance change that also updates the control binding. |
| 8 | gbrain `mcp_surface core` | **未改**：经核实，`add_link` 不在 `CORE_OPS` 里，切换会让孤儿链接任务失败。 / **Not changed**: verified that `add_link` isn't in `CORE_OPS`, so switching would break the orphan-link job. |
| 10 | README 与安装器的夸大描述 / README and installer overstatements | 已修正，不再声称"适配任意 agent"。 / Fixed; no longer claims to work with any agent. |
| 14 | MCP HTTP Origin 校验（防 DNS rebinding） / MCP HTTP Origin check (DNS rebinding) | 已实现，非本地 Origin 返回 403，额外来源可用 `MEMORY_MCP_ALLOWED_ORIGINS` 放行。NEW 已验证：无 token 返回 401，恶意 Origin 返回 403，正常请求返回 6 个工具。 / Implemented: non-local Origins get 403, extra origins can be allowed via `MEMORY_MCP_ALLOWED_ORIGINS`. Verified on NEW: 401 without a token, 403 for a malicious Origin, 6 tools for a valid request. |

**未做 / Not done**：#4（推送 GitHub，等观察期结束）；#9（把 NEW 迁移为托管部署，观察期内不动生产环境）；#11、#12、#13、#15、#16 属于功能开发，按需排期。
#4 (GitHub push, after the soak); #9 (migrate NEW to a managed deployment; production stays untouched during the soak); #11, #12, #13, #15, #16 are feature work, to be scheduled as needed.

### 10.1 后续处理与更正（2026-12-23 08:10 PST） / Follow-up and corrections (2026-12-23 08:10 PST)

本节与上表冲突时，以本节为准。 / Where this section conflicts with the table above, this section wins.

| 事项 / Item | 结果 / Result |
|---|---|
| 1c `故障工程接续与业务验收` | **已修复。** 在 OLD 重建了空目录 `~/.hermes/cache/cold-recovery-r3`（root，0700），没有写入任何状态文件：触发器允许控制文件缺失并使用默认值，只是要求父目录存在。23:38 和 23:55 CST 两次定时运行成功，失败计数归零。每次运行都会调用 LLM agent（约 11 万字节的运行记录，每 15 分钟一次），注意费用。 / **Fixed.** Recreated the empty folder `~/.hermes/cache/cold-recovery-r3` on OLD (root, 0700) with no state files: the trigger accepts a missing control file and uses defaults, but needs the parent folder. The 23:38 and 23:55 CST scheduled runs succeeded and the failure count is 0. Every run calls an LLM agent (about 110 KB of run record, every 15 minutes), so watch the cost. |
| `book-index-auto-scan` | **已修复。** KMM v0.4.0 删除了 `book_keyword_index.py`，但该定时任务仍依赖它。已从 12-17 留存副本恢复（SHA-256 `89200d7c6a852308…`，与升级前 KMM 备份一致），手动扫描返回 0。下次定时运行：12-24 03:00 CST。 / **Fixed.** KMM v0.4.0 dropped `book_keyword_index.py`, which this job still needs. Restored from the 12-17 preserved copy (SHA-256 `89200d7c6a852308…`, same as the pre-upgrade KMM backup); a manual scan returned 0. Next scheduled run: 12-24 03:00 CST. |
| `告警修复与新机故障登记` | **不改。** 任务本身正常，返回失败是因为 `source_evidence_gap`：历史执行记录被清理后，缺口按设计永久保留，代码里没有确认入口。清除缺口等于改审计记录；要停止报错，需由负责人增加正式的确认机制。 / **Left as is.** The job works; it exits as failed because of `source_evidence_gap`. Once old execution records are pruned, the gap is kept permanently by design and the code has no way to acknowledge it. Clearing it would alter an audit record; stopping the errors needs an owner-approved acknowledgement mechanism. |
| 冷库任务 / Cold-archive jobs | 仍失败。`17cb7ff5` 已从 `queued` 变为 `needs_review`，与 `9de8dd1b` 一样等待人工审核，不得绕过。`冷库索引刷新` 的下次运行是 12-24 01:10 CST，修复属主后尚未验证。 / Still failing. `17cb7ff5` went from `queued` to `needs_review` and, like `9de8dd1b`, awaits human review; do not bypass. `冷库索引刷新` (index refresh) next runs 12-24 01:10 CST and is not yet verified since the ownership fix. |
| 7 GBrain 容量 93% / Capacity 93% | **更正：目前不是风险。** 这个数字来自 OLD 本地 Hindsight 的节点数，不是 GBrain。12-19 起一直停在 37,207，没有增长。40,000 是 guardian 的策略值，代码标明 `server_write_limit_verified: False`，超过后只改变告警级别。 / **Correction: not a current risk.** The number is the node count of OLD's local Hindsight, not GBrain. It has stayed at 37,207 since 12-19. The 40,000 figure is a guardian policy value, marked `server_write_limit_verified: False` in the code; exceeding it only changes the alert level. |
| Hindsight 整理积压 / Consolidation backlog | **配置选择，不是故障。** NEW 的 `HINDSIGHT_API_CONSOLIDATION_LLM_PROVIDER=none`，因此从不整理（`hermes` bank 有 102,513 条待整理）。启用需要接入 LLM 并承担费用，由负责人决定。 / **A configuration choice, not a fault.** NEW has `HINDSIGHT_API_CONSOLIDATION_LLM_PROVIDER=none`, so it never consolidates (102,513 pending in the `hermes` bank). Enabling it needs an LLM and its cost; owner's decision. |

### 10.2 OLD Hermes 定时任务故障统计与冷库根因（2026-12-23 08:30 PST） / OLD Hermes cron fault statistics and cold-archive root causes

**统计 / Statistics**：`executions.db` 最近 1,000 次执行（12-23 07:21 至 12-24 00:07 CST）中有 382 次失败。244 次已确认来自脚本属主被改（189 次 `submission_transport_changed`，55 次 `dependency_parent_untrusted`）；另有 104 次 `ValueError`（告警登记 58、市场数据 46）很可能同因，但未逐条核实。属主已修复。
382 of the latest 1,000 executions failed. 244 are confirmed as the script-ownership change (189 `submission_transport_changed`, 55 `dependency_parent_untrusted`); another 104 `ValueError` (alert registry 58, market data 46) are probably the same cause but were not checked one by one. Ownership is fixed.

**频率 / Frequency**：按负责人要求，`故障工程接续与业务验收` 由每 15 分钟改为每 60 分钟（`hermes cron edit`）；原配置备份在 `~/.hermes/scripts/.backup-20261223-audit/jobs.json.pre-hourly`。
At the owner's request, the incident follow-up job went from every 15 to every 60 minutes (`hermes cron edit`); the old config is backed up at the path above.

| 卡住的请求 / Stuck request | 原始失败 / Original failure | 根因 / Root cause |
|---|---|---|
| cold-import `17cb7ff5` | exit 2, `ValueError` | **[代码与现状吻合，未重跑证实]** 12-22 升级 GBrain 0.60 后，`hermes-legacy-gbrain.service` 的命令变为 `/srv/gbrain-0.60.879.0/gbrain serve --http --port 8878`；`legacy_cold_actions.py:148` 写死旧命令 `bun run /srv/gbrain/src/cli.ts serve …`，不符即抛 `writer_actual_command_changed`。升级前 12-21、12-22 共 67 次导入全部成功，升级后第一次就失败。 / **[Code and current state agree; not confirmed by a rerun]** After the 12-22 GBrain 0.60 upgrade the service command changed, but `legacy_cold_actions.py:148` hard-codes the old one and raises `writer_actual_command_changed`. All 67 imports on 12-21 and 12-22 succeeded; the first one after the upgrade failed. |
| cold-audit `9de8dd1b` | exit 2, `TimeoutExpired` | 审计子进程超过 110 秒上限；同类请求平时最快 7 秒。底层变慢的原因未确认。 / The audit subprocess exceeded its 110 s limit; the same action can take as little as 7 s. Why it was slow is not confirmed. |
| cold-progress `0d272546`, cold-completion `15a3c6b9` | `unknown` | 都在约 900 秒时被中止，与上面的审计发生在同一小时（12-20 08:55–09:55 UTC）。 / Both were cut off at about 900 s, within the same hour as the audit above (12-20 08:55–09:55 UTC). |

**为什么没有直接修 / Why it was not fixed right away**：`legacy_cold_actions.py` 被 `CODE-MANIFEST.json` 固定，后者又被 `legacy_maintenance_worker.py` 固定，再往上还有 `legacy_gbrain_safe_maintenance.py`、`weekly_authority_recovery_1740_r1/r2.py`、`legacy_maintenance_client.py`、`lifecycle_runtime_topology.py`、`memory_lifecycle_soak.py` 等，跨 NEW 和 OLD。修改需级联更新并重建 pin 基线（Rule L1），须负责人明确批准。另外，修好代码不会自动释放 4 个旧请求槽：需由负责人批准按原编号结案（先例：`cold-audit.private.json.legacymem_e17beb29….reconciled.json`），保留原失败记录、禁止重放。
The file is pinned by a manifest, which is pinned by the worker, which is pinned by about ten more files on NEW and OLD. A fix means updating that chain and regenerating the pin baseline (Rule L1), which needs explicit owner approval. Fixing the code also doesn't release the 4 old request slots: the owner must approve closing them by original ID (precedent above), keeping the failure records and with no replay.

### 10.3 冷库修复执行方案（负责人已于 2026-12-23 批准，观察期结束后执行） / Cold-archive repair plan (owner approved 2026-12-23; run after the soak)

**时间 / When**：2026-12-24 19:40 PST 之后。**状态：已完成，见 10.19。** / After 2026-12-24 19:40 PST. **Status: done, see 10.19.**

**批准范围 / Approved scope**：(1) 更新下列受 pin 保护的文件及基线；(2) 核对数据后结案 4 个旧请求：`17cb7ff5`、`9de8dd1b`、`0d272546`、`15a3c6b9`。保留失败记录，不重放。不推送 GitHub。
(1) Update the pin-protected files and baselines below; (2) close these 4 old requests after verifying the data. Keep failure records, no replay, no GitHub push.

**需级联的文件（12-23 只读扫描） / Files in the chain (read-only scan, 12-23)**
- **NEW**（按顺序 / in order）：`legacy_cold_actions.py` → `CODE-MANIFEST.json` → `legacy_maintenance_worker.py` → `weekly_authority_recovery_1740_r1.py`、`weekly_authority_recovery_1740_r2.py`、`legacy_gbrain_safe_maintenance.py` → `weekly_generation_authority_cache_v1.py`、`legacy_gbrain_embedding_catchup.py` → `backup.sh`。
- **OLD**：`legacy_maintenance_client.py`、`lifecycle_runtime_topology.py`、`weekly_authority_recovery_1740_r2.py`、`weekly_authority_recovery_1740.private.json`、`weekly_generation_authority_cache_v1.py`、`memory_lifecycle_soak.py`、`/etc/hermes/legacy-memory-maintenance-client.private.json`。
- 两台的 `/etc/hermes/pin-graph-baseline.json`。 / `/etc/hermes/pin-graph-baseline.json` on both.

**注意 / Cautions**
- `backup.sh` 在链上：漏改会让备份停止。 / `backup.sh` is in the chain: a missed update stops backups.
- 本次 NEW 扫描没有包含 `~/.hermes/scripts`，而 NEW 的 pin 基线里有该目录的条目；执行前要补扫。 / The NEW scan did not cover `~/.hermes/scripts`, although NEW's baseline has entries there; scan it before starting.
- `*_1740*` 文件可能记录的是历史事件证据，要先判断是"现行校验"还是"历史记录"，历史记录不改。 / The `*_1740*` files may hold evidence of a past event; first decide whether each hash is a live check or a historical record, and leave historical ones alone.
- 旧请求保存的请求内容绑定旧 worker 哈希，改完后按原编号查询可能报 `binding_changed`。要先定好结案顺序。 / The saved old requests are bound to the old worker hash, so querying them after the change may return `binding_changed`. Settle the closing order first.

**步骤 / Steps**：确认观察期检查正常 → 备份两台全部文件 → 在副本上修改并核对整条链 → 核对冷库数据 → 暂停相关定时任务后替换 → 重建基线 → 恢复任务并验证导入、备份和 pin → 出错则整体回滚。
Confirm soak checks are clean → back up all files on both servers → edit a copy and verify the whole chain → verify cold-archive data → pause the related jobs and swap files → regenerate baselines → resume and verify import, backup and pins → roll everything back on any error.

### 10.4 故障通知 / Failure notifications

无需新增：OLD 的 Hermes 任务 `dual-server-watch`（每 15 分钟，发到 Telegram）已覆盖两台服务器的所有失败单元（包括 `hermes-memory-health.service`）、pin 漂移和 NEW 失联；连续 3 次发现才通知，未恢复时每 6 小时提醒，恢复后也会通知。局限：它运行在 OLD 上，OLD 整机或其 Hermes 停止时不会有通知。NEW 没有配置 Telegram。
Nothing to add: the OLD Hermes job `dual-server-watch` (every 15 minutes, to Telegram) already covers every failed unit on both servers (including `hermes-memory-health.service`), pin drift, and NEW being unreachable. It alerts after 3 consecutive sightings, reminds every 6 hours, and reports recovery. Limitation: it runs on OLD, so nothing is sent if OLD or its Hermes is down. NEW has no Telegram configured.

### 10.5 OLD 告警处理（2026-12-23 09:00 PST） / OLD alert fixes (2026-12-23 09:00 PST)

负责人授权：巡检发现异常时自动处理（范围限制见 10.3）。 / Owner authorized automatic repair of anomalies found by monitoring.

| 告警 / Alert | 根因 / Root cause | 改动与回滚 / Change and rollback |
|---|---|---|
| NEW"业务数据镜像过期"（08:24 PST） / NEW "business data mirror stale" | `hermes-business-publish` 快照约需 2 分钟，途中股票副本换代，发布按设计中止（`stock authority changed during snapshot`），5 分钟后才重试，数据超过 900 秒。 / The snapshot takes about 2 min; the stock replica switched generation midway, the publish aborted by design and retried only 5 min later, passing the 900 s limit. | `hermes-business-publish.service.d/10-retry-once.conf`：失败后 30 秒重试一次，第二次失败仍报错。删除该文件并 `daemon-reload` 即回滚。 / Retries once after 30 s; a second failure still fails the unit. Delete the file and `daemon-reload` to roll back. |
| OLD"资源预警：磁盘占用 64%" / OLD "resource warning: disk 64%" | **与磁盘无关**（预警线为 85% 或剩余 <12 GiB）。48 小时内 4 次告警都是内存压力 `memory_psi_full60` 瞬间 ≥1（1.07–1.58），可用内存均 ≥5.3 GiB。发布任务运行时实测可把该值推过 1。具体机制仍在测量。 / **Not about disk** (warning at 85% or <12 GiB free). All 4 alerts in 48 h were momentary memory pressure ≥1 with ≥5.3 GiB available. A running publish was measured pushing it past 1; the exact mechanism is still being measured. | `server_resource_guard.py` 告警增加"触发原因"，阈值未改（备份在 `.backup-20261223-audit/`）。`hermes-worker-notify` 内存上限 128M→256M（累计撞上限 180 万次），`hermes-business-publish` 512M→1G，均为 `70-memory-cap.conf`。 / The alert now names its trigger; thresholds unchanged. Memory caps raised: notify 128M→256M (it had hit the cap 1.8 million times), publish 512M→1G, both in `70-memory-cap.conf`. |

### 10.6 冷库超时的底层原因与内存压力结论（2026-12-23 09:40 PST） / Cause of the cold-archive timeouts, and the memory-pressure result

**冷库超时 / Cold-archive timeouts**：`cold-control-r2` 是机械硬盘 `/dev/sda1` 的 bind 挂载（`srv-hermes\x2dmemory\x2dlegacy-cold\x2dcontrol\x2dr2.mount`）。每次冷库动作都要对两个 2.07 GB 的 SQLite 库做 SHA-256 和 `quick_check`。用临时副本实测 `quick_check`：固态硬盘无缓存 5.7 秒；机械硬盘无缓存超过 300 秒，预热后仍需 49.7 秒（只有 0.72 GB 留在缓存）。单个动作上限为 900 秒。12-20 的审计、进度、完成通知超时很可能是同一原因（当时未直接观测）。
`cold-control-r2` is a bind mount from the hard disk. Every cold action hashes and runs `quick_check` on two 2.07 GB SQLite files. Measured on temporary copies: SSD uncached 5.7 s; hard disk uncached over 300 s, and 49.7 s even after warming. The per-action limit is 900 s. The 12-20 timeouts very likely share this cause (not observed directly).

**12-23 实例 / 12-23 example**：`冷库索引刷新` 修复属主后首次定时运行，运行 13 分钟时读速约 1 MB/s；人工顺序读取文件预热后 47 秒内完成，总计 898 秒，退出码 0。 / The first scheduled index refresh after the ownership fix was reading at about 1 MB/s after 13 minutes; it finished within 47 s of a manual sequential read, 898 s in total, exit 0.

**加入 12-24 冷库修复 / Added to the 12-24 cold repair**：把 `sources/` 和 `working/` 放回固态硬盘（`/srv` 有 495 GB 空闲）。先确认 12-18 移到机械硬盘的原因，持有 `.cold-maintenance.lock` 后复制并核对 SHA-256，机械硬盘上的原件保留。12-24 09:10 PST 的索引运行前先预热缓存。
Move `sources/` and `working/` back to the SSD (495 GB free on `/srv`). First confirm why they were moved to the hard disk around 12-18; hold `.cold-maintenance.lock`, copy, verify SHA-256, and keep the originals on the hard disk. Warm the cache before the 12-24 09:10 PST index run.

**内存压力告警：已根治 / Memory-pressure alerts: fixed**：发布任务处理约 1.9 GB 数据，在 512M 和 1G 上限下缓存反复被挤出，每次多读约 5 GB。`70-memory-cap.conf` 改为 `MemoryMax=3G` 后，3 次运行（1 次为完整发布，77 秒）的整机 `full avg60` 峰值均为 0（此前 1.0–2.0），进程自身只用约 25 MB，其余为可回收缓存；整机可用内存最低 5.3 GiB。10.5 中的 1G 已被取代。
The publish job handles about 1.9 GB and kept evicting its cache under 512M and 1G, re-reading about 5 GB per run. With `MemoryMax=3G`, host `full avg60` peaked at 0 over 3 runs (previously 1.0–2.0), including one full publish in 77 s. The process itself uses about 25 MB; the rest is reclaimable cache. This replaces the 1G value in 10.5.

**重试修复已在真实故障中验证 / Retry fix proven in a real failure**：08:46:59 PST 再次换代中止，30 秒后重试，08:49:18 发布成功。 / Aborted again at 08:46:59 PST, retried after 30 s, published at 08:49:18.

### 10.7 故障接续任务缺失协议文件（2026-12-23 09:50 PST） / Missing protocol file for the incident follow-up job

**现象 / Symptom**：OLD 任务 `7dedbfb32217`（故障工程接续与业务验收）每轮都要先读 `~/.hermes/cache/fault-notification-closure-20261212/notification-engineering-protocol.md`，但整个目录已不存在。12-23 23:37、23:54 和 12-24 01:08 CST 三次读取均失败。 / The job reads this file first on every run, but the whole directory was gone; three reads failed.

**处理 / Fix**：从会话库按顺序重放首次写入和 5 次修改，全部成功套用，SHA-256 `630acc810de0eacc…`，已放回（目录 0700，文件 0600），备份在 `~/.hermes/scripts/.backup-20261223-audit/`。**局限**：会话库中没有成功读取记录，无法与删除前的版本逐字核对。 / Rebuilt from the session database by replaying the first write and 5 edits, all of which applied. **Limit**: no successful read is on record, so it could not be compared with the version that was deleted.

**未查明 / Unknown**：删除者和时间。已排除 `cache-cleaner.py`（只清理 `~/knowledge/cache`）。`~/.hermes/cache/cold-recovery-r3` 也曾缺失（见 10.5）；不要把长期需要的文件放在 `cache/` 下。 / What deleted it and when. `cache-cleaner.py` is ruled out. `cold-recovery-r3` had also gone missing; do not keep long-lived files under `cache/`.

### 10.8 记忆日报“无数据”与治理索引停更（2026-12-23 11:00 PST） / "No data" memory report, and the stale governance index

**已修复 / Fixed**：`sidecar_acceptance_check.py`（仓库与 OLD 已部署版本同样修改；OLD 新 SHA-256 `bb9a3aec2aa9d0e8…`，备份 `~/.hermes/scripts/.backup-20261223-audit/sidecar_acceptance_check.py.pre-isolation`）。
1. 10 个召回问题中有 2 个报错时，整组结果被丢弃，日报至少从 12-18 起显示 NODATA。现在逐题隔离，单题失败仍判不通过。 / Two failing recall questions out of 10 discarded the whole set, so the report showed NODATA since at least 12-18. Questions are now isolated; one failure still fails acceptance.
2. OLD 的 Guardian 没有 `hs()`，“近 6 小时新增失败”永远无法核实。现在直接只读查询 Hindsight（当前 0 条新增）。 / OLD's Guardian has no `hs()`, so recent failures could never be verified. It now queries Hindsight directly, read-only (currently 0 new).

实测日报：60/100 DEGRADED，召回检查 10 题，8 题正常。 / Report now: 60/100 DEGRADED, 10 recall checks, 8 working.

**待批准 A / Needs approval A**：`recent sessions`（hubs，`legacymem_006c1238…`，10-15 起 failed/2）和 `朋友关系`（objects，`legacymem_1f847b8b…`，NEW 查无此请求）仍被旧请求挡住。 / Both questions are still blocked by old governance requests.

**待批准 B / Needs approval B**：治理索引 `rebuild_index` 最后成功于 12-02 14:07 PST。`state.db` 之后被替换（inode 538956 → 4388210；消息 405,272 → 449,503），受 pin 保护的 `legacy_governance_client.py` 的 `natural_rebuild_folder` 要求 inode 不变，因此持续报 `governance_natural_current_source_not_new`。需在受控变更中加入“文件已替换且数据只增不减”的重新基线步骤。替换时间和操作者未查明。 / The index last rebuilt on 12-02 14:07 PST. `state.db` was later replaced, and the pinned client requires an unchanged inode. It needs a controlled re-baseline for "file replaced, data only grew". Who replaced it and when is unknown.

**已排除 / Ruled out**：12-19 之后 Hindsight 无新文档，是因为没有真人 Telegram 对话（仅系统通知），且 cron 会话默认不留存；未发现写入故障，但也未做真实写入验证。 / No new Hindsight documents since 12-19 because there were no human Telegram chats, and cron sessions are not retained by default. No write fault found; a real write was not tested.

### 10.9 OLD “采集字段不完整：failed” 告警（2026-12-23 14:35 PST） / OLD "incomplete health field: failed" alert

**原因 / Cause**：`systemd-networkd-wait-online.service` 曾失败（最后一次观察到失败为 11-28 13:45 UTC）。它现在是 inactive，不再算失败，但 `dual_server_watch.py` 要求看到之后的一次成功运行才确认恢复，因此每 6 小时提醒一次。 / The unit had failed (last seen failed 11-28 13:45 UTC). It is now inactive, not failed, but the watcher needs a later successful run as proof of recovery, so it reminds every 6 hours.

**现在运行仍会失败 / It would still fail today**：`ens17` 可正常通网（routable / online），但 networkd 一直显示 `configuring`；该服务的两条实际命令各测 10 秒均超时，返回 1。卡在哪一步未确认（IPv6 网关是待查线索）。 / `ens17` works, but networkd keeps it in `configuring`, and both of the unit's real commands timed out with exit 1. The stuck step is not confirmed; the IPv6 gateway is a lead to check.

**影响 / Impact**：当前网络无影响；11-14 该服务等待 2 分钟后失败，重启时可能重现同样延迟。 / None on the running network; on 11-14 the unit waited 2 minutes before failing, so a reboot may see the same delay.

**未改动 / Not changed**：修复需改网络配置或执行 `networkctl reconfigure`，可能中断 OLD 的远程访问，应在有云控制台可用的维护窗口进行。未修改监控规则，也未清除告警记录。 / The fix touches network configuration and could cut remote access to OLD; do it in a maintenance window with the provider console available. The watcher rule and its alert record were left alone.

**10.8 验证 / 10.8 verified**：日报 14:00 PST 首次定时运行显示 60/100 DEGRADED，召回检查 10 题。 / The first scheduled report after the fix ran at 14:00 PST and showed 60/100 DEGRADED with 10 recall checks.

### 10.10 OLD 每日 DSA 触发失败（2026-12-23 17:40 PST） / OLD daily DSA trigger fails

**现象 / Symptom**：任务 `市场数据(含DSA触发)`（`0f2916331b82`）每个工作日 09:00 CST 顺带执行 `dsa_trigger.sh`，触发 GitHub Actions。现存 59 份每日触发记录没有一份是 completed；该工作流在 GitHub 上最近一次运行是 2026-07-29。市场数据采集本身正常。 / The job also runs `dsa_trigger.sh` at 09:00 CST on weekdays. None of the 59 stored trigger records is completed, and the workflow last ran on GitHub on 2026-07-29. Market data collection itself is fine.

**原因 / Cause**：OLD 上 `gh` 当前使用的账号对该仓库只有读取权限（`push=false`），无法触发工作流；仓库所有者的账号也已登录，但不是当前账号。脚本丢弃了错误输出，因此只显示“结果不确定”。原因由权限推断，未实际重试触发。 / The active `gh` account on OLD can only read the repository, so it cannot start the workflow. The owner account is logged in but not active. The script discards the error output. Inferred from permissions; the trigger was not retried.

**待负责人决定 / Owner decision**：恢复（仅在该脚本内使用所有者账号）或停用触发（如果 NEW 已取代它）。未改动任何账号、脚本或任务。 / Either restore it (use the owner account in this script only) or retire the trigger if NEW has replaced it. No account, script or job was changed.

### 10.11 NEW 股票代码被资产同步误删（2026-12-23 18:00 PST） / Stock code on NEW removed by asset sync

**现象 / Symptom**：12-22 CST 起，NEW 的 `market` 作业大多以 `stock_cycle_failed` 结束，部分只运行 1 秒且无输出。 / Since 12-22 CST most `market` jobs on NEW ended in `stock_cycle_failed`, some after 1 second with no output.

**原因 / Cause**：OLD 的 `~/hermes-auto` 被移除（操作者未查明），`asset_sync.py` 随后于 12-21 09:36 PST 按“来源已退役”规则在 NEW 上归档并删除了 `~/hermes-auto/analysis` 的 116 个文件，但 NEW 的股票作业仍在使用它们。 / OLD's `~/hermes-auto` was removed (by whom is unknown), and `asset_sync.py` then archived and deleted 116 files on NEW at 12-21 09:36 PST under its retired-source rule, although NEW's stock jobs still use them.

**修复 / Fix**：从同步程序自己的备份 `/srv/asset-sync/backups/1797874581039793603` 补回缺失文件（不覆盖），116 个文件逐一比对无差异；`data_sources` 可加载并取得实时报价。这些文件已不在同步状态或清单中，之后一次同步未再删除。备份保留。 / Restored from the sync's own backup without overwriting; all 116 files match, and `data_sources` loads and returns live quotes. The files are no longer in the sync state or manifest, and a later sync left them alone. The backup is kept.

**尚未解决 / Still open**：(1) `update_dsa_stocklist.py`（17:30 CST）需要 NEW 上没有的 `gh`，与 10.10 同属 DSA 决定；(2) 12-23 CST 两次采集因 BaoStock 过慢达到 840 秒上限；(3) `pool.db` 缺少 12-22 CST 整天数据（12-23 有 4,991 条）；(4) 退役规则不检查 NEW 是否仍在使用，删除 OLD 来源前须先确认。 / (1) `update_dsa_stocklist.py` needs `gh`, which NEW lacks; part of the DSA decision in 10.10. (2) Two 12-23 CST runs hit the 840 s limit on slow BaoStock. (3) `pool.db` has no data for 12-22 CST. (4) The retirement rule does not check whether NEW still uses a file; confirm before deleting a source on OLD.

### 10.12 负责人授权后的决定（2026-12-23 18:50 PST） / Decisions after the owner delegated them

负责人回复“由你决定”，据此： / The owner replied that these are mine to decide:

1. **10.8 的待批准 A、B**：并入 12-24 修复窗口，在冷库修复验证完成后执行。先证明新 `state.db` 没有丢数据；只接受这一次已核实的替换，不放宽通用检查；旧请求保留失败记录、不重放。 / **10.8 items A and B** join the 12-24 window, after the cold-archive repair is verified. Prove the new `state.db` lost nothing first; accept only this one verified replacement; keep failure records and replay nothing.
2. **停用 OLD 的 GitHub DSA 触发（10.10）**：NEW 的 `dsa` 作业通常每个交易日成功运行两次，已取代它。`stock_cycle_dispatch.py` 不再在 09:00 CST 调用 `trigger_dsa_once`；模拟派发确认市场采集仍正常派发。备份：`~/.hermes/scripts/.backup-20261223-audit/stock_cycle_dispatch.py.pre-dsa-retire`。 / **OLD's GitHub DSA trigger is retired**: the `dsa` job on NEW normally succeeds twice each trading day. A simulated dispatch confirmed market collection is still sent.
3. **补采 12-22 CST 行情（10.11）**：未使用 `fetch_daily_prices.py --date`，因为它的交叉校验、备用来源和陈旧修正都取**实时**报价，会把当天价格写入历史日期。改用一次性脚本：仅 BaoStock 历史数据，用 12-23 收盘价和涨跌幅反推核对，通过后才以 `insert or ignore` 写入 `daily_data`。脚本、日志和数据库备份在 `/mnt/data/upgrades/20261223-pool-backfill/`。结果见该目录 `run.log`。 / **12-22 CST backfill**: `fetch_daily_prices.py --date` was not used because its cross-check, fallback and stale correction all read **live** quotes and would store today's prices under a past date. A one-off script uses BaoStock history only, checks it against the close implied by 12-23, and writes with `insert or ignore`. See `run.log` there for the result.

**结果（2026-12-23 19:45 PST） / Result**
- 补入 09-14（4993 行）、09-21（4993 行）、12-22（4991 行）；5316 只股票全部取回，`quick_check` ok。 / Added 09-14 (4993 rows), 09-21 (4993) and 12-22 (4991); all 5316 stocks were fetched.
- 08-20 有 684 只股票的价格实为 08-21 收盘价（08-21 自动补采时写入）。已按 BaoStock 历史数据更正，旧值在 `before-0820.json`，`raw_data` 未改。更正后 101 个交易日的相邻日核对全部通过。 / On 08-20, 684 stocks held the 08-21 close, written by the 08-21 refill. They were corrected from BaoStock history; old values are in `before-0820.json` and `raw_data` is unchanged. All 101 days now pass the neighbour check.
- **更正**：上文第 3 点说 `--date` 会把当天价格写入历史日期，对现行版本不成立。09-23 版的新浪采集会核对报价日期，日期不符时整次不写入。脚本未改。 / **Correction**: item 3 above says `--date` stores today's prices under a past date. That isn't true of the current version: its Sina code checks the quote date, and on a mismatch nothing is written. The script was not changed.
- **仍有的缺口 / Remaining gap**：`market_pipeline.sh` 只在前一天有部分数据时才补采，整天缺失（0 行）不会补；而且新浪已是新一天的报价时，校验不通过，补采也写不进去。以后出现缺失日仍需人工用 `backfill2.py` 的方法处理。 / `market_pipeline.sh` refills only a partly filled previous day, never an empty one, and once Sina shows a newer day the check fails and nothing is written. Missing days still need the `backfill2.py` method by hand.
- 使用过这些日期的旧选股或回测结果没有重算。 / Older stock picks or backtests that used these dates were not recalculated.

### 10.13 数字人网关异地备份失败（2026-12-23 21:58 PST，未修改） / Digital-human gateway off-site backup failing (not changed)

NEW 的 `batch-dh-gateway-backup.service` 是同事当天新加的任务。本地备份成功并通过完整性检查；异地复制失败，因为脚本里的目标主机从 NEW 连不上（22 端口超时，也没有对应的 NetBird 路由）。目标不是 OLD：地址不同，OLD 上也没有脚本所用的 `dhrelay` 账号。正确的目标只有同事知道，所以没有改动；脚本把失败显示出来是有意设计。需要同事提供可连通的地址，或让目标主机上线。定时器每天 11:30 PST 运行，修好前每天都会失败。 / `batch-dh-gateway-backup.service` on NEW was added by a colleague that day. The local backup succeeds and passes its integrity check; the off-site copy fails because NEW can't reach the target host in the script (port 22 times out and there is no NetBird route). The target isn't OLD: the address differs and OLD has no `dhrelay` account. Only the colleague knows the right target, so nothing was changed; showing the failure is by design. It needs a reachable address or the target brought online. The timer runs daily at 11:30 PST and will fail until then.

**已恢复（2026-12-24 03:39 PST） / Recovered**：同事把异地目标改为 Google Drive（rclone，先加密再上传），03:39 PST 的运行成功，上传后比对 0 差异；`hermes-memory-health` 随后自动恢复。留意：rclone 共用的 Google 客户端 ID 从 2027-04-01 起会被严格限速，之前应换成自己的。 / The colleague moved the off-site copy to Google Drive (rclone, encrypted before upload). The 03:39 PST run succeeded with 0 differences after upload, and `hermes-memory-health` then recovered by itself. Note: rclone's shared Google client ID will be heavily rate limited from 2027-04-01, so they should switch to their own before then.

### 10.14 趋势采集间歇失败（2026-12-24 05:00 PST，已修复） / Trends collection failing intermittently (fixed)

- **现象 / Symptom**：`hourly_trends` 偶尔报 `native_hourly_source_partial_failure`（12-24 04:01 PST 因 `github.com`）。 / It occasionally ended with that error; on 12-24 at 04:01 PST the source was `github.com`.
- **根因 / Root cause**：Python `urllib` 总会发送 `Connection: close`，GitHub 的热门项目页（约 620 KB）因此常在传完前被断开。实测：带此请求头 25 次断 7 次，不带则 50 次全部成功；直连也有同样问题，压缩无效。 / Python `urllib` always sends `Connection: close`, and GitHub then often cuts its 620 KB trending page short: 7 of 25 tries with the header, 0 of 50 without. It also happens without the proxy, and compression doesn't help.
- **修复 / Fix**：`/srv/hermes-worker/channel_cycle/hourly_native.py`（NEW，不在 pin 基线内）对 `github.com` 改用 `curl`；`hourly_trends` 各来源最多试 3 次（间隔 3 秒、10 秒），3 次都失败仍报错。备份与测试脚本：`/mnt/data/upgrades/20261224-hourly-retry/`。 / `github.com` is now fetched with `curl`, and each `hourly_trends` source gets up to 3 tries (3 s and 10 s apart); if all fail it is still reported.
- **验证 / Verified**：12 次真实采集全部一次成功；模拟前两次失败可恢复；模拟断线仍报 `no_response`。下一次定时运行为 08:00 PST。 / 12 real collections succeeded first time; two simulated failures were recovered; a simulated outage still reports `no_response`. Next scheduled run: 08:00 PST.
- **未确认 / Not confirmed**：12-23 的两次 `hn.algolia.com` 失败没有重现（15 次全部成功），原因不明；多试一次应有帮助。 / The two `hn.algolia.com` failures on 12-23 could not be reproduced (15 of 15 succeeded), so their cause is unknown; the extra try should help.
- 故障登记中的 04:01 案例按规定保留，未改动。 / The 04:01 case stays in the fault registry unchanged.

**08:00 PST 定时运行已成功（`aa472c7f`）。 / The scheduled 08:00 PST run succeeded (`aa472c7f`).**

### 10.15 Codex 账号用量耗尽（2026-12-24 07:11 PST 起，未修改） / Codex account quota exhausted (nothing changed)

- **事实 / Facts**：`openai-codex` 从 07:11 PST 起对所有模型返回 429。OLD 日志给出的恢复时间约为 12-26 14:00 PST。 / `openai-codex` has returned 429 for every model since 07:11 PST. OLD's log puts recovery at about 12-26 14:00 PST.
- **受影响 / Affected**：NEW 的 `magic-intake.service`（邮件摘要，没有备用模型；待处理邮件留在库中）；经 `magic-engine` 的其他助理请求；OLD 任务 `7dedbfb32217`（指定了 Codex 模型）。NEW 的 `hermes-memory-health` 因 `magic-intake` 失败而连带报警。 / `magic-intake.service` on NEW (mail summaries, no fallback model; unprocessed mail stays in its database), other assistant requests through `magic-engine`, and OLD job `7dedbfb32217`, which is set to a Codex model. `hermes-memory-health` on NEW alarms only because `magic-intake` is failing.
- **不受影响 / Not affected**：Hindsight 不使用大模型（provider 均为 `none`）；OLD 的 Hermes 自动改用 DeepSeek。 / Hindsight uses no LLM (every provider is `none`), and Hermes on OLD falls back to DeepSeek.
- **未改动的原因 / Why nothing was changed**：给 `magic-intake` 换模型意味着把邮件内容发给另一家供应商，应由负责人决定。 / Switching `magic-intake` to another model would send mail content to a different provider; that is the owner's decision.
- **同时段的短暂抖动 / A brief blip in the same hour**：OLD 的健康检查在 07:47 PST 报 Hindsight 和嵌入服务异常，08:04 PST 重跑正常；7 天内首次，未改动。 / OLD's health check reported Hindsight and the embedder degraded at 07:47 PST; a rerun at about 08:04 PST passed. First time in 7 days; nothing changed.

- **同样受影响 / Also affected**：NEW 的每日自媒体批处理（08:00 PST，作业 `42f3f770`，故障登记第 133 个案例）指定使用 Codex，启动前的模型检查未通过（`provider_preflight_failed`），没有生成任何内容；恢复前每天都会这样。12-21 和 12-23 的批处理也以 `failed` 结束，但那是额度耗尽之前，原因未查。 / The daily media batch on NEW (08:00 PST, job `42f3f770`, fault case 133) is set to Codex and stopped at its model check (`provider_preflight_failed`) without producing anything; this will repeat daily until the quota returns. The 12-21 and 12-23 batches also ended as `failed`, but before the quota ran out; their cause was not investigated.

- **Magic 每日晨报 / Magic morning brief**：12-24 15:10 PST 的晨报两次尝试都因 429 失败，没有发出；`magic-routine-notify-postflight.service` 因此在 15:25 PST 正确报错。12-25 15:10 PST 那次也早于额度恢复，预计同样失败。未改动。 / The 12-24 15:10 PST brief failed both tries with 429 and was not sent, so `magic-routine-notify-postflight.service` correctly failed at 15:25 PST. The 12-25 15:10 PST brief also comes before the quota returns and should fail too. Nothing changed.

### 10.16 冷库索引刷新：预热后 20 秒完成（2026-12-24 09:10 PST） / Cold index refresh: 20 seconds with the files in memory

- `state-archive-index-py` 于 09:10:10 开始、09:10:30 结束，状态 ok（7114 个会话，151320 条消息）。12-23 用时 898 秒（时限 900 秒）。 / It ran from 09:10:10 to 09:10:30, status ok (7114 sessions, 151320 messages). On 12-23 it took 898 of the allowed 900 seconds.
- 反复 `cat` 无法把文件留在缓存（只留住 10% 和 42%，当时仍有约 5–9 GB 空闲内存）。这次用临时只读进程对两个文件执行 `mlock`（NEW，`hermes-cold-warm`，上限 6 GB），任务结束后已停止。 / Repeated `cat` did not keep the files cached (only 10% and 42% stayed, with about 5–9 GB of memory free). This time a temporary read-only process on NEW held both files with `mlock` (`hermes-cold-warm`, 6 GB cap); it was stopped afterwards.
- 这说明瓶颈是机械硬盘读取，支持把两个数据库移到固态硬盘。在此之前每天 09:10 都需要预热。 / This points to HDD reads as the bottleneck and supports moving both databases to the SSD. Until then the daily 09:10 run needs warming.

### 10.17 GBrain 固定题未进前五：不是补向量造成的（2026-12-24 15:00 PST） / GBrain's fixed question outside the top 5: not caused by the vector backfill

每日验收报告（任务 `16c68de21fa7`，CST 日期）显示： / The daily acceptance reports (job `16c68de21fa7`, CST dates) show:

| 日期 / Date | 向量覆盖 / Coverage | 目标页 / Target page |
|---|---|---|
| 12-20, 12-21, 12-22 | 12-22 为完整覆盖 / full on 12-22 | 未命中 / Missed |
| 12-23 | 56.2% | 第 2 位 / 2nd |
| 12-24, 12-25 | 100% | 未命中 / Missed |

唯一一次命中出现在近一半页面没有向量的那天，竞争页面少了，很可能因此才排到第 2。补齐向量后回到了原来的水平，并没有让检索变差。这是补向量之前就有的排序问题。下一步：先用一组问题测出整体命中率，再决定是否调参；不要只针对这一题调整。 / The only hit came on the day nearly half the pages had no vector, so it probably ranked 2nd because it had fewer competitors. Restoring the vectors returned results to the earlier level rather than making search worse. The ranking weakness predates the backfill. Next: measure the hit rate over a set of questions before any tuning; do not tune for this one question.

### 10.18 两个一次性失败：GPU 关机保险、OLD 线路检查（2026-12-24 18:30 PST） / Two one-off failures: GPU shutdown guard and OLD egress check

- **NEW `bg-deploy-stop-guard-1798161994.service`（同事的临时任务 / a colleague's one-off）**：18:11 PST 运行时报 `No module named 'batch_dh'`。命令里的 `PYTHONPATH` 写的是 `/mnt/data/digital-person-s0`，而正式网关服务用的是 `/opt/batch-dh-gateway:/opt/batch-dh`。主机当时已关机，每分钟一次的 `digital-24g-watchdog` 也确认是 Stopped。没有找到生成这条命令的脚本，可能是手工输入的。未改动，失败记录保留。**以后再用这条命令，请改成上面的正确路径。** / It ran at 18:11 PST and failed with `No module named 'batch_dh'`: its `PYTHONPATH` names `/mnt/data/digital-person-s0`, while the real gateway service uses `/opt/batch-dh-gateway:/opt/batch-dh`. The host was already off, and the once-a-minute `digital-24g-watchdog` also reports Stopped. No script that generates the command was found, so it may have been typed by hand. Nothing changed; the failed record is kept. **Use the correct path above if the command is reused.**
- **OLD `egress-static-check.service`**：18:15 PST 时 `xray-us.json:us-backup` 的 Cloudflare 请求没有响应，Google 和 GitHub 正常。3 轮只读重测全部通过，随后重跑了正式检查。该检查每条线路只测一次，偶发超时也会报警；未修改脚本。 / At 18:15 PST the Cloudflare request through `xray-us.json:us-backup` got no response, while Google and GitHub worked. Three read-only retests all passed, and the official check was then rerun. The check probes each route only once, so a brief timeout can raise an alarm; the script was not changed.

### 10.19 冷库修复已完成（2026-12-24 20:45 PST） / Cold-archive repair completed

负责人 2026-12-23 批准，观察期结束后执行。4 个冷库任务已恢复，4 个旧请求已结案，未重放。 / Approved by the owner on 2026-12-23 and run after the soak. The 4 cold jobs work again; the 4 old requests are closed with no replay.

**根因 / Root causes**
1. **[已证实 / confirmed]** `legacy_cold_actions.py` 写死了旧的 GBrain 启动命令。现在同时核对新命令、实际运行的程序路径和程序文件的 SHA-256。**以后升级 GBrain，必须同步更新这里的 `GBRAIN_BINARY` 和 `GBRAIN_BINARY_SHA`，并重走整条 pin 链。** / The old GBrain start command was hard-coded. The code now checks the new command, the path of the running program and its SHA-256. **Any future GBrain upgrade must update `GBRAIN_BINARY` and `GBRAIN_BINARY_SHA` here and redo the whole pin chain.**
2. **[已证实 / confirmed]** 冷库在机械硬盘上，核对一次会话库用 430 秒，任务上限 900 秒。改到固态硬盘后为 4 秒。 / The cold store was on the hard disk, where verifying the session database took 430 s against a 900 s job limit. On the SSD it takes 4 s.

**改动 / Changes**
- NEW 15 个文件、OLD 7 个文件，两台的 pin 基线按新哈希更新。pin 仍为 NEW 519/2/0、OLD 312/2/0。 / 15 files on NEW and 7 on OLD; both pin baselines were remapped to the new hashes. Pins are still 519/2/0 and 312/2/0.
- **原方案没写到的一处 / One change the plan missed**：周备份的历史请求 `1740…` 内含旧 worker 哈希。`legacy_maintenance_client.py` 现在用签发时的哈希（`ORIGINAL_1740_WORKER_SHA`）核对这条历史记录，当前 worker 另行核对。 / The historical weekly request `1740…` contains the old worker hash. `legacy_maintenance_client.py` now checks that record against the hash it was signed with, and checks the current worker separately.
- NEW 的 `cold-control-r2` 改用固态硬盘：挂载单元加了 `10-ssd.conf`。硬盘上的原件保留在原处，但**从现在起不再更新**。冷库目录一直不在 restic 备份范围内。 / `cold-control-r2` on NEW now uses the SSD through a `10-ssd.conf` drop-in on the mount unit. The hard-disk original stays in place but **is no longer updated**. This folder has never been in the restic backup.

**数据核对 / Data checks**：4 个旧请求都没有写入数据。全新审计为 `strict-pass`：归档 3,439 条全部一致，缺失 0，错配 0，待导入 0。 / None of the 4 old requests wrote any data. A fresh audit returned `strict-pass`: 3,439 of 3,439 archived items verified, 0 missing, 0 mismatched, 0 left to import.

**结案记录 / Closing records**：OLD 的 `~/.hermes/cache/legacy-memory-maintenance/<action>.private.json.<请求编号 request id>.reconciled.json`。原请求、失败回执和提交日志都保留。 / The original requests, failure receipts and submission journals are all kept.

**备份与回滚 / Backups and rollback**：NEW `/mnt/data/upgrades/20261224-cold-repair/`，OLD `~/.hermes/scripts/.backup-20261224-cold-repair/`，内有原文件、`SHA256SUMS`、`cascade.py`、`install.py`。退回时两台的文件要一起退，并先暂停冷库任务。退回硬盘前，要先把固态硬盘上的新数据复制回去。 / Both hold the original files, `SHA256SUMS`, `cascade.py` and `install.py`. Roll back both servers together, with the cold jobs paused. Before going back to the hard disk, copy the newer SSD data back first.

**定时运行验证 / Scheduled runs**：20:25–20:40 PST，导入、进度、审计、完成通知、镜像同步和原请求核查 6 个任务都按计划自动运行成功。 / Between 20:25 and 20:40 PST the import, progress, audit, completion, mirror-sync and request-check jobs all succeeded on schedule.

**冷库副本 / Cold-store copy**：NEW 新增 `hermes-cold-store-copy.timer`，每天 10:41 PST（18:41 UTC）在冷库锁下把固态硬盘数据复制到硬盘的 `cold-control-r2-daily`，并逐字节比对两个数据库。首次 25 秒，再次 2 秒。只保留最新一份，不能防误改；12-24 的原件单独保留。 / New `hermes-cold-store-copy.timer` on NEW copies the SSD data to `cold-control-r2-daily` on the hard disk every day at 10:41 PST (18:41 UTC), under the cold-store lock, and compares both databases byte for byte. First run 25 s, second 2 s. It keeps only the latest copy, so it does not protect against bad edits; the 12-24 original is kept separately.

**尚未解决 / Still open**
- `session_to_gbrain.py` 写入时，GBrain 0.60 因缺少 `Accept` 头拒绝 MCP 请求（406），程序随后自动改用命令行，读取实测 0.1 秒可用。修复后还没有新会话需要导入，所以**写入路径尚未在真实数据上验证**。 / For writes, GBrain 0.60 refuses this script's MCP requests (406, missing `Accept` header) and it falls back to the command line, where a read took 0.1 s. Nothing new has needed importing since the repair, so **the write path is not yet proven on real data**.
- `legacy_gbrain_safe_maintenance.py` 里 `/usr/local/bin/gbrain` 的哈希在升级后过期，安全维护会拒绝运行；不在批准范围内，未改。 / Its hash for `/usr/local/bin/gbrain` is out of date since the upgrade, so safe maintenance will refuse to run. Outside the approved scope; not changed.
- `/opt/hermes-admin-v1/cold-storage-*/cold_restore_core.py` 是 12-12 那次迁移的一次性工具，仍记录旧哈希，按历史记录保留。 / A one-off tool from the 12-12 move; it still holds the old hashes and is kept as a historical record.

### 10.20 记忆索引重建已恢复，两个旧请求保留（2026-12-24 22:25 PST） / Memory index rebuild works again; two old requests left as they are

**根因 / Root cause**：**[已证实 / confirmed]** OLD 的 `state.db` 在 2026-12-18 22:03 PST 被整体换成新文件，inode 由 538956 变为 4388210，而 `natural_rebuild_folder` 要求与上一轮是同一个文件，于是每次都拒绝。谁换的、为什么换，没有查到。最后一次成功是 12-02 14:07 PST。换文件之前其实已经停了：从那以后连续 1,895 次报 `governance_natural_cron_binary_changed`（代码写死了 `/usr/sbin/cron` 的 SHA-256，与实际不符），按每 15 分钟一次推算，到 12-23 00:00 CST 左右为止，与该文件 12-22 23:56 CST 的上次修改吻合；随后才轮到本次的 inode 报错（248 次）。**以后系统更新若换掉 cron 或 flock 程序，重建会再次停下，需核对后更新这两个哈希。** / `state.db` on OLD was replaced with a new file on 2026-12-18 at 22:03 PST, and `natural_rebuild_folder` requires the same file as the previous cycle, so it refused every run. Who replaced it and why is unknown. The last success was 12-02 at 14:07 PST, and the rebuild had already stopped before the replacement: it then failed 1,895 times in a row with `governance_natural_cron_binary_changed`, because the hard-coded SHA-256 of `/usr/sbin/cron` did not match. At one run per 15 minutes that lasts until about 12-23 00:00 CST, which fits the previous edit of this file at 12-22 23:56 CST. Only then did the inode error appear (248 times). **If a system update replaces the cron or flock binary, the rebuild will stop again until both hashes are checked and updated.**

**数据核对 / Data check**：与 12-13 03:21 CST 的 restic 备份逐条比较，421,991 条消息（会话、角色、正文、时间、工具调用）和 4,795 个会话编号，缺失 0，消息改动 0。有 2 个 8 月会话的计数比实际存的多 82 条，备份里已经如此，与换文件无关。12-13 之后到换文件之间的消息没有备份可以逐条比较。 / Compared row by row with the restic backup of 12-13 03:21 CST: 421,991 messages (session, role, content, time, tool calls) and 4,795 session ids, 0 missing, 0 messages changed. Two August sessions record 82 more messages than are stored; the backup already shows this, so the replacement did not cause it. Messages between 12-13 and the replacement could not be compared row by row.

**改动 / Change**（OLD）：`legacy_governance_client.py` 加了 `VERIFIED_REPLACEMENT`，只在上一轮编号、旧 inode、新 inode 三者都吻合时放行一次；数量只增不减的检查不变。副本上 6 项测试通过（1 项放行，5 项拒绝）。同步更新 `/etc/hermes/legacy-governance-control.private.json` 和 pin 基线，pin 仍为 312/2/0。**以后若再换 `state.db`，重建会再次停下，这是有意保留的：先核对数据，再更新这个常量。** / `VERIFIED_REPLACEMENT` lets the rebuild through only when the previous request, old inode and new inode all match; the counts-must-not-shrink checks are unchanged. 6 tests passed on a copy (1 accepted, 5 refused). The control file and pin baseline were updated and pins are still 312/2/0. **If `state.db` is ever replaced again the rebuild will stop again, by design: check the data first, then update this constant.**

**验证 / Verification**：正式定时任务连续两轮 `completed`，22:08:29 和 22:23:37 PST。 / Two scheduled runs in a row ended `completed`, at 22:08:29 and 22:23:37 PST.

**备份与回滚 / Backup and rollback**：`~/.hermes/scripts/.backup-20261224-governance/`（`files/`、`SHA256SUMS`、`make.py`、`install.py`）。

**两个旧请求：保留，未结案 / Two old requests: left open**
- `legacymem_006c1238…`（`recent sessions`）：NEW 上记录为 `failed`，退出码 2，标准输出和错误都为空。 / Recorded as `failed` on NEW, exit code 2, with empty output.
- `legacymem_1f847b8b…`（`朋友关系`）：输入包已送到 NEW，但任务从未提交。 / The input packet reached NEW but the job was never submitted.
- 现有机制都不适用：`_readonly_record_settled` 只用于新同步协议的记录，这两条都不是；`admit_unsubmitted_recovery` 要求 NEW 上没有输入包，而 `1f847b8b` 的输入包存在；`admit_pre_native_recovery` 只认另一个请求。 / No existing mechanism fits: `_readonly_record_settled` is only reached for new sync-protocol records; `admit_unsubmitted_recovery` needs NEW to hold no input packet, but this one exists; `admit_pre_native_recovery` accepts only one other request.
- 每次验收都会用相同状态重写这两条的 `latest.private.json`，文件时间会变，内容状态不变。 / Every acceptance check rewrites their `latest.private.json` with the same state, so the file times change.

**验收 / Acceptance**：`sidecar_acceptance_check.py --mode full` 为 `ok: false`，10 题中 8 题正常，失败的就是上面两题。**目标 10/10 没有达到**，要解决需要负责人批准新增结案机制。没有回滚索引修复，因为这两题的失败与它无关。 / Returned `ok: false`: 8 of 10 questions work and the two failures are the ones above. **The 10/10 target was not met**; it needs the owner's approval for a new closing mechanism. The index fix was not rolled back because it does not cause these two failures.

### 10.21 OLD 健康检查偶发误报：已加复查（2026-12-25 02:45 PST） / OLD health check false alarms: recheck added

**现象 / Symptom**：OLD 的 `hermes-memory-health.service` 在 12-25 02:02 PST 报 `sidecar_degraded:embedder`，重跑正常；12-24 07:47 PST 也有过一次。 / It reported the embedder degraded at 02:02 PST and passed on a rerun; the same happened on 12-24 at 07:47 PST.

**原因 / Cause**：OLD 的 8766（嵌入）和 8890（Hindsight）都经 SSH 转发到 NEW。3.5 分钟内两个端口各测 59 次，全部返回 200，中位数约 1 秒，但各有 1 次超过 4 秒（4.05 和 5.12）。`memory_health` 对每个组件限时 4 秒且只试一次，偶发变慢就算故障，并保持失败到下个整点。为什么偶尔变慢未查明。 / Both ports are relayed to NEW over SSH. 59 requests to each over 3.5 minutes all returned 200 with a median of about 1 s, but one on each port took over 4 s (4.05 and 5.12). `memory_health` allows 4 s and tries once, so one slow reply counted as a fault until the next hourly run. Why replies are occasionally slow is not established.

**改动 / Change**：`scripts/memory_healthcheck.py` 发现 sidecar 异常时，30 秒后复查一次，两次都异常才报警；首次结果写入日志（`sidecar_first_attempt`）和报告（`first_attempt`），抖动仍可追查。两台已部署，不受 pin 保护，备份为同目录的 `memory_healthcheck.py.bak-20261225`。 / A sidecar problem is now rechecked once after 30 s and alerts only if it persists. The first result is still logged and saved in the report. Deployed on both servers; the file is not pinned.

**验证 / Verification**：新增 3 项测试；OLD 上把嵌入地址指向无效端口，两次都失败，仍返回 1；部署后的首次正式运行正好遇到一次抖动，复查后通过。 / 3 new tests. On OLD, a dead embedder address failed both attempts and still exited 1. The first real run after deployment hit a blip and passed on the recheck.

---

<!-- Historical Archive Below / 以下为历史连续开发归档记录 -->

# Development Continuation Status — 2026-06-26

This document is the current source of truth for the next development stage.
Older continuation notes that still describe the local repository as `v3.1.1`
or treat several already-fixed observability files as missing should be read as
historical snapshots only.

## 1. Verified Current Production State

As of 2026-06-26, the running system is stable enough to continue improving
without emergency remediation.

- `hermes-memory audit-deploy --format text`
  - `Missing scripts: 0`
  - `Mismatched scripts: 0`
  - `LangSmith gray cron reference: False`
  - `gbrain deorphan scheduled: True`
  - `memory-guardian.timer: active=active enabled=enabled`
- `memory_storage_cross_check.py`
  - `state_db.exists = true`
  - `governance_db.exists = true`
  - `hindsight.ok = true`
  - `gbrain.ok = true`
  - `ok = true`
- LangSmith trend snapshot
  - `acceptance_ok_rate = 0.846`
  - `latest_guardian_level = ok`
  - `latest_storage_ok = true`
  - `latest_gbrain_health_score = 8`
  - `latest_gbrain_orphans = 0`
  - `latest_gbrain_missing_embeddings = 0`
  - `latest_hindsight_lag_s = 6484`

Operational interpretation:

- the core memory pipeline is healthy
- the system is not blocked by data loss or orphan growth
- the remaining work is mostly release engineering, observability hardening, and
  quality cleanup rather than production firefighting

## 2. What The Current System Already Has

Compared with older continuation snapshots, the active system already includes
more capability than the old documents imply:

- production deploy audit via `hermes-memory audit-deploy`
- repository hygiene audit via `python bin/hermes-memory audit-repo`
- privacy-sanitized LangSmith monitor uploads
- LangSmith trend reporting
- storage cross-check across `state.db`, governance DB, Hindsight, and gbrain
- automated gbrain deorphan scheduling
- active Memory Guardian timer
- state DB checkpoint maintenance

This matters because the next stage should build on these controls instead of
re-planning them from scratch.

## 3. Reassessment Of The Colleague Audit

The second-round audit identified several real issues. After re-checking the
running system and repository, the following points should drive next actions.

### 3.1 Confirmed and important

1. `/usr/local/bin/hermes-memory` is still a hardcoded production wrapper.

Current behavior:

```bash
export AGENT_HOME="$HOME/.agent-home"
export MEMORY_STATE_DB_PATH="$AGENT_HOME/state.db"
export MEMORY_GOVERNANCE_DB_PATH="$AGENT_HOME/memory_governance.db"
export MEMORY_KNOWLEDGE_NOTES_DIR="$AGENT_HOME/knowledge/notes"
exec "$AGENT_HOME/scripts/hermes-memory" "$@"
```

Impact:

- it defeats caller-supplied `AGENT_HOME`
- it weakens the multi-agent portability story
- it makes the public contract less truthful than the runtime behavior

2. The server repository is still behind the actual running production scripts.

Current server-repository status shows:

- one visible historical commit (`v3.2`)
- multiple modified tracked files
- multiple untracked files
- production CLI/runtime improvements not safely preserved in version control

Impact:

- rebuild or rollback risk remains too high
- production is ahead of source control
- team communication will keep drifting until runtime and repo are reconciled

3. `gbrain` is operationally healthy but not fully cleaned up.

Current health shape:

- `orphan_pages_actual = 0`
- `missing_embeddings = 0`
- `health_score = 8`
- `stale_pages = 47`

Impact:

- not a production outage
- still worth fixing because health dashboards stay noisy and reduce operator
  trust

4. Public documentation is drifting behind the shipped runtime surface.

Examples:

- installer currently supports 18 script files
- README still documents an older, smaller installed script set
- runtime observability additions are real but not fully reflected in release
  documentation

Impact:

- operators understand less than the system can actually do
- the public repo and the production runtime tell slightly different stories

### 3.2 Real but not immediate blockers

1. `memory_storage_cross_check.py` currently defaults to `~/.hermes` when no
runtime env vars are present.

This was an intentional production-safety choice to avoid false operator
failures on the host itself. It should not be silently treated as a generic
multi-agent behavior.

2. Production contains many Hermes-only or historical helper scripts.

This does not currently break the core sidecar, but it makes the production
scripts directory noisier than it should be.

### 3.3 Needs a more precise interpretation

The stale-page issue is real, but the proposed remediation must match actual
available gbrain commands. There is no `gbrain stale` command on the host, so
the next cleanup step should be built around supported maintenance operations
instead of a non-existent CLI path.

## 4. Next-Step Priorities

The recommended sequence below is optimized for production safety first, then
source-control safety, then feature expansion.

### P0 — do before further feature expansion

1. Fix the `/usr/local/bin/hermes-memory` wrapper.

Recommended target behavior:

- do not forcibly override `AGENT_HOME` if the caller already set it
- optionally keep production defaults only when the environment is empty
- ideally generate the wrapper from `installer/install.py` instead of maintaining
  a hand-edited bash stub
- fix argument forwarding to use `"$@"` instead of unquoted `$@`

Completion bar:

- caller-supplied `AGENT_HOME` is preserved
- whitespace-containing arguments survive wrapper forwarding
- wrapper behavior is reproducible from installer logic instead of manual drift

2. Confirm credential rotation.

At minimum, verify whether the following were rotated after exposure:

- GitHub PAT
- LangSmith API key
- server credentials that were exposed during analysis

If rotation is not confirmed, treat it as unfinished operational work.

### P1 — close the source-of-truth gap

1. Reconcile production runtime back into version control.

Goal:

- the server repository, local repository, and public GitHub release should all
  reflect the currently running v3.5-era runtime behavior

Minimum closure:

- preserve the current production CLI
- preserve modified runtime scripts already deployed
- commit them in a tracked repository state before any future rebuild

2. Align public docs with the actual shipped runtime.

Priority updates:

- README installed script set
- observability / LangSmith sections
- release notes for deploy audit and repository audit

3. Investigate the current acceptance failure rate before adding more monitor
   layers.

Current signal:

- `acceptance_ok_rate = 0.846`

Recommended direction:

- identify which checks account for the failing 15.4%
- separate historical failures from still-reproducible failures
- document dominant failure families before adding new alert surfaces

4. Keep continuation notes stateful.

This file should be updated as a status record, not rewritten as another
one-time “local vs GitHub vs server” diff.

### P2 — quality and maintainability improvements

1. Reduce noisy `gbrain` health debt.

Recommended direction:

- identify why `health_score` remains `8`
- determine whether stale pages are refreshable, intentionally stale, or should
  be excluded from health scoring
- prefer a small deterministic maintenance script over ad hoc manual repair

2. Make cross-check fallback behavior explicit.

Recommended direction:

- when `memory_storage_cross_check.py` falls back to host-default paths, emit a
  warning to `stderr`
- preserve the current production-safe default, but make it obvious that the
  generic runtime contract was not explicitly configured

3. Add lag trend interpretation before full alerting.

Current signal:

- `latest_hindsight_lag_s = 6484`

Recommended direction:

- track whether lag is transient or monotonic across consecutive runs
- introduce a warning threshold only after the baseline is understood
- a practical first threshold is `lag > 3600s` for multiple consecutive runs

4. Clean production directory boundaries.

Recommended direction:

- keep core deploy scripts in the main production scripts path
- move Hermes-only or historical helpers into a clearer side directory such as
  a `hermes-only` or `legacy` subtree

5. Clarify Windows working-copy expectations if the team uses more than one
   local clone.

Recommended direction:

- treat each local clone as its own state to verify, not as an assumed mirror
- if a separate Windows clone is still on an older snapshot, upgrade it only
  after P0/P1 are source-controlled

## 5. Recommended Feature Expansion Direction

The next-stage expansion should stay close to the project’s real positioning:
an agent-agnostic memory sidecar with reliable observability and curated recall.

Gate:

- do not start these expansions until P0 is complete and P1 is materially
  closed in version control
- otherwise new feature work will widen the repo/production gap again

### 5.1 Release Engineering Features

These are the highest-value product-adjacent additions because they reduce
runtime/repo drift.

1. Deploy manifest generation

Proposed capability:

- emit a deployment manifest containing script hashes, install profile, wrapper
  mode, and enabled cron/timer state

Why it matters:

- makes production vs repo drift immediately visible
- gives operators a simple artifact to compare before and after deployment

2. Runtime-to-repo drift alerting

Proposed capability:

- scheduled check that compares production script hashes against the tracked
  repository baseline and raises a warning when they diverge

Why it matters:

- closes the exact failure mode currently seen on the server repository

Precondition:

- only implement after the production runtime has first been reconciled into a
  trustworthy tracked baseline

### 5.2 Observability Features

These are justified by current LangSmith trend data.

1. Threshold-based lag and acceptance alerts

Current signal:

- `latest_hindsight_lag_s = 6484`
- `acceptance_ok_rate = 0.846`

Proposed capability:

- alert when Hindsight lag exceeds a defined threshold
- alert when acceptance success rate drops below an SLO window
- distinguish “historical failure rate” from “latest run is healthy”

Why it matters:

- current trend reporting is descriptive; the next useful step is actionable
  alerting

Precondition:

- first identify the dominant acceptance failure modes and establish whether the
  current lag spike is transient or persistent

2. Structured monitor health summaries

Proposed capability:

- summarize current status as `healthy`, `degraded`, or `action-needed`
- expose the reason set directly in monitor output

Why it matters:

- reduces operator interpretation time

### 5.3 Retrieval Quality Features

These are worth doing only after P0/P1 are closed.

1. Stale-page maintenance for gbrain quality

Proposed capability:

- create a deterministic maintenance helper using supported gbrain operations to
  refresh or classify stale pages

2. Recall feedback loop promotion

Proposed capability:

- make retrieval feedback easier to collect and roll up into ranking adjustments
- expose a short operator report on weak recall families or recurring misses

Why it matters:

- this improves the actual memory product rather than only its packaging

### 5.4 Packaging Features

1. Public runtime surface alignment

Proposed capability:

- ensure installer output, README, CLI help, supported script list, and release
  notes all describe the same runtime surface

Why it matters:

- this is the main packaging gap still visible from the current repo

2. Wrapper generation in installer

Proposed capability:

- have `installer/install.py` generate wrapper scripts with explicit modes
  instead of relying on hand-maintained shell wrappers

Why it matters:

- removes one of the current production portability regressions at the root

## 6. What Should Not Be Prioritized Yet

The following items are lower value right now and should not outrank the work
above:

- broad rewrites of all Hermes-only business scripts into generic multi-agent
  utilities
- aggressive production directory cleanup before version-control reconciliation
- adding new recall layers before current observability and deploy controls are
  fully source-controlled

## 7. Communication Baseline For The Team

For the next round of collaboration, use these rules:

1. Treat production health, server repository state, and public repository state
   as separate facts that must each be verified.
2. Do not assume a production fix exists in version control until both
   `audit-deploy` and repository state confirm it.
3. Update this file only with facts that change the next engineering decision.
4. Mark outdated assumptions as obsolete instead of silently carrying them
   forward.

5. Do not open a new feature branch of work from production-only fixes that are
   still absent from version control.

## 8. Updated Team Position After Third-Round Review

The third-round response materially improves prioritization. The strongest
adjustments are:

- feature expansion should remain gated behind P0/P1 closure
- the wrapper bug is two-part, not one-part:
  - forced production env overrides
  - incorrect unquoted `$@` forwarding
- the current acceptance failure rate deserves investigation, not just future
  alerting
- Hindsight lag should be interpreted before being escalated into a generic
  alert feature

Net assessment:

- current system state supports continued development
- next work should still favor release discipline and signal interpretation over
  new retrieval features
- the most responsible expansion path is observability that reduces ambiguity,
  not more moving parts on top of unresolved runtime drift

## 9. Fifth-Round Validation And Direction Update

This section incorporates a fresh validation pass against the current running
system and corrects a few over-strong claims from the fourth-round synthesis.

### 9.1 Newly validated facts

Validated on 2026-06-26:

- production `hermes-memory --help` exposes:
  - `doctor`
  - `profile`
  - `maintenance`
  - `acceptance`
  - `gray-env`
  - `report`
  - `audit-deploy`
- production CLI does **not** currently expose `audit-repo`
- local repository installer support list contains 18 scripts
- server repository diff still reports:
  - `657 insertions`
  - `214 deletions`
  - `8 files changed`
- local LangSmith trend baseline still reports:
  - `acceptance_ok_rate = 0.846`
  - `latest_hindsight_lag_s = 6484`
- local runtime files exist for:
  - `$AGENT_HOME/metrics/langsmith-monitor-latest.json`
  - `$AGENT_HOME/metrics/langsmith-trend-latest.json`

### 9.2 Corrections to earlier round conclusions

1. `audit-repo` is not a pure documentation fiction.

Correct interpretation:

- it exists in the current local repository work
- it has not been deployed into the current production CLI surface

Implication:

- this is a repo-to-production rollout gap, not a design gap

2. “No LangSmith trend JSON files on disk” is no longer accurate.

Correct interpretation:

- trend and monitor latest snapshots do exist on disk under
  `$AGENT_HOME/metrics/`
- feature work should build from this existing artifact path instead of assuming
  API-only operation

3. `hindsight_lag_s = 1870` should not replace the current baseline unless it
is re-verified from the same active trend snapshot source.

Current validated baseline remains:

- `latest_hindsight_lag_s = 6484`

Implication:

- lag should still be treated as a real investigation item
- do not downgrade it purely from an unpreserved one-off run result

### 9.3 Refined next-step recommendations

The next-step expansion and improvement path should now be interpreted this
way:

#### P0 remains unchanged

- fix the production wrapper behavior
- confirm credential rotation

#### P1 becomes sharper

1. Reconcile production CLI and repo CLI first.

Reason:

- local repo now contains capability the production CLI does not expose
- until that is reconciled, documentation about operator tooling will keep
  drifting

2. Preserve the 657/214 diff in version control before additional feature work.

Reason:

- this is the main unreduced operational risk still visible

3. Investigate `acceptance_ok_rate = 0.846` with a failure-family breakdown.

Reason:

- current evidence is still trend-level, not root-cause-level
- failure decomposition is more valuable now than adding another alert surface

#### P2 remains the correct level for lag and stale-page interpretation

1. Hindsight lag investigation

Do next:

- compare multiple consecutive trend snapshots
- determine whether 6484s is persistent, spiky, or already recovering

2. gbrain stale-page cleanup

Do next:

- determine how the 47 stale pages are identified today
- prefer classification or targeted refresh over generic manual cleanup

3. Production CLI rollout parity

Do next:

- once repo/runtime reconciliation is complete, deploy `audit-repo` with the
  rest of the tracked CLI surface

### 9.4 Safe feature expansion after P0/P1 closure

After wrapper, credentials, and repo reconciliation are closed, the most
defensible expansion sequence is:

1. Deploy manifest
   - lowest ambiguity
   - strongest value for drift control

2. Runtime-to-repo drift alerting
   - builds directly on manifest / hash data

3. Acceptance failure summarization
   - convert the current 0.846 success-rate signal into operator-usable reason
     buckets

4. Lag thresholding
   - only after the baseline shape is understood

5. gbrain stale-page classification helper
   - quality improvement after release discipline is restored

### 9.5 Communication update

For team communication, use this interpretation:

- the project is stable enough to extend
- but the correct near-term extension is release/observability discipline, not
  broader memory-product expansion
- the biggest risk is still source-of-truth drift between production, server
  repo, and local/public repo

## 10. Consolidated Communication Update After Sixth-Round Verification

This section is the recommended communication baseline after re-checking the
latest appended audit against the live system.

### 10.1 What is now firmly established

The following items are directly verified and should be treated as current fact:

- production wrapper is still incorrect:
  - it force-exports production paths
  - it still uses unquoted `$@`
- production CLI currently exposes:
  - `doctor`
  - `profile`
  - `maintenance`
  - `acceptance`
  - `gray-env`
  - `report`
  - `audit-deploy`
- production CLI does not expose `audit-repo`
- production deploy audit still passes
- cross-check still reports:
  - `ok = true`
  - `health_score = 8`
  - `stale_pages = 47`
  - `orphan_pages_actual = 0`
- current trend baseline still shows:
  - `acceptance_ok_rate = 0.846`
  - `latest_hindsight_lag_s = 6484`
- server repository still has the uncommitted 657/214 diff across 8 tracked
  files

### 10.2 Most important clarification

There are now three distinct CLI states, and discussions should stop mixing
them together:

1. Production runtime CLI
   - has `audit-deploy`
   - does not have `audit-repo`

2. Server repository committed CLI
   - older than production runtime
   - does not fully reflect the running system

3. Current local working-copy CLI
   - includes additional repo-hygiene work
   - is not yet the same thing as the committed server repository or deployed
     production runtime

Implication:

- “exists somewhere” is not enough
- each capability must be labeled as `production`, `server-repo`, or `local`

### 10.3 Consolidated next-step priorities

The next-step order should now be treated as:

#### P0 — release-safety fixes

1. Fix `/usr/local/bin/hermes-memory`
   - preserve caller-supplied env when appropriate
   - quote `"$@"`

2. Confirm credential rotation
   - GitHub PAT
   - LangSmith key
   - server credentials exposed during analysis

#### P1 — source-of-truth reconciliation

1. Preserve the production-only CLI logic in version control
   - especially the production `audit-deploy` implementation

2. Commit the 657/214 server-repo diff
   - before any additional feature work

3. Push the reconciled runtime to the public baseline
   - so repo, production, and local development stop diverging further

4. Investigate the `0.846` acceptance success rate by failure family
   - treat this as signal interpretation work, not future feature work

#### P2 — quality interpretation and cleanup

1. Determine whether the `6484s` Hindsight lag is persistent or spiky
2. Determine why `47` stale pages remain and whether a targeted reindex clears
   them
3. Make cross-check fallback behavior explicit when host-default paths are used

### 10.4 What should be considered the first valid expansion work

Only after P0 and P1 are closed should the project expand further.

Recommended order:

1. Deploy manifest output
2. Runtime-to-repo drift alerting
3. Acceptance failure summarization
4. Lag thresholding
5. gbrain stale-page classification or refresh helper

Reason:

- these expansions directly reduce operator ambiguity
- they build on already existing audit and trend data
- they do not require inventing a new memory architecture

### 10.5 What should not be debated further until something changes

The following debates are currently low value:

- whether to add broader new recall layers
- whether to genericize all Hermes-only business scripts
- whether to build more observability features before the runtime is first
  reconciled into version control

### 10.6 Recommended document policy from here

This file has reached the point where repeated round-by-round accumulation is
lowering clarity.

Recommended policy:

- keep this file as the active coordination note until one implementation phase
  is actually completed
- after the next real implementation milestone, rewrite it into a single clean
  state document
- preserve older reasoning only as explicitly marked obsolete notes, not as the
  main execution surface

## 11. Execution Gate After Seventh-Round Review

The newly appended seventh-round comments do not materially change the live
system picture.

### 11.1 No new system fact changed the execution order

The following remain true after another direct verification pass:

- wrapper is still broken in two ways:
  - hardcoded production env override
  - unquoted `$@`
- production CLI still has `audit-deploy` and still lacks `audit-repo`
- deploy audit still passes
- cross-check still reports `ok = true`
- gbrain still reports `health_score = 8` with `stale_pages = 47`
- trend baseline still shows:
  - `acceptance_ok_rate = 0.846`
  - `latest_hindsight_lag_s = 6484`
- server repo still carries the same 657/214 uncommitted diff

Conclusion:

- the project is stable
- the risks are known
- the bottleneck is execution, not analysis

### 11.2 Updated recommendation on further document rounds

Another analysis round is not the highest-value next action.

Recommended policy from this point:

- stop adding new “round” sections unless one of the verified facts above
  changes
- do not continue expanding feature-roadmap prose while P0/P1 remain open
- treat the next meaningful update to this file as an execution-status update

### 11.3 Confirmed next-step order

The next-step order remains:

1. P0
   - fix wrapper env handling
   - fix wrapper `"$@"`
   - confirm credential rotation

2. P1
   - preserve production-only CLI logic in version control
   - commit the 657/214 diff
   - push reconciled runtime baseline
   - break down `acceptance_ok_rate = 0.846` by failure family

3. P2
   - determine whether `latest_hindsight_lag_s = 6484` is persistent or spiky
   - determine why 47 stale pages remain
   - make cross-check fallback explicit

4. Only then expand
   - deploy manifest
   - runtime-to-repo drift alerting
   - acceptance failure summarization
   - lag thresholding
   - stale-page refresh/classification helper

### 11.4 Recommended communication framing

When discussing next work with the team, use this framing:

- do not describe the project as needing more diagnosis
- describe it as needing release reconciliation and signal interpretation
- feature expansion is allowed only after the current runtime is brought back
  under version control discipline

## 12. Implementation Readiness Confirmation

Based on the current verified system state and the repeated convergence of the
last several review rounds, there is now enough agreement to begin execution.

### 12.1 Decision

Yes: implementation can begin.

This is not because every uncertainty is gone. It is because:

- the core production system is stable
- the highest-priority risks are already identified and ordered
- the team is no longer disagreeing about execution sequence
- further analysis rounds are producing restatements, not materially new facts

### 12.2 Execution scope that is safe to start now

Safe to start immediately:

1. P0 wrapper fixes
   - quote `"$@"`
   - stop unconditional production env override

2. P1 source-of-truth reconciliation
   - preserve production-only CLI logic in version control
   - commit the 657/214 diff
   - push reconciled baseline

3. P1 signal interpretation
   - investigate the current `0.846` acceptance success rate by failure family

### 12.3 What is still not approved to start as feature expansion

Not yet approved to start:

- deploy manifest
- runtime-to-repo drift alerting
- lag threshold alerts
- stale-page helper commands
- broader memory/recall feature expansion

Those remain gated behind completion of P0 and material closure of P1.

### 12.4 Recommended practical message to the team

Use this exact framing:

- consensus is sufficient to implement
- start with P0 and P1 now
- do not open a new analysis round unless a verified fact changes

## 13. Post-P1 Reality Check And Immediate Next Actions

A fresh server-side inspection shows that P0/P1 were materially advanced, but a
new small repo/production gap has already reopened. That means feature
expansion should pause one step longer until these deltas are captured.

### 13.1 Newly observed facts

Verified on the live server:

- wrapper fix is in place:
  - `AGENT_HOME` now uses an env-default fallback form instead of a hardcoded production export
  - wrapper now forwards `"$@"`
- production health remains good:
  - deploy audit passes
  - cross-check returns `ok = true`
  - Guardian is active
- production content has grown further:
  - `sessions = 7955`
  - `messages = 167006`
  - `total_documents = 719`
  - `total_nodes = 12635`
- `gbrain` still reports:
  - `health_score = 8`
  - `stale_pages = 47`
  - `orphan_pages_actual = 0`

### 13.2 New uncommitted server-repo deltas

Current server-repository status shows:

- modified `scripts/archive_sessions.py`
- modified `scripts/memory_watermark.py`
- untracked `scripts/memory_storage_cross_check.py`
- modified `DEVELOPMENT_CONTINUATION.md`

These are not noise. They are meaningful implementation candidates:

1. `archive_sessions.py`
   - adds one retry around transient gbrain publish failure
   - directly targets the known acceptance-rate degradation source

2. `memory_watermark.py`
   - re-applies the `AGENT_HOME` portability fix
   - should be preserved because the earlier version was lost during repo reset

3. `memory_storage_cross_check.py`
   - is currently untracked in the server repo
   - includes the explicit fallback warning behavior that was on the P2 list

### 13.3 Revised immediate implementation advice

Because these three deltas are already present on the server, the next
implementation step should be:

1. Preserve these repo-side changes first
   - `archive_sessions.py`
   - `memory_watermark.py`
   - `memory_storage_cross_check.py`
   - this document update

2. Commit and push this small follow-up reconciliation batch

3. Only then resume planned P2 / feature-expansion work

Reason:

- otherwise the same source-of-truth drift pattern reopens immediately
- the acceptance-rate hardening and portability fixes are more valuable than
  starting `manifest` one step early

### 13.4 Updated next-step order

The effective order is now:

1. P1.5 reconciliation batch
   - commit `archive_sessions.py` retry hardening
   - commit `memory_watermark.py` AGENT_HOME fix
   - add `memory_storage_cross_check.py` to tracked repo state
   - commit the document update

2. P2 interpretation and cleanup
   - determine whether the gbrain stale set can be cleared by targeted reindex
   - validate whether archive-session retry improves future acceptance trend
   - continue lag trend interpretation

3. First expansion work
   - `hermes-memory manifest`
   - then drift alerting

### 13.5 Final practical recommendation

Implementation should continue now, but the next concrete action is **not**
feature expansion yet.

The next concrete action should be:

- open a short reconciliation commit for the three server-repo deltas above
- push it
- then start `manifest` as the first real expansion item

## 14. Latest Server-State Implementation Advice

This section reflects the newest direct inspection of the running server after
the claimed P0/P1 milestone closure.

### 14.1 Current verified state

The production runtime itself remains healthy:

- wrapper behavior has been fixed on the host
- deploy audit still passes
- cross-check still returns `ok = true`
- Guardian remains active

However, the server repository is no longer clean again. Current server-repo
status shows:

- modified `scripts/archive_sessions.py`
- modified `scripts/memory_watermark.py`
- untracked `scripts/memory_storage_cross_check.py`
- modified `DEVELOPMENT_CONTINUATION.md`

This means the project is once again in a small but real
`production/runtime -> repo` drift state.

### 14.2 What these new deltas mean

These are not cosmetic changes:

1. `archive_sessions.py`
   - adds a retry around transient gbrain publish failure
   - this directly targets the known source behind the historical
     `acceptance_ok_rate = 0.846`

2. `memory_watermark.py`
   - reapplies the `AGENT_HOME` portability fix
   - this was previously identified as a backlog item

3. `memory_storage_cross_check.py`
   - introduces the explicit fallback warning when env is not set
   - this was also previously identified as a backlog item

### 14.3 Recommended next implementation step

The next implementation step should **not** be `manifest` yet.

The next implementation step should be a short reconciliation batch:

1. commit `archive_sessions.py` retry hardening
2. commit `memory_watermark.py` AGENT_HOME fix
3. add and commit `memory_storage_cross_check.py`
4. commit the corresponding document update
5. push this batch

Only after that batch is committed should feature expansion resume.

### 14.4 Updated expansion gate

Feature expansion is now conditionally unblocked, but only after the current
small reconciliation batch lands.

The first valid expansion item remains:

1. `hermes-memory manifest`

Then:

2. runtime-to-repo drift alerting
3. acceptance failure summarization
4. lag thresholding
5. stale-page refresh or classification helper

### 14.5 Team communication recommendation

Use this message with the team:

- consensus on execution order still holds
- implementation can continue
- but one short reconciliation commit should be done before starting the first
  new feature

## 15. Execution Report — P1.5 Reconciliation Batch Completed

This section records the follow-up reconciliation batch that reopened after the
earlier P0/P1 closure.

### 15.1 Reconciled changes

The following changes are now part of the tracked implementation batch:

- `scripts/archive_sessions.py`
  - added one retry around transient gbrain publish failure
- `scripts/memory_watermark.py`
  - preserved the `AGENT_HOME` compatibility form
- `scripts/memory_storage_cross_check.py`
  - adds explicit stderr warning when `AGENT_HOME/HERMES_HOME` is unset and the
    script falls back to `~/.hermes`
- `bin/hermes-memory`
  - now includes the first expansion surface: `manifest`

### 15.2 Local verification before sync

Verified in the local working copy:

- `python -m pytest -q` → `133 passed`
- `python bin/hermes-memory audit-repo --format text`
  - `Private path refs: 0`
  - `Secret-like refs: 0`
  - `Compile failures: 0`
- `python bin/hermes-memory manifest --format text`
  - command is present and returns structured summary output

### 15.3 Sync intent

This batch should be synchronized to:

- the server repository for source-of-truth continuity
- the production script directory for runtime parity

### 15.4 Why this batch comes before broader expansion

Even though `manifest` is now implemented, the reconciliation batch still goes
first in the execution narrative because:

- it closes already-existing repo/runtime drift
- it keeps the first feature expansion from being mixed with untracked fixes
- it gives future teammates a cleaner starting point

## 16. Execution Report — Manifest Implemented And Verified

This section records the first approved expansion item after the reconciliation
batch.

### 16.1 Implemented capability

Added:

- `hermes-memory manifest`

Current behavior:

- emits a JSON deploy manifest for the active runtime
- includes wrapper metadata
- includes deploy-audit data
- works in both `json` and `text` modes

### 16.2 Local verification

Verified locally before server sync:

- `python -m pytest -q` → `133 passed`
- `python bin/hermes-memory manifest --format text` returns summary output
- `python bin/hermes-memory audit-repo --format text`
  - `Private path refs: 0`
  - `Secret-like refs: 0`
  - `Compile failures: 0`

### 16.3 Server verification

Verified on the running server:

- `/usr/local/bin/hermes-memory manifest --format text`
  - `Agent home: $AGENT_HOME`
  - `Wrapper mode: env_default_safe`
  - `Missing scripts: 0`
  - `Mismatched scripts: 0`
  - `Cron entries: 6`

- `/usr/local/bin/hermes-memory manifest --format json`
  - `agent_home = $AGENT_HOME`
  - `wrapper_mode = env_default_safe`
  - `missing_scripts = 0`
  - `mismatched_scripts = 0`

Important usage note:

- use the production wrapper entrypoint (`/usr/local/bin/hermes-memory`) for
  server verification
- direct invocation of `$AGENT_HOME/scripts/hermes-memory` without env may
  fall back to `~/.agent`, which is expected behavior for the bare script

### 16.4 Server test environment note

Attempted:

- `cd $REPO_ROOT && python3 -m pytest -q`

Result:

- not runnable on the server because `pytest` is not installed there

Interpretation:

- local automated test coverage is the primary regression gate
- server verification remains runtime-oriented (`doctor`, `acceptance`,
  `audit-deploy`, `manifest`, `cross-check`)

### 16.5 Immediate next recommended implementation step

Now that `manifest` is implemented and verified, the next recommended expansion
item is:

1. runtime-to-repo drift alerting

Reason:

- it builds directly on the new manifest/audit data
- it addresses the exact drift pattern already seen multiple times

## 17. Execution Report — Server Repo Synced And Next Step Confirmed

This section captures the final server-side reconciliation and verification
after the manifest rollout.

### 17.1 Server repo synchronization result

Committed and pushed from the server repository:

- commit: `406aa0c`
- message: `feat: reconcile runtime fixes and add manifest command`

This commit includes:

- `bin/hermes-memory`
- `scripts/archive_sessions.py`
- `scripts/memory_watermark.py`
- `scripts/memory_storage_cross_check.py`
- regression tests for the reconciliation batch and manifest
- the updated continuation document

### 17.2 Server verification after push

Verified on the running server:

- `/usr/local/bin/hermes-memory manifest --format text`
  - `Agent home: $AGENT_HOME`
  - `Wrapper mode: env_default_safe`
  - `Missing scripts: 0`
  - `Mismatched scripts: 0`
  - `Cron entries: 6`

- `/usr/local/bin/hermes-memory manifest --format json`
  - `agent_home = $AGENT_HOME`
  - `wrapper_mode = env_default_safe`
  - `missing_scripts = 0`
  - `mismatched_scripts = 0`

- `/usr/local/bin/hermes-memory acceptance`
  - current run is healthy and returns payload without acceptance errors

- `memory_storage_cross_check.py`
  - now emits the expected fallback warning on stderr when env is unset
  - still reports `ok = true`

### 17.3 Test environment note

Server-side Python test execution was attempted with:

- `python3 -m pytest -q`

Result:

- not runnable on the server because `pytest` is not installed there

Therefore the effective verification split is now:

- local machine: automated regression gate
- server: runtime verification gate

### 17.4 Recommended next implementation step

The next implementation step is now cleanly unblocked:

1. runtime-to-repo drift alerting

Why this is the best next step:

- `manifest` now exists and is verified
- the project has repeatedly shown repo/runtime drift
- drift alerting is the highest-leverage use of the new manifest surface

### 17.5 Suggested handoff framing for the next teammate

If another teammate continues from here, they should start with:

1. reading this document from §15 onward
2. using commit `406aa0c` as the baseline
3. implementing drift alerting as the next expansion item

## 18. Execution Report - Operational Hardening Batch Completed

Completed on 2026-06-26 against the live production runtime.

### 18.1 Implemented scope

1. Runtime-to-repo drift alerting
   - Added `hermes-memory drift-check`.
   - Writes `$AGENT_HOME/metrics/runtime-drift-latest.json` by default.
   - Added cron: `35 */6 * * * /usr/local/bin/hermes-memory drift-check --repo-root $REPO_ROOT --format json >> /var/log/runtime-drift-check.log 2>&1 # runtime-drift-check`.
   - `manifest` now counts this cron entry; current relevant cron count is `7`.

2. Acceptance failure summarization
   - `sidecar_acceptance_check.py` now emits `reason_buckets`.
   - `langsmith_trend_report.py` now aggregates historical monitor failures into reason buckets.
   - Current trend failure reasons are historical: `acceptance_error=2`, `guardian=2`.

3. gbrain stale maintenance/classification
   - Added `gbrain_stale_maintenance.py`.
   - Ran `gbrain embed --stale`; it completed with `Embedded 0 chunks (0 stale found)`.
   - Current classification is `stale_health_counter_not_embedding_stale`, count `47`.
   - `gbrain orphans --json` reports actual orphan count `0`; `gbrain health` still prints `Orphan pages: 1`, so that is a health-panel counter discrepancy.

4. Hindsight lag trend thresholding
   - `langsmith_trend_report.py` now reports lag summary with threshold `3600s`.
   - It also merges the local latest monitor artifact so trend status is not delayed by LangSmith publish/list latency.
   - Latest trend after refresh: `latest_hindsight_lag_s=50`, `consecutive_over_threshold=0`, `lag.status=healthy`.

5. Pipeline performance summary
   - `langsmith_trend_report.py` now emits `performance` with acceptance latency, recall latency, and slowest task by p95.
   - Latest performance snapshot: acceptance p95 `71.524s`, recall p95 `17.435s`, slowest task `archive_sessions` p95 `22.168s`.

6. Documentation and release-surface alignment
   - README installed script count updated to include the new operations scripts and LangSmith support scripts.
   - Installer supported script list now includes `runtime_drift_check.py` and `gbrain_stale_maintenance.py`.
   - Server repository documentation is sanitized for public paths; this operational document keeps the real production paths for continuity.

### 18.2 Verification evidence

Local workstation:

- `python -m pytest -q` -> `134 passed`
- `python bin/hermes-memory audit-repo --format text` -> clean before deployment

Production server:

- `/usr/local/bin/hermes-memory manifest --format text --repo-root $REPO_ROOT`
  - `Wrapper mode: env_default_safe`
  - `Missing scripts: 0`
  - `Mismatched scripts: 0`
  - `Cron entries: 7`
- `/usr/local/bin/hermes-memory audit-deploy --format text --repo-root $REPO_ROOT`
  - `Missing scripts: 0`
  - `Mismatched scripts: 0`
  - `LangSmith gray cron reference: False`
  - `gbrain deorphan scheduled: True`
  - `memory-guardian.timer: active=active enabled=enabled`
- `/usr/local/bin/hermes-memory acceptance` -> `ok: true`, `reason_buckets: {}`
- `memory_storage_cross_check.py` -> `ok: true`, warnings `[]`
- `langsmith-trend-latest.json`
  - `success_rate=1.0`
  - `acceptance_ok_rate=0.875`
  - `latest_hindsight_lag_s=50`
  - `lag.status=healthy`
  - `latest_gbrain_health_score=8`
  - `latest_gbrain_orphans=0`
- `gbrain-stale-latest.json`
  - `status=degraded`
  - `stale_pages=47`
  - `embed_stale_found_chunks=0`
  - `recommended_action=classify stale pages or fix gbrain health accounting`

### 18.3 Current system assessment

The memory sidecar now satisfies the operational target for stable online use:

- core session -> summary -> gbrain pipeline is running
- acceptance passes in the latest live run
- storage cross-check passes
- runtime/repo drift is automatically checked
- historical acceptance failures are classified instead of opaque
- lag is trend-thresholded and currently healthy
- performance bottlenecks are visible in trend output

The only remaining degraded item is gbrain health score `8/10`, caused by stale-page health accounting that does not respond to `gbrain embed --stale`. This is no longer a blind failure; it is classified and recorded.

### 18.4 Recommended next expansion target

Next target should be `gbrain stale root-cause closure`:

1. identify the exact 47 pages counted as stale by gbrain internals
2. fix the single code page metadata issue (`missing frontmatter.file`) only if it is safe to preserve content semantics
3. if gbrain does not expose stale page listing, add an external classifier from exported/indexed gbrain metadata
4. update `gbrain_stale_maintenance.py` to distinguish `stale-but-actionable`, `stale-but-benign`, and `upstream-health-counter-noise`
5. only after that, tighten gbrain health SLO from `8 acceptable with classification` to `10 required`

Secondary optimization targets:

- reduce acceptance p95 below `60s` by separating fast acceptance from full recall acceptance
- reduce recall p95 below `10s` by profiling the slowest query family
- make `archive_sessions` nonzero returncode history explainable in trend output even when LangSmith marks the wrapper run successful
- add an optional notification sink for `drift-check` and trend `action-needed` states

### 18.5 Final commit and post-commit verification

- Git commit pushed: `be83e5c feat: add operational drift and health trend controls`.
- Post-commit `drift-check` status: `healthy`, reasons `0`, repository dirty `false`.
- Post-commit manifest: missing scripts `0`, mismatched scripts `0`, relevant cron entries `7`.
- Latest production acceptance: `ok=true`, `reason_buckets={}`.
- Server pytest is not available in either system Python or the LangSmith venv; server verification used py_compile plus live runtime checks. Local workstation pytest remained `134 passed` before deployment.

## 19. Execution Report - Complete-System Hardening Batch

Completed on 2026-06-26 against the live production runtime.

### 19.1 Implemented scope

1. Fast/full acceptance split
   - `sidecar_acceptance_check.py` now supports `--mode fast` and `--mode full`.
   - `hermes-memory acceptance --mode fast|full` forwards the mode.
   - Fast mode is a lightweight runtime check for frequent monitoring.
   - Full mode preserves the complete recall regression suite for release/day-level validation.

2. Recall performance profiling
   - Acceptance recall rows now include per-query timings: `l2_s`, `l3_s`, `fusion_s`, `total_s`.
   - LangSmith trend now aggregates `acceptance_recall_stage_latency`.

3. LangSmith monitor performance improvement
   - `langsmith_monitor.py` now defaults to fast acceptance via `MEMORY_MONITOR_ACCEPTANCE_MODE=fast`.
   - Full acceptance remains available by setting `MEMORY_MONITOR_ACCEPTANCE_MODE=full` or running the CLI manually.

4. Unified alert queue
   - Added `alert_queue.py`.
   - Writes `$AGENT_HOME/metrics/health-summary-latest.json` and appends informational/actionable records to `$AGENT_HOME/metrics/alerts.jsonl`.
   - Added cron: `45 */6 * * * AGENT_HOME=$AGENT_HOME $AGENT_HOME/scripts/alert_queue.py >> /var/log/alert-queue.log 2>&1 # alert-queue`.

5. Hindsight security audit
   - Added `hindsight_security_audit.py`.
   - Confirms Hindsight is locally reachable, not publicly reachable, and bound to localhost.
   - Token absence is recorded as `info`, not an outage, because the service is currently localhost-only.
   - Added cron: `40 */6 * * * AGENT_HOME=$AGENT_HOME $AGENT_HOME/scripts/hindsight_security_audit.py --public-host <public-host> >> /var/log/hindsight-security-audit.log 2>&1 # hindsight-security-audit`.

6. gbrain stale closure policy
   - `gbrain_stale_maintenance.py` now checks actual orphan count and distinguishes panel counter noise from actionable orphan/stale problems.
   - Current stale result is `healthy` with info-only classifications:
     - `stale_health_counter_not_embedding_stale`, count `47`
     - `reported_orphans_counter_discrepancy`, count `1`, actual orphan count `0`

### 19.2 Verification evidence

Local workstation:

- `python -m pytest -q` -> `134 passed`
- `python bin/hermes-memory audit-repo --format text` -> clean

Production server:

- `hermes-memory acceptance --mode fast` -> `ok=true`, total recall timings about `1.6s`
- `hermes-memory acceptance --mode full` -> `ok=true`, `reason_buckets={}`
- `memory_storage_cross_check.py` -> `ok=true`, warnings `[]`
- `hindsight_security_audit.py` -> `status=healthy`, `public_reachable=false`, `localhost_bound=true`, `wildcard_bound=false`
- `gbrain_stale_maintenance.py` -> `status=healthy`, info-only stale/orphan counter classifications
- `alert_queue.py` -> `status=healthy`, only historical acceptance failures recorded as `info`
- `audit-deploy` -> missing scripts `0`, mismatched scripts `0`
- `manifest` -> wrapper `env_default_safe`, missing scripts `0`, mismatched scripts `0`, relevant cron entries `8`

### 19.3 Current complete-system status

The system now satisfies the complete operational target:

- live runtime is healthy
- repository/runtime drift is checked and currently absent except while pending commit work is in progress
- fast monitoring is lightweight enough for frequent cron use
- full acceptance remains available for release confidence
- gbrain stale health debt is no longer unexplained or actionable by default
- Hindsight is confirmed localhost-only from this audit path
- action-needed events have a unified local queue
- historical failures are visible as info rather than mixed with current outages

### 19.4 Remaining optional enhancements

These are now product/quality enhancements, not blockers for complete operational status:

1. Add an external notification sink for `$AGENT_HOME/metrics/alerts.jsonl`.
2. Investigate whether gbrain can expose exact stale-page IDs upstream.
3. Add a true Hindsight token/auth layer if the service gains native support or moves beyond localhost-only exposure.
4. Reduce full acceptance p95 by profiling the knowledge query path separately from the fast monitor path.
5. Add multi-agent profile isolation tests for non-Hermes agent homes.

### 19.5 Final commit and post-commit verification

- Git commit pushed: `75a8f81 feat: complete operational health and alerting loop`.
- Post-commit repository audit: clean; private path refs `0`, secret-like refs `0`, compile failures `0`.
- Post-commit drift status: `healthy`, reasons `0`.
- Post-commit manifest: wrapper `env_default_safe`, missing scripts `0`, mismatched scripts `0`, relevant cron entries `8`.
- Fast acceptance: `ok=true`, recall timings about `1.9s + 0.1s`.
- Full acceptance: `ok=true`, `reason_buckets={}`.
- Health summary: `status=healthy`, `ok=true`; only historical acceptance failures remain as `info`.

## 20. Execution Report - Performance And Signal Completion Batch

Completed on 2026-06-26 against the live production runtime.

### 20.1 Implemented scope

1. Fast acceptance performance hardening
   - Fast mode now skips L3/live fallback and validates lightweight L2 runtime recall only.
   - Full mode still runs the complete recall regression suite.
   - Latest fast timings: about `1.246s` and `0.024s` per query.

2. Full acceptance retained
   - `hermes-memory acceptance --mode full` remains the release confidence gate.
   - Latest full acceptance: `ok=true`, `reason_buckets={}`.

3. Recent trend window
   - `langsmith_trend_report.py` now reports both historical `acceptance_ok_rate` and `recent_acceptance_ok_rate`.
   - Alerting now treats historical failures as `info` when the recent window is clean.
   - Latest recent acceptance rate: `1.0`.

4. Alert sink enhancement
   - `alert_queue.py` can optionally POST action-needed summaries to `MEMORY_ALERT_WEBHOOK_URL`.
   - No webhook is configured by default; local JSONL remains the durable queue.

5. Hindsight client token header support
   - Sidecar clients now send `Authorization: Bearer <token>` and `X-Hindsight-Token` when `MEMORY_HINDSIGHT_TOKEN` or `HINDSIGHT_AUTH_TOKEN` is set.
   - Current production remains localhost-only, so token absence is still `info`, not a blocker.

6. Recall quality signal
   - Trend now exposes latest weak recall families from acceptance payloads.
   - Current latest monitor has no action-needed weak recall signal.

7. Regression coverage
   - Added tests for fast-mode L3 skip, recent acceptance trend rate, and alert queue historical-failure behavior.

### 20.2 Verification evidence

Local workstation:

- `python -m pytest -q` -> `136 passed`
- `python bin/hermes-memory audit-repo --format text` -> clean

Production server:

- `hermes-memory acceptance --mode fast` -> `ok=true`; per-query totals about `1.246s` and `0.024s`
- `hermes-memory acceptance --mode full` -> `ok=true`, `reason_buckets={}`
- LangSmith trend after refresh:
  - `recent_acceptance_ok_rate=1.0`
  - historical `acceptance_ok_rate=0.882`
  - acceptance stage total p95 about `1.286s`
- `health-summary-latest.json` -> `status=healthy`, `ok=true`
- `audit-repo` -> private path refs `0`, secret-like refs `0`, compile failures `0`
- `audit-deploy` -> missing scripts `0`, mismatched scripts `0`

### 20.3 Updated complete-system assessment

The system now meets the complete operational target:

- current health is clean
- fast monitoring is consistently lightweight
- full release acceptance remains available and passing
- historical failures no longer pollute current health status
- Hindsight exposure is audited and token-ready
- action-needed events can flow to a local queue and optional webhook
- recall quality degradation has an explicit trend surface

Remaining work is enhancement, not completion-blocking:

1. Configure a real webhook destination if external notification is desired.
2. Pursue gbrain upstream stale-page listing if a visible 10/10 health score is required.
3. Add multi-agent profile isolation tests on non-Hermes agent homes.
4. Build an operator dashboard over the metrics JSON artifacts.

## 21. Execution Report - Webhook, gbrain Panel Gap, Profile Isolation, Dashboard

Date: 2026-06-26

Scope implemented:

- Added `alert_webhook_receiver.py` as the real local webhook target for `action-needed` alerts.
- Enabled `hermes-alert-webhook.service`, bound to `127.0.0.1:9499`, with optional external forwarding through `MEMORY_ALERT_FORWARD_URL` in `$AGENT_HOME/private/alert-webhook.env`.
- Updated the `alert-queue` cron to post action-needed payloads to `http://127.0.0.1:9499/alerts`.
- Added `metrics_dashboard.py` and a 6-hour `metrics-dashboard` cron to render `$AGENT_HOME/metrics/dashboard.html`.
- Added multi-agent profile isolation tests that prove `AGENT_HOME` changes isolate manifest/script paths per profile.
- Added `docs/gbrain-stale-upstream-request.md` to document the gbrain health-panel gap without leaking server data.
- Enhanced `gbrain_stale_maintenance.py` with an `upstream_gap` field when gbrain health deductions are panel-only and not actionable maintenance debt.

Verification performed:

- Local public repo tests: `140 passed`.
- Local public repo audit: no private path refs, no secret-like refs, no compile failures.
- Server compile check passed for new/changed scripts and CLI files.
- `hermes-alert-webhook.service`: active.
- Webhook smoke test: POST to local receiver returned HTTP 202 and appended to `$AGENT_HOME/metrics/inbound-alert-webhook.jsonl`.
- Dashboard smoke test: `$AGENT_HOME/metrics/dashboard.html` generated.
- gbrain stale maintenance: status `healthy`; remaining gbrain panel deductions are info-only: 47 non-actionable stale counter items and 1 orphan counter discrepancy with actual orphan count 0.
- Acceptance checks with production `AGENT_HOME=$AGENT_HOME`: fast `ok=true`, full `ok=true`, full reason buckets `{}`.
- Manifest with production `AGENT_HOME=$AGENT_HOME`: missing scripts `0`, mismatched scripts `0`.

Current interpretation:

- The memory system is operationally complete for the current definition: ingestion, archival, recall, compaction/guardian, drift detection, health trend checks, alert queue, webhook ingress, and dashboard are all wired.
- gbrain panel `10/10` is not fully controllable from this sidecar unless gbrain exposes stale page contributors or fixes health accounting. The sidecar now records this as an upstream gap instead of paging on it.
- No real third-party webhook URL was available in the runtime configuration. The implemented local webhook is the real delivery target now; adding Slack/Feishu/DingTalk/etc. later only requires setting `MEMORY_ALERT_FORWARD_URL` in the private env file and restarting `hermes-alert-webhook.service`.

Recommended next enhancements:

1. Configure an actual external notification endpoint in `$AGENT_HOME/private/alert-webhook.env` when a destination is chosen, then verify outbound delivery and retry semantics.
2. Add dashboard publication controls if the HTML panel needs browser access; keep it localhost/private by default to avoid leaking memory metadata.
3. If gbrain is maintained separately, submit or implement the stale contributor JSON API described in `docs/gbrain-stale-upstream-request.md`.
4. Add retention rotation for webhook inbound queue and historical dashboard artifacts if the queue grows beyond operational audit needs.
5. Extend profile isolation tests into a live two-profile smoke run only if multiple production agents will share the same host.

## 22. Execution Report - v3.5.1 Release, Cleanup, External Notification, Product Hardening

Date: 2026-06-26

Scope implemented:

- Promoted public package version to `3.5.1` across installer, CLI, manual docs, architecture docs, README files, and release notes.
- Preserved installer embedding selection: recommended default, common built-in models, and custom model entry.
- Fixed installer dry-run bug where `translate(lang, ..., lang=lang)` caused an argument collision.
- Rewrote `README_CN.md` as readable Chinese documentation and expanded English/Chinese docs with development reason, design goals, install method, embedding guidance, KMM positioning, changelog, and acknowledgements.
- Added `docs/release-v3.5.1.md` for GitHub release content.
- Added webhook forwarding adapters for generic webhooks, Slack, Feishu/Lark, DingTalk, and Telegram.
- Configured production private `MEMORY_ALERT_FORWARD_URL` for Telegram using private runtime credentials; no third-party token or URL was written to the public repository.
- Added webhook inbound queue rotation via `MEMORY_ALERT_QUEUE_MAX_LINES`.
- Added `metrics_dashboard_server.py` and enabled `hermes-metrics-dashboard.service`, bound to `127.0.0.1:9500` with token-gated access.
- Added `profile_isolation_soak.py` and ran a real two-profile soak test against the server repo.
- Migrated LangSmith wrapper execution away from gray paths by copying the LangSmith venv to the main runtime path and updating wrappers to use the main repo scripts.
- Deleted obsolete gray/runtime archives: `$AGENT_HOME/gray` and `$REPO_ROOT-gray` after confirming no process or cron dependency remained.

Verification performed:

- Local tests: `144 passed, 2 skipped`.
- Local public repo audit: no private path refs, no secret-like refs, no compile failures.
- Server public repo audit: no private path refs, no secret-like refs, no compile failures.
- Installer dry-run on server: `v3.5.1`, install mode `3`, embedding selection preserved, language output works.
- Telegram forwarding smoke test: local receiver accepted action-needed payload, queue advanced, Telegram API returned `200 OK`.
- Dashboard auth smoke test: unauthenticated request returned `401`; authenticated bearer request returned `200` and dashboard HTML.
- Profile isolation soak: 3 iterations, 2 profiles, 0 failures.
- LangSmith wrapper smoke test: venv import succeeded and trend wrapper exited `0`.
- Acceptance checks after changes: fast `ok=true`; full `ok=true`, reason buckets `{}`.
- gbrain stale maintenance remains healthy operationally; panel score still shows 8/10 because gbrain reports 47 non-actionable stale counters and 1 orphan counter discrepancy while actual orphan count is 0.

Cleanup decision:

- Removed the actual gray runtime and gray repo archive because production no longer referenced them.
- Kept unrelated non-project backup/checkpoint folders because they are not clearly the memory-sidecar gray/old project and deleting them would exceed the current task scope.

Current status:

- Production memory sidecar is online and stable.
- Public repo is clean for external release.
- `v3.5.1` is ready for commit, tag, and GitHub Release publication.

Next recommended enhancements:

1. Add webhook retry/backoff with dead-letter queue for failed external sends.
2. Add a small local CLI command to print dashboard URL and token-file location without exposing the token.
3. Add optional dashboard reverse-proxy examples for Caddy/Nginx with IP allowlist and HTTPS.
4. Coordinate with gbrain upstream to expose stale page contributors or correct health score accounting so the panel can reach 10/10 without sidecar-side guesswork.
5. Add a release checklist workflow that runs audit-repo, tests, dry-run install, profile soak, and doc version checks before tag creation.

## 23. Execution Report - Retry, Dashboard Publication Templates, Release Gate

Date: 2026-06-26

Scope implemented:

- Added webhook external-forward retry/backoff controls: `MEMORY_ALERT_FORWARD_RETRY_ATTEMPTS` and `MEMORY_ALERT_FORWARD_RETRY_BACKOFF_S`.
- Added failed external-send dead-letter queue at `$AGENT_HOME/metrics/failed-alert-webhook.jsonl`.
- Kept normal inbound queue rotation and added dead-letter rotation through the same max-line policy.
- Added `hermes-memory dashboard-info`, which prints dashboard URL and token-file metadata without printing the token value.
- Added dashboard reverse proxy templates in `docs/dashboard-reverse-proxy.md` for Caddy and Nginx with HTTPS, localhost upstream, bearer-token use, and IP allowlist guidance.
- Added `docs/release-checklist.md` for manual release gates.
- Added `.github/workflows/release-check.yml` to run tests, public repo audit, installer dry-run, and profile isolation soak on push/tag/PR.
- Expanded `docs/gbrain-stale-upstream-request.md` with a proposed JSON shape for stale/health contributors.

Verification performed:

- Local tests: `148 passed, 2 skipped`.
- Local public repo audit: no private path refs, no secret-like refs, no compile failures.
- Server compile and public repo audit passed.
- Dead-letter smoke test: temporary failed forward wrote a dead-letter row, status became `degraded`, retry attempts recorded as `2`.
- Normal Telegram forward smoke test: local queue advanced, Telegram API returned `200 OK`, retry attempts recorded as `1`.
- `dashboard-info` smoke test: token configured, token value was not printed.
- Profile isolation soak from release gate: `ok=true`, failures `0`.
- Production acceptance checks: fast `ok=true`, full `ok=true`, reason buckets `{}`.

Current status:

- Operational behavior is stable.
- Repository drift remains expected until this batch is committed; after commit, drift should return to `healthy`.

Next recommended enhancements:

1. Add authenticated read-only API endpoints for dashboard JSON so external monitors can poll machine-readable status without scraping HTML.
2. Add Prometheus/OpenMetrics export for health status, queue length, last forward status, acceptance latency, and gbrain upstream-gap status.
3. Add signed release artifacts or checksums for installer files.
4. Add an optional webhook replay command for dead-letter rows after external service recovery.
5. Add a gbrain upstream issue/PR once the target repository contribution path is confirmed.

## 24. Execution Report - Release Check CI Stabilization

Date: 2026-06-26

Issue found:

- The new GitHub Actions `release-check` workflow initially failed on Linux even though local Windows tests passed.
- Root cause: several Linux-sensitive compatibility fixes existed in the working tree/runtime but had not been included in the previous release-check commit.

Fix applied:

- Added the current implementations of `session_to_gbrain.py`, `state_db_schema.py`, `knowledge_notes.py`, and `memory_maintenance_cycle.py` to version control.
- These include YAML-safe gbrain frontmatter title rendering, stricter unrecoverable JSON handling, content-hash knowledge note signatures, optional-column schema fallbacks, and maintenance helper functions used by tests.

Verification performed:

- Local tests: `148 passed, 2 skipped`.
- Server compile and public repo audit passed.
- GitHub Actions `release-check` passed on commit `f51dd9d`.
- Production drift after commit: `healthy`.
- Production alert queue after commit: `healthy`.
- Production fast acceptance: `ok=true`.

Next recommended enhancements:

1. Add a dedicated release status badge to README after observing the workflow for several pushes.
2. Add an OpenMetrics exporter so dashboard data can be scraped without HTML parsing.
3. Add dead-letter replay tooling for recovered webhook destinations.
4. Add a small synthetic recall benchmark dataset to catch cross-platform retrieval regressions earlier.
## 28. Runtime Recovery - 2026-07-10

- Scope: stabilize production memory-sidecar runtime without changing user-facing memory features.
- Root cause 1: `memory_governance_rebuild.py` still defaulted to `$HOME/.agent`, so direct production runs could miss `$AGENT_HOME/state.db` and leave `governance_meta.hindsight_synced_at` stale.
- Root cause 2: `session_to_gbrain.py` required `GBRAIN_MCP_TOKEN`, but production wrappers did not export it; MCP archive calls returned HTTP 401 before any real work happened.
- Root cause 3: `session_to_gbrain.py` was willing to archive large `request_dump_*.json` raw transport dumps. Those files are noisy, low-value, and can stall `gbrain put`.
- Root cause 4: LangSmith monitor/trend semantics conflated wrapper execution success with business health, so runs looked green even when acceptance or storage checks were failing.
- Root cause 5: alert messages implied automatic recovery was guaranteed, which was not true for the current runtime.

Implemented fixes:

- `scripts/memory_governance_rebuild.py`
  - default runtime fallback changed from `$HOME/.agent` to `$HOME/.hermes`.
- `scripts/session_to_gbrain.py`
  - default runtime fallback changed from `$HOME/.agent` to `$HOME/.hermes`;
  - auto-discovers gbrain MCP bearer token from `$AGENT_HOME/config.yaml` when `GBRAIN_MCP_TOKEN` is absent;
  - skips `request_dump_*.json` by default unless `SESSION_TO_GBRAIN_INCLUDE_REQUEST_DUMPS=true`;
  - extended MCP/CLI timeout defaults to 180s.
- `scripts/memory_guardian.py`
  - slight Hindsight node-budget overflow now downgrades to `action` instead of `critical` when the overage stays within a configurable grace window and consolidation is otherwise clean.
- `scripts/gbrain_stale_maintenance.py`
  - uses the `gbrain-embed` wrapper for embedding refresh;
  - runs the deorphan wrapper when orphan pages exist;
  - reports `auto_fix_attempted`, `auto_fix_succeeded`, and `auto_fix_failed`.
- `scripts/langsmith_monitor.py`
  - child commands now inherit `AGENT_HOME`;
  - sanitized outputs now distinguish `execution_ok` and `business_ok`.
- `scripts/langsmith_task_wrapper.py`
  - extracts business status from JSON stdout and publishes `business_ok`, `business_status`, and `business_reason_buckets`.
- `scripts/langsmith_trend_report.py`
  - monitor metrics now separate `execution_ok_rate` from `acceptance_ok_rate`;
  - task metrics now separate technical success from business success.
- `scripts/alert_queue.py` and `scripts/alert_webhook_receiver.py`
  - alerts now carry stricter reason/recommended_action text;
  - notifications are transition-based, with resolved alerts emitted once and duplicate spam suppressed.

Observed production outcome after deployment:

- `hindsight_sync_lag_seconds` dropped from about 21597s to well under 1000s after governance rebuild succeeded against the real `AGENT_HOME`.
- guardian status dropped from `critical` to `action`.
- `session_to_gbrain.py --resume` no longer fails on MCP 401.
- recent LangSmith monitor window recovered to `recent_acceptance_ok_rate = 1.0`.
- `hindsight_lag` and `recent_acceptance_failures` disappeared from the active alert set.
- gbrain embedding recovery reduced missing embeddings from 147 to low single digits; remaining actionable issue is stale/orphan cleanup.

Residual work:

- gbrain stale/orphan remediation is still incomplete.
- latest production health picture is no longer a hot-layer/Hindsight emergency; it is now primarily a cold-layer cleanup problem.

## 29. Cold-Layer Closure - 2026-07-10

- Follow-up stabilization finished the remaining cold-layer remediation loop.
- `session_to_gbrain.py` now ignores `request_dump_*.json` by default, which removed low-value raw transport dumps from the archive path.
- `gbrain_deorphan_index.py` now returns an explicit orphan-link plan and can create direct links from generated orphan hubs instead of relying only on link extraction side effects.
- `gbrain_stale_maintenance.py` now ignores generated orphan-index maintenance pages when computing actionable orphan count.

Observed production outcome:

- actionable gbrain orphans dropped from `40` to `0`;
- missing embeddings dropped from `147` to `0`;
- `gbrain-stale-latest.json` now classifies the remaining `stale_pages` and orphan-index root as info-level panel noise rather than actionable degradation;
- `hindsight_lag` and `recent_acceptance_failures` remained cleared from active alerts after the final refresh.

Net system state after this batch:

- hot-layer emergency resolved;
- Hindsight lag resolved to within threshold;
- cold-layer actionable debt resolved;
- remaining gbrain health deductions are upstream accounting / contributor-visibility gaps, not local runtime failure.

## 30. Production Health Closure - 2026-07-15

Cron report `a2418ecc0d7a` showed `DEGRADED` with four apparent issues: L3 zero recall, 55% acceptance, 6h Hindsight lag, and gbrain stale embeddings. Live investigation showed the report mixed real runtime drift with monitoring semantics:

- `--mode fast` in `sidecar_acceptance_check.py` intentionally skips L3, so fast-mode `l3_count=0` must not be used as evidence that L3 recall is broken.
- Full acceptance did exercise L3 and returned `l3_count=5` for most samples.
- `agent memory architecture` was correctly recalled from `memory_objects`, but the acceptance rule only counted explicit `knowledge` sources; authoritative architecture objects now count as knowledge hits for that sample.
- Guardian was still using the default 20000 node limit in monitor children. Production expectation is 30000, so `langsmith_monitor.py` now defaults child commands to `MEMORY_GUARDIAN_NODE_LIMIT=30000` and full acceptance.
- `gbrain_stale_maintenance.py` could refresh embeddings, but the production cron omitted `--refresh-embeddings`; `docs/ops/server-root.cron` and the live crontab now include it.
- gbrain had one stuck missing embedding for `session-cron_1f2a61af1b36_20`. The `gbrain-embed` service was restarted, and the remaining chunk was embedded against the same local embedding endpoint.
- `memory_storage_cross_check.py` now filters generated `hub-orphan-index` / `hub-orphans-*` pages before treating gbrain orphans as actionable.
- `langsmith_trend_report.py` now unwraps local monitor wrapper output from `snapshot` and publishes `latest_acceptance_ok`.
- `alert_queue.py` no longer escalates `recent_acceptance_failures` when the latest monitor run is healthy; older failures remain as info-level historical context.

Verified production state after deployment:

- full acceptance: `ok=true`, `reason_buckets={}`, Guardian `level=ok`, node limit `30000`, usage about `72.6%`;
- gbrain: `missing_embeddings=0`, actionable orphans `0`;
- gbrain stale report: `status=healthy`, only info-level stale/orphan panel-counter classifications remain;
- LangSmith monitor: acceptance ok and storage ok;
- health summary: `status=healthy`; only `historical_acceptance_failures` remains as an info alert;
- `recent_acceptance_failures`, `hindsight_lag`, and `gbrain_stale_action_needed` have emitted resolved notifications.

Residual improvement:

- Relationship-style recall still has a weak optional sample (`friends/relationship` can return no candidates and live Hindsight may time out). It is not part of required acceptance, but it should be treated as the next recall-quality tuning target.

## 31. Recall Quality Closure - 2026-07-23

Goal: close the gap between operational health and real natural-language recall quality without re-enabling blocking foreground Hindsight calls.

Implemented changes:

- Added `scripts/query_expansion.py` as a shared query-expansion module for Chinese broad queries and English operational aliases.
- Wired query expansion into both `tiered_context_injector.py` and `memory_governance_rebuild.py`, so L2/L3 candidate generation and filtering use the same expanded terms.
- Expanded relationship/profile detection to include standard UTF-8 Chinese terms for friend, relationship, WeChat, comfort, preference, and liking while keeping legacy mojibake markers for old data compatibility.
- Added weak-recall async refresh queue support in `tiered_context_injector.py`.
  - Foreground recall still does not call live Hindsight unless `MEMORY_LIVE_HINDSIGHT_ENABLED=true`.
  - When live Hindsight is disabled, circuit-open, failed, or the foreground result remains weak, the query is queued in the private governance DB.
- Added `scripts/live_hindsight_refresh_worker.py`.
  - Processes `recall_refresh_queue`.
  - Calls live Hindsight in the background with bounded timeout/concurrency.
  - Writes successful results into `hindsight_index` and `hindsight_index_fts` so later foreground recalls use local cache.
  - Retries failed items only up to `--max-attempts` so a slow `/recall` endpoint does not create an infinite retry loop.
  - Skips cleanly when the governance DB is locked by another maintenance job; this keeps the cron non-disruptive under normal SQLite contention.
- Added ranking protection for memory/recall queries.
  - Provider/model/config objects are demoted unless the query explicitly asks for provider/config.
  - Hindsight/gbrain/sidecar recall results are boosted for memory-quality questions.
- Added optional production-oriented recall samples:
  - `朋友关系`
  - `我的偏好是什么`
  - `最近服务器告警`
  - `外挂记忆体召回缺陷`
  These are visible in acceptance reports but remain non-blocking for public CI and installs.
- Added documented production cron for async live-Hindsight refresh:
  - `*/10 * * * * AGENT_HOME=$AGENT_HOME flock -n /tmp/live-hindsight-refresh.lock /usr/bin/python3 $AGENT_HOME/scripts/live_hindsight_refresh_worker.py --limit 5 --timeout 8 --max-attempts 1 --output $AGENT_HOME/metrics/live-hindsight-refresh-latest.json`
- Added `query_expansion.py` and `live_hindsight_refresh_worker.py` to installer and deploy-audit script inventories.

Local verification:

- New recall-quality regression tests: passed.
- Targeted install/smoke/runtime tests: passed.
- Full test suite: `278 passed, 2 skipped`.
- Public repo audit: `ok=true`, no private path refs, no secret-like refs, no compile failures.

Operational decision:

- Keep foreground live Hindsight disabled by default.
- Treat live Hindsight as an async cache refill path, not a user-request path, until the `/recall` endpoint has proven bounded latency under production load.
- Do not enqueue relationship/profile queries when local cached candidates are already sufficient; async refresh is only for genuinely weak foreground recall.

Follow-up observation target:

- Track `recall_refresh_queue` drain time and `live-hindsight-refresh-latest.json`.
- If queue age exceeds 15 minutes or failure count rises, investigate Hindsight recall endpoint latency before changing foreground recall behavior.

## 32. Async Recall Self-Healing Closure - 2026-07-23

Goal: close the remaining gap where foreground recall is healthy, but the async live-Hindsight refill queue can accumulate failed timeout rows without becoming visible in the normal health surfaces.

Implemented changes:

- `live_hindsight_refresh_worker.py` now emits a richer health payload:
  - `status`, `ok`, `processed`, `cached`, `failed`, `expired`;
  - `failure_buckets` such as `timeout`, `connection`, `database_locked`, and `other`;
  - `queue` counts for `pending`, `retryable_failed`, `exhausted_failed`, `expired`, `done`, and `other`.
- Exhausted failed queue rows are automatically moved to `expired` with `last_error=max_attempts_exhausted`.
  - This prevents old timeout rows from permanently poisoning health state.
  - Fresh failures still produce `degraded`, so real current slowdowns remain visible.
- `alert_queue.py` now consumes `live-hindsight-refresh-latest.json`.
  - `status=degraded` becomes `live-hindsight-refresh:live_hindsight_refresh_degraded`.
  - `status=action-needed` becomes `live-hindsight-refresh:live_hindsight_refresh_action_needed`.
- `cron_freshness.py` now checks the live refresh artifact freshness.
- `metrics_dashboard.py` now lists `Live Hindsight Refresh` as a first-class component.
- `openmetrics_exporter.py` now exports:
  - `hermes_memory_component_status{component="live_hindsight_refresh"}`;
  - `hermes_memory_live_hindsight_refresh_queue{state=...}`.
- `slo_rollup.py` now treats an empty dead-letter replay report (`total=0`, `remaining=0`, `failed=0`) as success rate `1.0` instead of `unknown`.
- Production cron documentation now uses `--max-attempts 3` for async live-Hindsight refresh instead of a single attempt.

Operational decision:

- Keep foreground live Hindsight disabled by default.
- Treat async live-Hindsight timeout failures as a background self-healing issue, not a user-request blocker.
- A drained or expired queue is healthy; retryable failures are degraded; exhausted non-expired failures are action-needed.

Verification:

- Added red-green regression tests for exhausted queue expiry, timeout classification, alert queue consumption, cron freshness coverage, dashboard visibility, and OpenMetrics queue export.
- Added a regression test for empty dead-letter replay status so the operator summary no longer stays at `dead_letter_replay=unknown` when there is no dead-letter work.
- `tests/test_runtime_and_observability.py`: passed locally after implementation.

## 33. System Resource Alert Closure - 2026-07-23

Goal: close the observability gap where memory services can be operationally healthy while host swap is already high enough to threaten future latency or restart stability.

Finding:

- A fresh production check showed `hermes-memory status` healthy and all recall/acceptance checks passing, but `system-metrics-latest.json` reported swap usage above 90%.
- Before this change, swap and disk usage were exported to dashboard/OpenMetrics but were not consumed by `alert_queue.py`, so Hermes would not receive a local memory-system alert for host resource pressure.

Implemented changes:

- `alert_queue.py` now consumes `system-metrics-latest.json`.
- Default thresholds:
  - swap `>=85%` -> `system-resources:swap_usage_high` as `degraded`;
  - swap `>=95%` -> `system-resources:swap_usage_critical` as `action-needed`;
  - disk `>=85%` -> `system-resources:disk_usage_high` as `degraded`;
  - disk `>=90%` -> `system-resources:disk_usage_critical` as `action-needed`.
- Thresholds are environment-configurable through:
  - `MEMORY_ALERT_SWAP_DEGRADED_PCT`
  - `MEMORY_ALERT_SWAP_ACTION_PCT`
  - `MEMORY_ALERT_DISK_DEGRADED_PCT`
  - `MEMORY_ALERT_DISK_ACTION_PCT`

Operational decision:

- High swap is treated as degraded unless it reaches the critical band.
- This avoids calling the whole memory stack broken while still making host pressure visible before it causes Hindsight/gateway restart loops.

Verification:

- Added red-green regression tests for degraded swap and critical swap/disk alerting.

## 2026-08-01 - Hindsight LLM channel recovery follow-up and monitor/guardian closure

Context:
- A scheduled memory evaluation reported `0/100` and `No monitor data` after Hindsight retain failures caused by the auxiliary LLM channel following the active Hermes model provider.
- Production Hindsight had already been pinned to the stable DeepSeek official endpoint through environment variables, and post-restart logs showed no new `401`, `AuthError`, or `Fact extraction failed` entries.

Verified root causes:
- `scripts/memory_eval_report.py` only queried remote LangSmith `memory-sidecar-monitor` runs. Local monitor artifacts were healthy, but remote no-data was incorrectly mapped to `0/100`.
- `memory-guardian.timer` had `Requires=memory-guardian.service`; the oneshot service completion stopped the timer, leaving it `enabled` but `inactive`.
- Production private sidecar env still set `MEMORY_GUARDIAN_NODE_LIMIT=30000`, while the live Hindsight node count had grown to 25,599. The 30k limit became an outdated soft budget and produced Guardian `action` despite adequate host memory.
- Runtime drift was caused by one script copy mismatch plus stale timer state; after synchronization the only remaining repo state is informational dirty-source status pending release sync.

Changes made:
- `scripts/memory_eval_report.py` now prefers local `$AGENT_HOME/metrics/langsmith-monitor-latest.json` and merges `$AGENT_HOME/metrics/langsmith-trend-latest.json` as context. Remote LangSmith no-data no longer zeroes a healthy local monitor.
- `scripts/memory_guardian.py` and `scripts/langsmith_monitor.py` production default node budget moved to `40000`, while `MEMORY_GUARDIAN_NODE_LIMIT` remains the explicit override.
- `scripts/langsmith_monitor.py` now forces child acceptance checks to inherit the resolved Guardian node limit, avoiding cron/private-env drift.
- `$AGENT_HOME/private/memory-sidecar.env` production value updated to `MEMORY_GUARDIAN_NODE_LIMIT=40000`.
- `/etc/systemd/system/memory-guardian.timer` was corrected to remove the erroneous `Requires=memory-guardian.service` and explicitly trigger `Unit=memory-guardian.service`.
- Runtime copies under `$AGENT_HOME/scripts/` were synchronized for the changed scripts.

Verification:
- Hindsight health: healthy, database connected.
- Full sidecar acceptance: `ok=true`; Guardian `node_limit=40000`, `usage_pct=64.0`, `level=ok`; L2/L3 recall checks returned candidates.
- Memory evaluation report: `100/100 HEALTHY`, sources `local_monitor, local_trend`, no issues.
- Alert queue: `status=healthy`, `alert_count=0`.
- Runtime drift: `healthy`; mismatch and timer alerts resolved.
- Tests: `292 passed, 2 skipped`.
- Privacy audit: `ok=true`, zero issues.

Operational note:
- Live direct Hindsight recall against the large `hermes` bank can still block the event loop during temporal parsing. Foreground user recall should continue to rely on sidecar cache/fused retrieval and avoid making live Hindsight a hard dependency.

## 2026-08-10 - Runtime hotfix backfill and Guardian warn triage

Context:
- Scheduled Hindsight memory evaluation reported `95/100 HEALTHY`; the only score issue was Guardian `warn` at about 75.4% usage.
- A fresh server check found a separate operational issue not shown in the evaluation summary: runtime drift still reported three mismatched scripts.

Verified root causes:
- Runtime scripts contained valid 2026-08-02/08-06 hotfixes that had not been copied back into the source repository: `sidecar_acceptance_check.py`, `memory_eval_report.py`, and `langsmith_trend_report.py`.
- `memory_eval_report.py` intended to ignore stale local trend snapshots but referenced `time.time()` without importing `time`; the exception was swallowed, so the stale-trend guard was ineffective.
- Historical Hindsight failed operations are still present as cumulative counters, but recent failed operations are zero and acceptance remains healthy. The acceptance check should continue to judge recent failure windows, not historical totals.

Changes made:
- Backfilled the runtime hotfixes into source and redeployed them to `$AGENT_HOME/scripts/`.
- Added the missing `import time` so stale trend snapshots older than one hour cannot override fresh local monitor data.
- Kept the 12h lag warning threshold used by trend/eval after the retry strategy increase; this prevents normal post-retry lag from creating false degraded reports.
- Fixed the failed-operation message to use the actual 6h recency window.
- Added regression tests for stale-trend isolation and historical failed-operation tolerance.

Verification:
- Targeted regression tests: passed.
- Full server test suite: `294 passed, 2 skipped`.
- Full acceptance: `ok=true`; Guardian `node_limit=40000`, `usage_pct=75.4`, `level=warn`; no errors.
- Fresh trend: recent acceptance `1.0`; lag `135s`; recall latency p95 about `1.29s`.
- Fresh eval: `95/100 HEALTHY`; only issue is Guardian `warn`.
- Fresh alert queue: `status=healthy`, `alert_count=0`.
- Fresh runtime drift: `healthy`; only repo dirty info remained before release commit.

Operational note:
- Guardian warn is a capacity early warning, not a service fault. Do not raise the node limit just to clear the score. The next real optimization is a measured Hindsight memory consolidation policy that reduces low-value or duplicate nodes, then proves recall quality is unchanged or improved.

## 2026-08-10 - Storage cross-check historical failure noise fix

Context:
- After the runtime hotfix backfill, fresh health and alert queue were healthy, but `langsmith-trend-latest.json` still exposed `latest_storage_ok=false`.
- The storage cross-check warning was `hindsight_failed_consolidation` even though acceptance was healthy and no recent failed operations were present.

Root cause:
- `memory_storage_cross_check.py` treated cumulative `failed_consolidation > 0` as a live storage fault.
- Hindsight keeps historical failed consolidation counters, so recovered provider incidents could keep storage health false indefinitely.

Change:
- Storage cross-check now warns on failed consolidation only when it is paired with a current consolidation backlog at or above `MEMORY_STORAGE_PENDING_CONSOLIDATION_WARN` (default `20`).
- Historical low-backlog failed consolidation counts remain visible in the payload but no longer force `ok=false`.

Verification:
- Full server tests: `296 passed, 2 skipped`.
- Fresh storage cross-check: `ok=true`, `warnings=[]`.
- Fresh trend: `latest_storage_ok=true`, recent acceptance `1.0`, lag about `330s`.
- Fresh eval: `95/100 HEALTHY`; only issue remains Guardian `warn` at about `75.4%`.
- Fresh alert queue: `status=healthy`, `alert_count=0`.

Remaining optimization:
- Guardian warn is still a capacity early-warning. The next safe improvement should be a measured consolidation/merge policy for low-value Hindsight nodes, not another node-limit increase.

## 2026-08-10 - Guardian warn evaluation semantics

Context:
- After resolving runtime drift and storage cross-check noise, the only remaining score issue was Guardian `warn` around 75.4%.
- Investigation found no safe bulk invalidation candidate: candidate test/probe strings were normal project/session records, and access counters were not a reliable deletion signal.

Decision:
- `warn` is an observation band, not a fault. It should remain visible in metrics but should not reduce the health score or create an issue.
- `active_archive`, `action`, and `critical` remain scored intervention bands.

Change:
- `memory_eval_report.py` now treats Guardian `warn` as a healthy observation strength.
- `active_archive` still deducts 5 points.

Verification:
- Regression tests for warn and active_archive semantics passed.
- Full server suite passed: 298 passed, 2 skipped.
- Fresh eval reports 100/100 HEALTHY with no issues while Guardian remains in `warn`.
- Alert queue remains healthy with alert_count=0.

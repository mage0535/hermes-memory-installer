# 多 Agent 共享记忆部署方案（规划，未实施） / Multi-Agent Shared Memory Deployment Plan (planned, not implemented)

> 状态 / Status: **规划**。当前只交付 Hermes + OpenMausBot 组合部署（`hermes_memory/deploy.py`）。有客户需要其他 agent 时，按本方案扩展。
> **Planned.** Only the Hermes + OpenMausBot combined deploy ships today (`hermes_memory/deploy.py`). Extend along this plan when a customer needs other agents.
> 调研日期 / Research date: 2026-12-23。各 agent 的配置格式变化很快，实施前须重新核实。/ Agent config formats change quickly; re-verify before implementing.

## 1. 目标 / Goal
客户的多个 agent 共用同一套记忆：同一个启动器（launcher）、同一个 Lite 库或同一个 Hindsight bank。安装器负责识别客户机器上的 agent，并自动加载对应的接入策略。
Several of a customer's agents share one memory: one launcher, one Lite DB or one Hindsight bank. The installer detects the agents on the customer's machine and loads the matching integration strategy.

## 2. 核心设计 / Core design
1. **统一启动器 / Single launcher**：沿用 `deploy.py` 生成的 `<prefix>/bin/hermes-memory-mcp`，模式与环境变量都写在启动器里。每个 agent 只注册一个无参数命令，这样就绕开了各 CLI 在参数和环境变量传递上的差异；切换 Lite/Pro 时只需改启动器。
   Reuse the `<prefix>/bin/hermes-memory-mcp` that `deploy.py` generates, with the mode and env baked in. Each agent registers one argument-less command, which sidesteps every CLI's argument/env quirks; switching Lite/Pro only changes the launcher.
2. **优先使用官方 CLI / Prefer the official CLI**：只要 agent 提供 `mcp add`，就调用它，不直接编辑配置文件，以免配置格式升级后出错。
   When an agent offers `mcp add`, call it instead of editing its config files, so format upgrades can't break the integration.
3. **有证据才写文件 / Write only with evidence**：没有官方文档的格式，只合并进客户机器上**已存在、且结构吻合**的文件；否则只生成可粘贴的片段和操作指引。
   For formats without official docs, merge only into a file that **already exists on the customer's machine with a matching structure**; otherwise only produce a paste-ready snippet and steps.
4. **安全默认 / Safe defaults**：先预览、确认后再写（`--yes` 跳过确认），写前备份，用标记块保证幂等，绝不覆盖客户已有的同名条目（同名即冲突，中止执行），写后验证 `tools/list`，并支持回滚。
   Preview then confirm (`--yes` skips the prompt), back up before writing, keep writes idempotent with marked blocks, never overwrite an existing same-name entry (a name clash is a conflict that aborts the run), verify `tools/list` afterwards, and support rollback.
5. **行为指引（可关闭）/ Behaviour instructions (opt-out)**：在 agent 的指引文件中写入带标记的段落，告诉它何时调用 `memory_recall`、`memory_remember`，因为 MCP 只提供工具，不保证 agent 会主动使用。
   Add a marked block to the agent's instruction file saying when to call `memory_recall` / `memory_remember`: MCP only provides the tools and doesn't make the agent use them.
6. **避免重复 / Avoid duplication**：检测 agent 自带的原生记忆（Hermes `memory.provider`、OpenClaw `plugins.slots.memory`），存在时只提示，不接管。
   Detect the agent's native memory (Hermes `memory.provider`, OpenClaw `plugins.slots.memory`); if present, inform only and don't take over.
7. **数据治理 / Data governance**：开发类 agent 写入的记忆默认放进独立的 bank 或打上来源标签，避免污染业务机器人的记忆。境外云模型（例如 Codex、Gemini）会读取召回结果，因此涉及跨境数据时需要客户自行确认合规。
   Memories written by coding agents go to a separate bank or carry a source tag by default, so they don't pollute business-bot memory. Overseas cloud models (e.g. Codex, Gemini) read recall results, so the customer must confirm compliance whenever cross-border data is involved.

## 3. 分层与已核实事实 / Tiers and verified facts
| 层 / Tier | Agent | 接入 / Method | 依据 / Evidence | 核实 / Verified |
|---|---|---|---|---|
| T1 | Claude Code | `claude mcp add -s user <name> -- <launcher>` | 本地 `claude mcp add --help`（2.1.x）/ local `claude mcp add --help` (2.1.x) | ✅ |
| T1 | Gemini CLI | `gemini mcp add -s user <name> <launcher>`；`gemini mcp remove -s user <name>`；`~/.gemini/settings.json` `mcpServers` | 官方 `docs/tools/mcp-server.md` / official `docs/tools/mcp-server.md` | ✅ |
| T1 | Qwen Code | `qwen mcp add --scope user <name> <launcher>`；`~/.qwen/settings.json` `mcpServers` | 官方 qwen-code-docs / official qwen-code-docs | ✅ |
| T1 | OpenClaw | `openclaw mcp add <name> --command <launcher> [--no-probe]`；`openclaw mcp unset <name>`；`openclaw mcp list --json`；配置键 `mcp.servers` / config key `mcp.servers` | 官方 docs.openclaw.ai/cli/mcp / official docs.openclaw.ai/cli/mcp | ✅（无 scope 参数）/ (no scope flag) |
| T1 | CodeBuddy CLI | 待定 / TBD | 官方文档抓取被拦截 / official doc fetch blocked | ❌ |
| T2 | Codex | `~/.codex/config.toml` 中的 `[mcp_servers.<name>]`，含 `command`、`args` / with `command`, `args` | 客户真实配置文件（Windows）/ a customer's real config file (Windows) | ✅ 格式（CLI 命令未核实）/ format (CLI command unverified) |
| T2 | VS Code / Copilot | `~/.copilot/mcp-config.json`，键 `mcpServers`，`"type":"stdio"` / key `mcpServers`, `"type":"stdio"` | 官方 VS Code 文档 / official VS Code docs | ✅ |
| T2 | Cline CLI | `~/.cline/data/settings/cline_mcp_settings.json`（可被 `CLINE_MCP_SETTINGS_PATH` 覆盖），键 `mcpServers` / (overridable via `CLINE_MCP_SETTINGS_PATH`), key `mcpServers` | 官方 docs.cline.bot / official docs.cline.bot | ✅ |
| T2 | Devin Desktop（原 Windsurf / formerly Windsurf） | `~/.config/devin/mcp_config.json`；键名未知 / key name unknown | 官方 docs.devin.ai / official docs.devin.ai | ⚠️ 只合并进已存在且结构吻合的文件 / merge only into an existing, matching file |
| T2 | Cursor | `~/.cursor/mcp.json`，键 `mcpServers`（来自第三方资料）/ key `mcpServers` (third-party sources) | 官方文档被重定向，未能读取 / official doc redirected, not read | ⚠️ 同上 / same as above |
| T3 | Trae / 通义灵码（Qoder CN）/ CodeBuddy IDE / Trae / Tongyi Lingma (Qoder CN) / CodeBuddy IDE | 生成 `mcpServers` 片段并给出界面操作指引 / generate an `mcpServers` snippet plus UI steps | 路径随版本和地区变化 / paths vary by version and region | 只出指引 / guidance only |

## 4. 实施步骤（有需求时） / Implementation steps (when needed)
1. 新增 `hermes_memory/agent_setup.py`，定义策略注册表，每个 agent 一条：检测规则、注册方式、指引文件、原生记忆检测。
   Add `hermes_memory/agent_setup.py` with a strategy registry, one entry per agent: detection rule, registration method, instruction file, native-memory check.
2. T1 运行前先解析 `<cli> mcp add --help`，确认预期参数存在；不满足时降级为 T3 片段。
   Before running a T1 agent, parse `<cli> mcp add --help` to confirm the expected flags exist; fall back to a T3 snippet otherwise.
3. 复用 `deploy.py` 的启动器、备份清单、冲突检测和回滚。
   Reuse `deploy.py`'s launcher, backup manifest, conflict detection and rollback.
4. 验收标准：每个 T1/T2 agent 都有"检测→预览→写入→验证→回滚"单元测试，并在至少一台真实机器上端到端跑通。
   Acceptance: every T1/T2 agent has detect → preview → write → verify → rollback unit tests and passes end to end on at least one real machine.

# 设计与借鉴来源

作者：17hwliao。此页只在了解实现或维护 Skill 时读取。

## 总体设计

Zeleader 定位为**轻量化、跨宿主的开发流程与状态守护 Skill**：它负责需求风险分级、Stage Brief 契约锚定、恢复导向 Checkpoint、Floor/Truth 定向验证回执、默认 Settle 交付与跨宿主交接；具体代码审查由统一 Review 流程（或并装的 `light-code-review`）承担，多 Agent 并行调度由宿主 `orchestration` 承担，不在 Skill 内部重复造一套完整的 IDE 或运行时 Harness。

### 五条最高设计原则

1. **计划服务于执行**：已有明确需求、完整任务书或有效授权时直接复用，不因任务规模重开审批门控。
2. **检查点服务于恢复**：短任务跳过 `checkpoint`，仅在独立模块完成、关键验证、遇阻或交接前批量记账，避免无意义高频调用。
3. **验证必须有真实依据**：通过 `scripts/verification.py` 实跑已授权命令生成 `executor_receipt`（`shell=False`、防吞错/空命令伪造），缺可信回执保持 Fail-Closed（`unverified`），并诚实声明独立 Skill 无法观测宿主全部外部编辑的能力边界。
4. **已通过的证据尽量复用**：回执绑定 `scope` 文件快照，只使受修改影响的范围失效（Post-Edit 定向失效），修改无关文档不迫使已通过的代码测试重跑。
5. **默认完成后直接交付**：无后续候选工作时默认静默 `closed`（Settle），仅在确有决策价值或用户显式要求选择时提示一次；用户忽略旧待选直接开启新任务时，自动将旧阶段记为 `superseded`，不卡死流程。

### 双层状态与并发架构（v1.6.0）

- **项目级共享账本（`scripts/project_state.py`）**：按解析后 `project_root` 的 SHA-256 存在受控的跨宿主目录（默认 `~/.zeleader/projects`，与项目 Git 仓库解耦），维护 `state_version`、`plan_revision`、`plan_hash`、Stage Brief、`steps`、`checkpoints`、`receipts` 与 `ownership`（当前修改权归属）。任何写入在文件锁内校验乐观锁与所有权，冲突返回 `code: "conflict"` 且原子中止，防止多 Agent 覆盖彼此成果。
- **宿主会话级账本（`scripts/stage_gate.py`）**：保留在各宿主独立目录（`<HOST_ROOT>/state/zeleader`），按 `session_id` 分隔，维护 `turn_id`、`auto_count`、通知去重、`muted` 本会话偏好及阶段镜像；100% 兼容 v1.5 历史 `schema: 1` 文件与 Codex Hook 协议。
- **单源零分叉分发（`scripts/sync_hosts.py`）**：三端宿主（Codex / Antigravity / Claude）运行逐字节一致的同一份源码，通过脚本相对路径动态推导状态目录，由 `sync_hosts.py` 统一刷新 `RELEASE.json`、校验 SHA-256 并镜像同步。

### v1.6.1 核心演进与加固摘要

- **决策风险分级与结构化选择题**：以 L-1 / L0 / L1 / L2 分级替代固定“最多问 2 题”，明确跨宿主展示降级策略（详见 [plan-and-verify.md](plan-and-verify.md)）。
- **Stage Brief + Revision 乐观锁 + Checkpoint**：支持 `non_goals`/`contracts`/`verify_cmds`/`plan_ref`/`steps` 与 `expected_revision`/`expected_state_version` 校验；`plan` 同键幂等走 `plan_hash` 对称比对，`amend` 仅修改说明性字段时保留步骤执行进度；强制 `skipped` 附合法原因，连续同错无新输入自动升级 `blocked` 并提示停止死循环重试。
- **两阶段无锁实跑验证与防绕过门禁**：`--action verify` 先在短锁内做前置所有权与 CAS 预检，再无锁执行命令（避免阻塞其他并发 Agent），最后二次短锁校验提交；`verification.py` 对任意大小文件统一 64 KiB 流式 SHA-256、空/缺/符号链接 scope 置 `scope_valid=false`（Fail-Closed）、自动脱敏命令与输出中的凭据、`unittest` 发现 0 测试强制判 `failed`；`complete` 强校验 `layer`/`kind` 一致性、`not_applicable` 不得冒充 `met`、按 `verification_id` 拦截最新失败回执与隐藏失败，且支持 `--strict-exit` 对失败返回退出码 `2`。
- **权威项目账本与跨宿主修改权**：`scripts/project_state.py` 强制单调 `plan_revision`/`edit_revision`、禁止旧会话复活已终结阶段或覆盖其他活动阶段；`handoff_id` 认领须达 `dispatched`、匹配目标会话且一次性消费，人类接管交接中阶段后自动重置 `handoff_*` 为 `active`；`mute` 与跨项目 `superseded` 同步回写原项目账本，并提供 `--action project-prune` 显式清理陈旧已终结项目账本。
- **默认 Settle 与 `superseded`**：无后续默认直接 `closed`（保留 `--offer-choice` 与 `--no-offer`）；旧 `awaiting_choice` 被新实质任务替代时记为独立终态 `superseded`。

## 思路参考

- [softaworks/agent-toolkit · session-handoff](https://github.com/softaworks/agent-toolkit/tree/main/skills/session-handoff)：参考保存关键上下文、核对接续材料的做法（曾评估版本 `3027f20f3181758385a1bb8c022d4041dfb4de84`）。
- [OthmanAdi/planning-with-files](https://github.com/OthmanAdi/planning-with-files)：参考以文件保留任务状态和决定的做法。
- [obra/superpowers](https://github.com/obra/superpowers)：参考在工作节点审查变更的做法。
- [carbonhq-labs/ade（Carbon ADE）](https://github.com/carbonhq-labs/ade)：参考独立 Plan 视图、结构化选择题卡片与清晰任务收拢（Settle）体验；Carbon ADE 当前 `plan.ts` 采用会话内存保存 Plan，本版本的跨会话持久化与共享乐观锁为 Zeleader 自身增强实现。
- [thecarbonlayer/carbon](https://github.com/thecarbonlayer/carbon)：参考防伪造验证回执、最后修改后验证（Post-Edit）、Fail-Closed 与 Floor / Truth 两层验证理念；本版本明确界定了独立 Skill 与宿主全托管 Harness 的能力边界。
- [TeamRetroHQ · ai-session-retro](https://github.com/TeamRetroHQ/teamretro-skills/tree/main/skills/ai-session-retro)：v1.1.0 后续方向组织思路参考，详见 [扩展 Skill 选型](extensions.md)。

以上均为设计参考，不是运行依赖，本发行包不包含任何第三方源码。

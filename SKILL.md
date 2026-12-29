---
name: zeleader
description: 被动跟随多步骤开发：只读探索与决策风险分级、结构化选择题、Stage Brief 与版本乐观锁、关键节点恢复、Floor/Truth 定向防过期验证，默认直接交付，仅在必要时选择后续、Review或交接。普通Review限本阶段，全量Review需明确要求，修复后定向复核。
metadata:
  author: "17hwliao"
  version: "1.6.1"
---

# 阶段领航 / Zeleader

个人开发工作流：只读探索 → 按决策风险分级对齐 → Stage Brief 固定版本 → 直推执行与关键节点记账 → Floor/Truth 定向验证 → 默认 Settle 直接交付，仅在确有决策价值时选择后续、Review 或交接。默认被动触发，无需输入 `$zeleader`；自动采用流程不代表用户批准 Review 或交接。

## 被动触发与决策风险分级

纯问答、学习 Git/worktree、讨论本 Skill、仅谈未来想法及 **L-1 简单小修**（局部 Bug 小修、参数微调、文案修改）直接处理，不建立阶段、不弹选择。显式保存、恢复或审查请求直接按已授权范围执行。

多步骤开发或主要模块进入流程后，**先做有界只读探索**（定位相关源码、配置、调用链与测试入口，能查代码推导的禁止问用户），再按**决策风险（非改动规模）**分级（详表与跨宿主展示降级见 [规划与验证规范](references/plan-and-verify.md)）：

> **最高优先级复用规则**：已有明确需求、完整任务书或有效授权时，直接复用其决策结果进入执行，不因任务规模重新启动审批或文档门控。

- **L0（明确任务）**：无选错即返工的分岔（即使涉及多文件，只要需求/任务书清晰）→ 0 提问，简述目标、不做项与验收命令后直接开工。
- **L1（存在关键实现分岔）**：仅把选错会返工的 1–3 个分岔做成**结构化选择题**（每题带推荐项、推荐理由与主要代价；支持一键接受全部推荐、跳过或自定义补充），一次收齐答案后直接推进，不再二次审批计划。
- **L2（架构重构 / 重大契约变更 / 不可逆迁移 / 需求模糊）**：先产出完整 Plan 与 Stage Brief（含版本标识），明确「批准直推 / 继续打磨 / 放弃」出口；获准后连续推进。

## Stage Brief、关键节点恢复与乐观锁

阶段以可独立验收的完整成果划分（配置、实现、测试、文档归入同一工作包）。登记阶段时读取 [阶段状态接口](references/stage-state.md)，优先用 `--json`、stdin 或快捷 CLI 参数低摩擦调用 `scripts/stage_gate.py`（共享项目级账本 + 宿主会话级账本双层同步）：

- **Stage Brief**：`plan` 除 1–5 条行为 `criteria` 外，按需固定 `decision_level`、`non_goals`、`contracts`、`verify_cmds`、`plan_ref` 与有序 `steps`，生成稳定 `plan_revision` 与 `plan_hash`。
- **并发与修改权保护**：写入 `amend`/`checkpoint`/`verify`/`complete` 支持 `expected_revision` / `expected_state_version` 乐观锁；跨会话/跨宿主协作由项目级账本维护 `ownership`，防止多 Agent 覆盖彼此成果，接手需显式 `claim` 或走交接移交。
- **恢复导向 Checkpoint**：短任务无需记账；仅在完成独立模块、通过关键验证、遇阻、切换路线或交接前批量提交 `checkpoint`（不触发弹窗）。步骤状态区分 `pending`/`running`/`completed`/`failed`/`blocked`/`skipped`/`stale`；`skipped` 必须给合法原因，**禁止把缺环境未执行的必要步骤标为 `skipped` 绕过验收**。
- **有依据重试与停止**：每次重试必须带新输入、新证据或修复后的实现；相同错误且无新输入禁止原样死循环，连续同根因失败标为 `blocked` 换路并报告缺口。
- **范围变更与取消**：明确改范围用 `amend`（保留历史快照、`plan_revision+1`、使旧证据失效）；取消用 `cancel`。派发交接后先核实修改权，不单方面取消。首次演练可参照[完整案例：导出订单 CSV](references/csv-export-example.md)。

## Floor / Truth 定向验证与默认 Settle 交付

授权工作包直推到底、先完成再交付；读一次即停，同命令同结果不重复执行，改完并测过即收尾。优先靠自动化测试收拢缺陷，不把基础问题留给人工试错；用户确认完成后即收尾，不追加手动体验验收。验收核对 ≠ AI Review。

- **独立可信验证（`verify`）**：通过 `scripts/stage_gate.py --action verify`（底层 `scripts/verification.py`）直接执行已授权命令生成 `executor_receipt`（或登记 `host_tool`/`artifact` 外部回执），绑定 `layer`（`floor` 基础基线 / `truth` 真实行为）、`scope` 文件快照与 `plan_revision`。独立 Python Skill 无法观测宿主全部外部编辑；缺可信回执保持 `unverified`，绝不伪造通过。
- **Post-Edit 定向失效与 Fail-Closed**：`complete` 复核关联回执的 `scope` 文件快照；改无关文件（如 README）可安全复用已通过的代码回执，改了受影响范围或 `plan_revision` 变化则精确标 `stale` 并阻断完成（Fail-Closed）。最终交付明确分开报告 **Floor** 与 **Truth** 状态及未覆盖项。
- **默认直接交付（Settle）**：全部标准满足且无后续工作时，默认静默 `closed` 并直接交付结果（零多余菜单）；仅在存在新候选工作（`has_next=true`）、高价值交接收益或用户明确希望选择 Review（`--offer-choice`）时提示一次 `awaiting_choice`。
- **不卡死的 `superseded` 收拢**：若上阶段停在 `awaiting_choice` 而用户直接提出新的实质开发任务，新 `plan` 自动将旧阶段记为 `superseded`（记录 `superseded_by`），不报错阻塞；若用户只是追问解释、报旧 Bug、要求 Review 或静默，则留在原阶段处理。同一阶段仍只主动提示一次；`mute`/`resume` 按本会话保存。

## 选择、Review 与跨宿主交接

- **Review**：阶段完成不自动授权 Review；直接要求或选择后按[统一 Review 流程](references/review.md)执行（默认 `stage`，明确要求才 `full`，修复后走[定向复核](references/review-followup.md)，风险卡见[风险卡](references/risk-checks.md) A–E 段）。中途或新要求用 `review-start` 登记独立 `request_id`，完成后写回 `review-result`。
- **交接与跨宿主恢复**：仅在用户明确选择交接或要求保存/恢复时读取[保存与接续](references/handoff.md)。交接校验用 `scripts/handoff_check.py`（支持独立 `--check-hashes` 与 `--check-git`）。跨 Codex / Antigravity / Claude 接续时，接手方先只读核验项目级账本（`project-status`）与交接文档，再经 `claim` 取得修改权继续。

## 成本、Hook 与可靠性

日常回合不跑 `status`；Hook 仅做轻量化旁路（`PostCompact(auto)` 只计数不触发提醒，空 `SessionStart` 不落盘，恢复/压缩后仅注入一次短状态，`Stop` 非阻断记录提示可见性，24 小时有界惰性清理过期闲置会话，显式清理用 `--action prune`）。讨论或修改本 Skill 不套用自身提醒。流程与设计来源见[设计与来源](references/design.md)。旧名 `stage-pilot`，调用名 `$zeleader`。

# 阶段状态接口（双层账本与验证回执）

仅在登记阶段、记录关键恢复点、执行验证回执、阶段末核对、跨宿主交接或排查 Hook 时读取。常规回合不用运行 `status`。语义判断由 Agent 完成；脚本守卫状态不变量、乐观锁、修改权、回执新鲜度与去重，不能独立证明宿主外的隐蔽修改或人工批准本身为真。

## 一、双层状态存储与多宿主默认路径

`scripts/stage_gate.py` 为多宿主统一单源脚本（Python 3.10+ 标准库），维护两层状态：

1. **宿主会话级账本（Session Ledger）**：保存 `session_id`、`turn_id`、`auto_count`、通知去重、`muted` 本会话偏好及当前会话阶段镜像。
   - 目录优先级：`--state-dir` > `ZELEADER_HOME` > 旧变量 `STAGE_PILOT_HOME` > 按安装路径 `<HOST_ROOT>/skills/<name>/scripts/stage_gate.py` 自动推导 `<HOST_ROOT>/state/zeleader` > 回退 `~/.codex/state/zeleader`。
2. **项目级共享账本（Project Ledger，`scripts/project_state.py`）**：保存 `project_root`、`state_version`、`plan_revision`、`plan_hash`、Stage Brief、步骤、Checkpoints、验证回执与 `ownership`（当前修改权归属），实现跨 Codex / Antigravity / Claude 共享与并发冲突保护，且存放在项目仓库之外，不污染 Git。
   - 目录优先级：`--project-state-dir` > `ZELEADER_PROJECT_STATE_DIR` > 标准宿主默认状态目录时共用 `~/.zeleader/projects` > 自定义/测试 `--state-dir` 时隔离至 `<state_dir>/_projects`。

| 宿主 | 技能目录 | 宿主会话状态目录 | 跨宿主项目共享状态目录 |
| --- | --- | --- | --- |
| Codex | `~/.codex/skills/zeleader` | `~/.codex/state/zeleader` | `~/.zeleader/projects` |
| Antigravity | `~/.gemini/config/skills/zeleader` | `~/.gemini/config/state/zeleader` | `~/.zeleader/projects` |
| Claude | `~/.claude/skills/zeleader` | `~/.claude/state/zeleader` | `~/.zeleader/projects` |

`session_id` 解析顺序：显式 `--session-id` > `ZELEADER_SESSION_ID` > `CODEX_THREAD_ID` > `ORCA_AGENT_SESSION_ID` > `CLAUDE_SESSION_ID` > `ANTIGRAVITY_CONVERSATION_ID`。

## 二、低摩擦传参方式

支持三种输入方式，并可与高频直传 CLI 参数组合（显式参数覆盖 JSON 同名字段；`--input-file` 与 `--json` 互斥）：

1. **快捷直传参数**：`--phase-key`、`--title`、`--project-root`、`--decision-level`（`L-1`/`L0`/`L1`/`L2`）、`--criterion`、`--non-goal`、`--contract`、`--verify-cmd`、`--plan-ref`、`--step`、`--related-file`、`--confirmed`、`--human-confirmed`、`--approval-note`、`--expected-revision`、`--expected-state-version`、`--completed-step`、`--current-step`、`--next-step`、`--remaining-risk`、`--edited`、`--layer`（`floor`/`truth`）、`--scope`、`--source`、`--kind`、`--result`、`--receipt-id`、`--timeout`、`--offer-id`、`--choice`、`--review-mode`/`--mode`、`--request-id`、`--followup`、`--summary`、`--safe`、`--verified`、`--has-next true|false`、`--no-offer` / `--offer-choice`、`--require-receipts`、`--next-action`、`--benefit`、`--handoff-id`、`--handoff-status`、`--target-thread-id`、`--evidence`、`--max-age-days`、`--idle-days`、`--dry-run`；`verify` 实跑命令在末尾以 `-- <cmd> <args...>` 传入。
2. **内联 JSON 或 stdin**：`--json '{...}'` 或 `--input-file -`（仅非 `hook` 动作）。
3. **JSON 文件（向后兼容）**：`--input-file '<路径>'`（UTF-8）。

```sh
# 1. 登记 Stage Brief（含不做项、步骤、验收命令）
python -B -X utf8 scripts/stage_gate.py --action plan --phase-key orders-csv --title "导出订单" --project-root "/abs/project" --decision-level L0 --criterion "仅导出已付款订单" --non-goal "不改数据库表结构" --step "实现导出函数" --step "补充单测" --confirmed

# 2. 实跑定向验证并生成绑定 scope 快照的可信回执
python -B -X utf8 scripts/stage_gate.py --action verify --phase-key orders-csv --layer floor --scope scripts --scope tests -- python -B -X utf8 -m unittest discover -s tests

# 3. 关键节点批量记录 Checkpoint
python -B -X utf8 scripts/stage_gate.py --action checkpoint --phase-key orders-csv --completed-step s1 --completed-step s2 --summary "核心模块与单测落地"

# 4. 跨宿主/跨会话查询项目共享进度或显式接管修改权
python -B -X utf8 scripts/stage_gate.py --action project-status --project-root "/abs/project"
python -B -X utf8 scripts/stage_gate.py --action claim --project-root "/abs/project" --phase-key orders-csv --human-confirmed --approval-note "切换至当前会话继续"
```

## 三、动作契约总表

| action | 请求字段与行为 |
| --- | --- |
| `status` | 只读本会话简短状态、压缩数和当前阶段。`--full` 返回原状态，不写锁或迁移文件。 |
| `project-status` | 无需 `--session-id`；传 `project_root`，只读项目级共享账本的 `state_version`、`plan_revision`、步骤、验证摘要与 `ownership`。 |
| `plan` | `phase_key,title,project_root,criteria,confirmed:true`；可选 `decision_level,non_goals,contracts,verify_cmds,plan_ref,steps,task,baseline,related_files`。计算 `plan_hash` 并同步项目级账本。若上阶段为 `awaiting_choice`，自动将其收拢为 `superseded`（记录 `superseded_by`）；若上阶段仍为 `active`/`review_*`/`handoff_*` 或由另一会话持有修改权，则拒绝覆盖。 |
| `amend` | `phase_key,human_confirmed:true,approval_note` + 新 `criteria`（及/或 `non_goals`/`contracts`/`verify_cmds`/`steps`/`plan_ref`），支持 `expected_revision` / `expected_state_version` 乐观锁。递增 `revision`/`plan_revision`、重算 `plan_hash`、归档快照并使旧验收与旧回执失效。 |
| `checkpoint` | 仅 `active` 可用；支持 CAS 乐观锁与修改权检查。支持批量 `completed_steps`、`step_updates`（7 种状态；`skipped` 须附合法 `skip_reason` 与 `note`；同一 `error_signature` 无新输入连续失败自动标为 `blocked` 并返回 `stop_recommended: true`）、`current_step`、`next_step`、`remaining_risks`、`edited: true`（递增 `edit_revision`）。不触发弹窗。 |
| `verify` | 两阶段无长锁执行：先在短锁内校验所有权、状态、CAS 与 `receipt_id` 唯一性，释放锁后执行命令（`shell=False`、防吞错/零测试发现假绿灯、流式 SHA-256 快照与敏感凭据脱敏），完成后复核版本落盘；支持 `--verification-id` 稳定标识与 `--strict-exit`（失败返回码 `2`）。 |
| `claim` | 跨会话/跨宿主接管项目修改权：传 `project_root`（可选 `phase_key`、`expected_revision`、`expected_state_version`）。凭 `handoff_id` 接管时须已到达 `dispatched`（`rank >= 3`）、匹配目标会话且一次性消费（同会话幂等、他会话拒绝）；人工授权接管可自动复位 `handoff_*` 为 `active`；禁止认领 `cancelled`/`superseded`。 |
| `complete` | 仅 `active` 可用；校验 CAS、项目账本权威版本（防终态复活与版本回退）与必需步骤。`checks` 引用 `receipt_id` 时强校验 `layer`/`kind` 匹配、`plan_revision`（含 `not_applicable`，且 `not_applicable` 不可支撑 `met`）、非空完整 `scope` 快照、以及同 `verification_id` 不存在更新的失败回执；当前 `plan_revision` 存在未解决失败回执时一律 Fail-Closed（`verification_failed`）；`require_receipts=true` 要求 `command` 项绑定新鲜有范围回执。`has_next=false` 且未传 `--offer-choice` 时默认静默 Settle（`closed`）。 |
| `project-prune` | 无需 `--session-id`；支持 `--max-age-days`（默认 60）与 `--dry-run`，显式清理全部阶段均已终结的陈旧项目级账本。 |
| `choose` | `phase_key,offer_id,choice,human_confirmed:true,approval_note`；`choice` 为 `continue`/`review`/`handoff`/`both`/`close`。 |
| `review-start` | 已存在匹配阶段时记录直接 Review、范围切换或修复复核（`request_id`、`mode: stage|full`、`followup`）。 |
| `review-result` | 写回 Review 结果（`verified:true`、`summary`、`mode`、匹配 `request_id`）。 |
| `handoff-progress` | 按序记录 `saved`/`created`/`verified`/`dispatched`/`started`/`blocked`；`dispatched` 后锁死源端 `amend`/`cancel`。 |
| `cancel` | 如实取消未派发阶段（`cancelled`），同步项目级账本，不伪造完成。 |
| `mute` / `resume` | 按本会话关闭/恢复提醒；`mute` 将 `awaiting_choice` 收拢为 `dismissed`。 |
| `prune` | 无需 `--session-id`；支持 `--max-age-days`（30）、`--idle-days`（7）、`--dry-run`，仅清理过期且无活跃阶段的陈旧会话文件，不删活跃或损坏文件。 |

## 四、并发冲突与错误返回约定

当乐观锁（`expected_revision` / `expected_state_version`）或跨 Agent `ownership` 校验失败时，CLI 返回退出码 `1` 与 `{"error": "...", "code": "conflict"}`，且**会话账本与项目账本均不写入**（双侧原子回滚，保留既有成果）。调用方应先 `project-status` 读取最新差异，再决定仅重做受影响部分或走 `claim` 接管。

## 五、Hook、清理与历史兼容

- 兼容入口 [scripts/compaction_reminder.py](../scripts/compaction_reminder.py) 与现有 `hooks.json` 保持 100% 向后兼容；`SessionStart`/`UserPromptSubmit`/`PostCompact(auto)`/`Stop` 行为不变，v1.5 历史 `schema: 1` 会话账本无损读取。
- `Stop` 仅做非阻断式可见性记账；Hook 写入后每 24 小时最多惰性清理 50 个过期新闲置会话，升级前的历史账本保留至显式 `--action prune`。配置模板见 [codex-hooks.example.json](../hooks/codex-hooks.example.json)。

<p align="center">
  <img src="https://raw.githubusercontent.com/17hwliao/zeleader/main/docs/assets/readme-mark.svg" width="88" height="88" alt="Zeleader · 阶段领航" />
</p>

<h1 align="center">Zeleader · 跨宿主 AI 编程开发工作流 Skill</h1>

<p align="center">
  <strong>风险分级规划 · 乐观锁 Stage Brief · Floor/Truth 防伪验证 · 跨宿主双层接续</strong>
</p>

<p align="center">
  <a href="https://github.com/17hwliao/zeleader/releases"><img alt="版本 v1.6.1" src="https://img.shields.io/badge/version-v1.6.1-2563EB?style=flat-square" /></a>
  <a href="https://github.com/17hwliao/zeleader/actions/workflows/ci.yml"><img alt="CI 状态" src="https://img.shields.io/github/actions/workflow/status/17hwliao/zeleader/ci.yml?branch=main&label=CI&style=flat-square" /></a>
  <a href="LICENSE"><img alt="License Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-0F766E?style=flat-square" /></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B%20stdlib-1B2230?style=flat-square" />
  <a href="https://github.com/17hwliao/zeleader/stargazers"><img alt="GitHub Stars" src="https://img.shields.io/github/stars/17hwliao/zeleader?color=2563EB&style=flat-square" /></a>
</p>

**Zeleader**（阶段领航，旧名 `stage-pilot`，调用名 `$zeleader`）是一款单源零依赖的跨宿主开发工作流 Skill，逐字节一致地运行于 **Codex、Antigravity 与 Claude**。它通过有界只读探索与 **L-1 / L0 / L1 / L2 决策风险分级**消除多余审批，以带乐观锁的 **Stage Brief** 锚定范围与契约，用**两阶段无锁实跑**生成绑定 `--scope` 快照的 **Floor / Truth 验证回执**（Fail-Closed + 定向防过期），并在完成后默认静默 **Settle** 交付，同时通过权威项目账本支持跨宿主安全交接。

<p align="center">
  <strong><a href="#start">快速上手</a></strong>
  · <a href="#architecture">架构与全链路</a>
  · <a href="#highlights">核心亮点</a>
  · <a href="#boundaries">工程边界</a>
  · <a href="#multi-host">三端同步</a>
  · <a href="#faq">常见问题 FAQ</a>
  · <a href="#english">English</a>
</p>

> **工程诚实边界**：纯 Python 3.10+ 标准库、零第三方依赖；所有实跑命令与单测回执均由独立执行器真实采集并落盘脱敏，未覆盖的宿主生命周期与外部手工编辑保持显式声明，绝不越权修改宿主全局配置。

### 视觉与架构预览

<table>
  <tr>
    <td valign="top" width="50%">
      <img src="https://raw.githubusercontent.com/17hwliao/zeleader/main/docs/assets/social-preview.png" width="440" alt="Zeleader 跨宿主 AI 编程工作流 Skill 产品概览：风险分级规划、Floor/Truth 验证回执与双层状态机" /><br />
      <sub><b>Zeleader v1.6.1 产品概览</b> · 1280×640 工程分镜视觉</sub>
    </td>
    <td valign="top" width="50%">
      <img src="https://raw.githubusercontent.com/17hwliao/zeleader/main/docs/assets/architecture-overview.svg" width="440" alt="Zeleader v1.6.1 全链路架构与双层状态机图：展示只读探索、L-1至L2分级、CAS项目账本与两阶段Floor/Truth验证" /><br />
      <sub><b>Zeleader v1.6.1 全链路架构</b> · 主流程、双层账本与三端单源同步</sub>
    </td>
  </tr>
</table>

<a id="highlights"></a>

## 核心亮点

| 使用场景 | 提供的能力与设计 |
| :--- | :--- |
| **复用已有需求，消除多余审批** | **L-1 / L0 / L1 / L2 风险分级**：按返工风险而非文件数分级；已有明确任务书直接复用进入 L0 直推；仅在关键分岔（L1）以结构化选择题一次拍板。 |
| **防漂移、防多 Agent 覆盖** | **Stage Brief + 权威项目账本 CAS**：维护 `plan_revision`、`plan_hash`、`state_version` 与 `ownership`；旧会话不能复活已终结阶段或覆盖新活动阶段，并发冲突原子中止（退出码 `3`）。 |
| **打破“自称通过”验证假象** | **两阶段无锁 `verify` + Floor / Truth 分层**：短锁预检所有权 → 无锁 `shell=False` 实跑命令 → 绑定 `--scope` 64 KiB 流式 SHA-256 快照；自动脱敏凭据、拦截 `unittest` 0 测试空跑与吞错命令。 |
| **避免改文档迫使重跑全量测试** | **Post-Edit 定向证据失效**：回执按 `--scope` 精确判定新鲜度——改 `README.md` 不影响绑在源码上的测试回执；改 `scope` 内文件或升版 `plan_revision` 自动判 `stale`（Fail-Closed）。 |
| **恢复导向进度与死循环止损** | **批量 `checkpoint` + 重试守卫**：短任务不频繁记账，关键节点批量上报；禁止用 `skipped` 绕过必要步骤，连续相同报错且无新输入自动升级 `blocked` 并给出停止建议。 |
| **按需审查与无感闭环交付** | **默认 Settle + `superseded` + A–E 风险卡 Review**：无后续工作默认直接 `closed` 交付；开新任务自动收拢旧 `awaiting_choice` 为 `superseded`；支持本阶段 / 全量 Review 与 GitHub PR 评论对账。 |

<a id="architecture"></a>

## 主开发链路与模块分工

```text
Read-Only Discovery → Decision-Risk Grading (L-1 / L0 / L1 / L2)
                    → Stage Brief + Revision CAS (plan)
                    → Continuous Execution + Recovery Checkpoints (checkpoint)
                    → Two-Phase Lock-Free Floor/Truth Verification (verify)
                    → Post-Edit Freshness & Obligation Gate (complete)
                    → Default Settle (closed) · or Explicit Choice (Review / Handoff)
```

| 组件 | 核心职责 |
| :--- | :--- |
| [`SKILL.md`](SKILL.md) | 触发条件、L-1~L2 风险分级、Stage Brief 约定、Floor/Truth 口径、Review 路由与交接守则 |
| [`scripts/stage_gate.py`](scripts/stage_gate.py) | 双层状态机与低摩擦 CLI：`plan`、`checkpoint`、`verify`、`complete`、`choose`、`claim`、`review-*`、`handoff-*`、`prune`、`project-prune`、`--strict-exit` |
| [`scripts/project_state.py`](scripts/project_state.py) | 权威项目账本（`~/.zeleader/projects`）：SHA-256 `plan_hash`、单调版本 CAS、所有权预检与跨宿主终端状态同步 |
| [`scripts/verification.py`](scripts/verification.py) | `shell=False` 命令验证执行器、防伪命令拦截、64 KiB 流式 SHA-256 快照、凭据脱敏、`unittest` 0 测试拦截与 `verification_id` 定向新鲜度判定 |
| [`scripts/handoff_check.py`](scripts/handoff_check.py) | 交接记录结构核对、显式文件引用核验、独立 `--check-hashes` / `--check-git` 校验与凭据占位符筛查 |
| [`scripts/sync_hosts.py`](scripts/sync_hosts.py) | 单源 `RELEASE.json` 清单刷新、SHA-256 完整性 `--verify`、默认 Dry-Run 的三端镜像同步 `--sync` |
| [`references/`](references/) | 按需加载指南：[规划与验证](references/plan-and-verify.md)、[状态机 CLI](references/stage-state.md)、[风险检查卡 A–E](references/risk-checks.md)、[交接规范](references/handoff.md)、[设计说明](references/design.md)、[完整 CSV 演练](references/csv-export-example.md) |

<a id="start"></a>

## 快速上手

将本仓库内容放入对应宿主的个人技能目录（或在仓库内使用 `scripts/sync_hosts.py` 一键镜像同步），即可在对话中自然描述多步骤任务或显式调用 `$zeleader`：

```sh
# 1. 运行全部单元测试与清单完整性核验（Python 3.10+ 标准库，零第三方依赖）
python -B -X utf8 -m unittest discover -s tests -v
python -B -X utf8 scripts/sync_hosts.py --verify

# 2. 单源预演并同步至 Codex / Antigravity / Claude 三端技能目录
python -B -X utf8 scripts/sync_hosts.py --sync          # dry-run 预览
python -B -X utf8 scripts/sync_hosts.py --sync --apply  # 应用并逐字节校验

# 3. 显式清理陈旧会话与已终结项目账本（默认 --dry-run 预览）
python -B -X utf8 scripts/stage_gate.py --action prune --dry-run
python -B -X utf8 scripts/stage_gate.py --action project-prune --dry-run
```

> 推荐演练：直接运行 [完整案例：导出订单 CSV（references/csv-export-example.md）](references/csv-export-example.md) 中的独立脚本，在临时目录完整体验 `plan` → `verify` → `checkpoint` → `complete` → `choose` 全链路。

<a id="multi-host"></a>

## 双层状态与三端单源安装

Zeleader 在三端宿主运行**逐字节完全一致的同一份源码**：`default_state_dir()` 从脚本所在路径动态推导会话状态目录，`resolve_project_state_dir()` 将跨宿主项目账本统一落在 `~/.zeleader/projects`（与目标项目的 Git 仓库物理隔离）。

| 宿主 | 技能目录 | 会话级账本目录 | 跨宿主项目级共享账本 |
| :--- | :--- | :--- | :--- |
| **Codex** | `~/.codex/skills/zeleader` | `~/.codex/state/zeleader` | `~/.zeleader/projects` |
| **Antigravity** | `~/.gemini/config/skills/zeleader` | `~/.gemini/config/state/zeleader` | `~/.zeleader/projects` |
| **Claude** | `~/.claude/skills/zeleader` | `~/.claude/state/zeleader` | `~/.zeleader/projects` |

> **可选生命周期 Hook**：不安装 Hook 即可完整使用。若需在 Codex 追踪 `PostCompact(auto)` 压缩次数与 `Stop` 提示送达回执，可参考 [hooks/codex-hooks.example.json](hooks/codex-hooks.example.json) 按宿主常规流程启用。

<a id="boundaries"></a>

## 工程边界与可核验保证

| 环节 | 可核对的证据 | 异常与安全兜底 |
| :--- | :--- | :--- |
| **前置鉴权与并发锁** | `project_state.py` 文件锁 + `state_version` / `plan_revision` 单调 CAS + `ownership` 归属校验 | `verify` 执行命令前即预检归属；冲突返回 `code: conflict`（退出码 `3`）且双账本原子中止 |
| **命令实跑与防伪回执** | `verification.py` 以 `shell=False` 实跑并生成带前后 64 KiB SHA-256 快照与 `verification_id` 的回执 | 拦截 `echo` / 壳吞错命令、空/符号链接 scope 置 `scope_valid=false`、`unittest` 0 测试强制 `failed` |
| **失败阻塞与严格退出** | `complete` 核对 `layer`/`kind` 一致性、`not_applicable` 不可冒充 `met`、按 `verification_id` 拦截隐藏失败 | 传入 `--strict-exit` 后，验证失败或未达完成条件返回退出码 `2`，方便 CI / 编排脚本直接判定 |
| **凭据与隐私脱敏** | 回执落盘前自动脱敏 PAT / API Key / Bearer / URL 密码；`handoff_check.py` 与 `tools/release_guard.py` 双向扫描 | 检出未脱敏凭据或占位符即阻断交接核对或发布打包 |
| **跨宿主安全移交** | `claim` 认领须经人类确认，或匹配目标会话、已达 `dispatched` 的一次性 `handoff_id` | 禁认领 `cancelled`/`superseded` 阶段；人类接管交接中阶段后自动重置 `handoff_*` 为 `active` |

<a id="faq"></a>

## 常见问题（FAQ）

**Zeleader 会像传统工作流插件一样在每次小修改前都弹确认框吗？**

不会。Zeleader 按**返工风险**划分 L-1 / L0 / L1 / L2：纯问答与局部小修（L-1）不建阶段；需求清晰或已有完整任务书的多步骤开发（L0）直接登记并执行；只有存在选错即返工的架构或产品分岔（L1 / L2）时才集中给出结构化选择题。任务完成后若无后续工作，默认直接 `closed`（Settle）交付，不再打断。

**修改 README 或注释后，之前跑过的代码测试回执会全部作废重跑吗？**

不会。每条 `verify` 回执都通过 `--scope` 绑定其覆盖的文件或目录，并在运行前后计算 64 KiB 流式 SHA-256 快照。修改 `README.md` 不会使绑在 `scripts/` 与 `tests/` 上的代码测试回执失效；只有修改 `scope` 内的源码、或 `plan_revision` 变更时，受影响回执才会被精准标为 `stale`（Fail-Closed）。

**Codex、Antigravity 和 Claude 三个宿主之间如何共享同一个项目的进度与修改权？**

Zeleader 采用**双层账本架构**：宿主会话账本留在 `<HOST_ROOT>/state/zeleader` 记录各端会话元信息，而权威项目账本保存在 `~/.zeleader/projects`（与业务 Git 仓库物理隔离）。任一宿主均可通过 `--action project-status` 只读查看当前阶段与归属，并通过 `--action claim`（人类确认或一次性 `handoff_id`）安全接管修改权。

**在 CI 或自动化脚本中调用 `verify` 或 `complete` 失败时，能否通过退出码阻断流水线？**

可以。默认模式为兼容旧调用保留退出码 `0` 并在 JSON 中返回失败详情；传入 `--strict-exit` 后，`verify` 实跑未通过或 `complete` 未达成完成条件将直接返回非零退出码 `2`（CAS 与所有权冲突始终返回退出码 `3`）。

**Zeleader 与 `light-code-review` 或宿主多 Agent 编排（orchestration）是什么关系？**

职责正交解耦。Zeleader 专注于规划分级、Stage Brief 契约、恢复检查点、Floor/Truth 验证回执与跨宿主交接；深度代码审查交由统一 Review 流程或并装的 `light-code-review`，多 Agent 并行调度交由宿主 `orchestration`。

<a id="english"></a>

## English Overview

**Zeleader** (formerly `stage-pilot`, invoked as `$zeleader`) is a zero-dependency, single-source development workflow skill shared byte-for-byte across **Codex, Antigravity, and Claude**.

- **Risk-Graded Planning (L-1 / L0 / L1 / L2)**: Grades tasks by rework and irreversibility risk rather than file count. Reuses clear specifications immediately (L0) and surfaces structured decision cards only at real architectural forks (L1 / L2).
- **Authoritative Dual-Layer State**: Separates per-host Session Ledgers (`<HOST_ROOT>/state/zeleader`) from cross-host Project Ledgers (`~/.zeleader/projects`) with monotonic `plan_revision` / `state_version` CAS optimistic locking, ownership guards, and one-time `handoff_id` claims.
- **Two-Phase Lock-Free Floor/Truth Verification**: Executes authorized commands via `shell=False` without holding ledger locks during execution, fingerprints `--scope` files with streaming 64 KiB SHA-256, redacts credentials before persistence, rejects zero-test `unittest` runs, and enforces targeted post-edit freshness on `complete` (with optional `--strict-exit` returning exit code `2` on failures).
- **Default Settle & Single-Source Sync**: Settles completed work silently (`closed`) by default, supersedes abandoned `awaiting_choice` stages cleanly when new tasks begin, and mirrors identically across hosts via `scripts/sync_hosts.py`.

Requires **Python 3.10+ standard library only**. Validate locally with:

```sh
python -B -X utf8 -m unittest discover -s tests -v
python -B -X utf8 scripts/sync_hosts.py --verify
```

## 许可与署名

Created by **[17hwliao](https://github.com/17hwliao)**. See [AUTHOR.md](AUTHOR.md) and [references/design.md](references/design.md).

本项目以 **Apache-2.0** 开源发布，详见 [LICENSE](LICENSE)。

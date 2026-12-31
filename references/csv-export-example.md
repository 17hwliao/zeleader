# 完整案例：导出订单 CSV

> 用户：给订单工具加个 CSV 导出。只导出已付款订单，列按订单号、客户排列。客户名里的中文和逗号都要保留。没有已付款订单时也要有表头。做完让我选要不要 Review。

这段需求已经明确（**L0**），可直接提取 Stage Brief（交付标准、不做项、步骤）并推进；末尾用户明确要求“做完让我选要不要 Review”，因此在 `complete` 时显式传 `offer_choice=True`（若用户未要求选择且无后续任务，v1.6.0 默认静默 Settle 直接 `closed`）。

| 输入 | 读回 CSV 后应看到的内容 |
| --- | --- |
| 已付款 A01，客户为「陈,小林」；未付款 A02，客户为「李明」 | 表头为「订单号」「客户」，只有 A01 一行，「陈,小林」完整地占一个字段 |
| 只有未付款 A02 | 只有相同的两列表头 |

## 在临时目录演练

在 Zeleader 技能根目录运行下面的 Python 3.10+ 代码（`python -B -X utf8 文件路径`）。演练完整演示 v1.6.0 主链路：`plan`（含 Stage Brief 与步骤）→ 实现代码 → `verify`（实跑命令生成绑定 `scope` 快照的 `truth` 回执）→ `checkpoint` → `complete`（复核回执新鲜度 + 显式 `offer_choice=True`）→ `choose`。

```python
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

APP_CODE = """import csv
from pathlib import Path

def export_orders(path, orders):
    with Path(path).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["订单号", "客户"])
        for number, customer, paid in orders:
            if paid:
                writer.writerow([number, customer])
"""

VERIFY_CODE = """import csv, sys
from pathlib import Path
from exporter import export_orders

out = Path(sys.argv[1])
paid = ("A01", "陈,小林", True)
unpaid = ("A02", "李明", False)
header = ["订单号", "客户"]
for name, orders, expected in [
    ("mixed.csv", [paid, unpaid], [header, ["A01", "陈,小林"]]),
    ("empty.csv", [unpaid], [header]),
]:
    target = out / name
    export_orders(target, orders)
    with target.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.reader(stream))
    assert rows == expected, f"{name}: {rows!r}"
print("CSV export verified: mixed + empty cases passed")
"""

with TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    key = "orders-csv"

    def gate(action, *extra_args, **data):
        cmd = [sys.executable, "-B", "-X", "utf8", "scripts/stage_gate.py",
               "--state-dir", str(root / "state"), "--session-id", "csv-demo",
               "--action", action]
        if data:
            cmd.extend(["--json", json.dumps(dict(phase_key=key, **data), ensure_ascii=False)])
        cmd.extend(extra_args)
        return json.loads(subprocess.check_output(cmd, encoding="utf-8"))

    # 1. 登记 Stage Brief（含不做项与有序步骤）
    stage = gate(
        "plan",
        title="导出已付款订单",
        project_root=str(root),
        decision_level="L0",
        confirmed=True,
        non_goals=["不修改订单存储格式"],
        steps=["实现 exporter.py", "运行端到端 CSV 读回验证"],
        criteria=[
            "按订单号、客户两列仅导出已付款订单，保留中文及字段内逗号",
            "没有已付款订单时只输出相同表头",
        ],
    )["phase"]
    print("plan status:", gate("status")["phase"]["status"], "rev:", stage["plan_revision"])

    # 2. 落地代码与验证脚本，并用 verify 实跑生成绑定 scope 快照的 Truth 回执
    (root / "exporter.py").write_text(APP_CODE, encoding="utf-8")
    (root / "check_export.py").write_text(VERIFY_CODE, encoding="utf-8")
    receipt = gate(
        "verify",
        layer="truth",
        scope=["exporter.py", "check_export.py"],
        command=[sys.executable, "-B", "-X", "utf8", "check_export.py", str(root)],
    )["receipt"]
    print("receipt:", receipt["receipt_id"], receipt["result"], "snapshot:", receipt["input_snapshot"][:12])

    # 3. 批量记录步骤完成
    gate("checkpoint", completed_steps=["s1", "s2"], summary="导出实现与真实 CSV 读回验证已通过")

    # 4. 提交带可信回执的 complete（因用户要求选 Review，显式传 offer_choice=True）
    checks = [
        dict(id=c["id"], status="met", kind="command", layer="truth",
             receipt_id=receipt["receipt_id"], evidence="check_export.py 实测读回符合预期")
        for c in stage["criteria"]
    ]
    offer = gate(
        "complete",
        checks=checks,
        safe=True,
        has_next=False,
        offer_choice=True,
        require_receipts=True,
        summary="已通过实跑回执验证付款筛选、中文与逗号保留及空集表头",
    )
    print("verification_summary:", offer["verification_summary"])
    if offer["eligible"]:
        print(offer["notice"])
        if input("演练中输入「结束」关闭阶段，直接回车保留待选状态：").strip() == "结束":
            gate("choose", offer_id=offer["offer_id"], choice="close",
                 human_confirmed=True, approval_note="演练者明确选择结束")
    print("final status:", gate("status")["phase"]["status"])
```

## 如何判断结果

1. 登记后进入 `active`，同时写入共享项目账本（`project-status` 可查）。
2. `verify` 实跑脚本后生成 `executor_receipt`，记录退出码、耗时与 `exporter.py` 的 SHA-256 快照。若在 `verify` 之后又修改了 `exporter.py` 却未重跑，`complete` 会自动识别为 `stale_or_invalid_receipts` 并阻断完成（Fail-Closed）；若只修改了不在 `scope` 内的 `README.md`，回执保持新鲜可直接复用。
3. 本例因用户明确要求“做完让我选要不要 Review”，故传 `offer_choice=True` 展示一次「结束／仅 Review」提示；若不传该项且 `has_next=False`，v1.6.0 默认直接 `closed`（`direct_settle`）交付结果，不打断用户。

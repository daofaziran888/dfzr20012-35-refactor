"""端到端演练任务描述的新旧版本来源交接场景（脚本，不进仓库测试）。"""
import os, sys, json
os.environ["WORKBENCH_DB"] = "/workspace/scratch/scenario.sqlite3"
try: os.remove("/workspace/scratch/scenario.sqlite3")
except FileNotFoundError: pass
sys.path.insert(0, "/workspace/backend")

from app.services import source_ref
from app.services.replacement import ReplacementService
from app.services.approval import ApprovalService
from app.services.stamp import StampService
from app.store import store

failures = []
def check(name, cond, extra=""):
    print(("PASS" if cond else "FAIL"), name, extra)
    if not cond: failures.append(name)

repl_svc = ReplacementService(); appr_svc = ApprovalService(); stamp_svc = StampService()

# ---------- 旧链：种子里的 REPL-0001 -> APPR-0001(旧审批) -> STAM-0001(原申请) ----------
old_repl = repl_svc.get_entry(1)
check("旧建议可按原始 id/编号查询", old_repl and old_repl["登记编号"] == "REPL-0001")
check("旧建议三要素来源（风险等级可经 RISK-0001 解出）",
      source_ref.build_from_replacement(old_repl).risk_level == "高风险",
      source_ref.build_from_replacement(old_repl).risk_level)

e, msg = appr_svc.run_action(1, "审批通过")
check("旧审批批准回执不变", e is not None and msg == "审批节点已审批通过", msg)
old_appr = appr_svc.get_entry(1)
ref_old = source_ref.interpret_approval(old_appr)
check("旧审批收敛为已审批并落库", old_appr["流转状态"] == "已审批" and old_appr["status"] == "已确认")
check("旧审批来源快照=REPL-0001/高风险/原改写",
      ref_old.verified and ref_old.suggestion_code == "REPL-0001"
      and ref_old.risk_level == "高风险"
      and ref_old.rewrite == old_repl["修正方案"],
      json.dumps(ref_old.to_dict(), ensure_ascii=False))

old_auto_stamps = [s for s in store.rows("stamp") if s.get("_approval_id") == 1]
check("旧审批已出具签章申请（含快照）", len(old_auto_stamps) >= 1
      and old_auto_stamps[0]["_source_ref"]["suggestion_code"] == "REPL-0001")

# ---------- 新链：同一合同的新版自动修订，依赖不同来源 ----------
new_entry, missing = repl_svc.create_entry({
    "原文摘录": "2026年度软件开发服务合同 第2条 知识产权（新版修订）",
    "风险说明": "新版知识产权归属约定仍需细化",
    "修正方案": "新版改写：项目成果IP归委托方，背景IP各自保留",
    "登记编号": "REPL-NEW-V2", "负责人": "张法务", "生效版本": "v2.0",
})
check("新建议登记", new_entry is not None and not missing, str(missing))
new_id = new_entry["id"]
with store.edit("risk_entry"):
    risks = store.rows("risk_entry")
    rid = max(int(r.get("id", 0)) for r in risks) + 1
    risks.append({"id": rid, "status": "草稿", "pending": True, "abnormal": False,
                  "风险类型": "知识产权归属不明", "涉及条款": "2026年度软件开发服务合同",
                  "严重程度": "中风险", "处置状态": "待处置", "登记编号": "RISK-NEW-02",
                  "负责人": "张法务", "生效版本": "scan-v2", "备注说明": "新版扫描"})
with store.edit("replacement"):
    row = store.find("replacement", new_id)
    row["_risk_id"] = rid
    row["_linked_risk"] = "RISK-NEW-02"

e, msg = repl_svc.run_action(new_id, "采纳建议")
check("新建议送审回执不变", e is not None and msg == "建议条目已采纳建议", msg)
new_apprs = [a for a in store.rows("approval") if a.get("_replacement_code") == "REPL-NEW-V2"]
check("新建议生成新审批且来源不串", len(new_apprs) == 1, str([a["登记编号"] for a in new_apprs]))
new_appr = new_apprs[0]
ref_new = source_ref.interpret_approval(new_appr)
check("新审批引用三要素核对到新来源",
      ref_new.verified and ref_new.suggestion_code == "REPL-NEW-V2"
      and ref_new.risk_level == "中风险"
      and ref_new.rewrite == "新版改写：项目成果IP归委托方，背景IP各自保留",
      json.dumps(ref_new.to_dict(), ensure_ascii=False))
check("旧审批来源未被误标成新建议",
      source_ref.interpret_approval(appr_svc.get_entry(1)).suggestion_code == "REPL-0001")

# ---------- 让旧建议详情暂不可读（查询中断），签章员打开原申请 STAM-0001 点登记用章 ----------
orig_resolve = source_ref.resolve_replacement
calls = []
def flaky_resolve(*, code=None, entry_id=None):
    calls.append((code, entry_id))
    if code == "REPL-0001" or entry_id == 1:
        raise RuntimeError("原建议查询发生中断")
    return orig_resolve(code=code, entry_id=entry_id)
source_ref.resolve_replacement = flaky_resolve

stam1 = stamp_svc.get_entry(1)
check("原申请 STAM-0001 仍在签章列表", stam1 and stam1["登记编号"] == "STAM-0001" and stam1["审批单号"] == "APPR-0001")
e, msg = stamp_svc.run_action(1, "登记用章")
check("中断期间旧原申请登记用章成功（凭已取得的批准引用）",
      e is not None and msg == "签章记录已登记用章" and e["status"] == "已确认", msg)
check("签章侧未实时查询不可读的旧建议", not any(c[0] == "REPL-0001" or c[1] == 1 for c in calls), str(calls))
re_read = stamp_svc.get_entry(1)
check("旧签章状态已持久化为已确认", re_read["status"] == "已确认" and re_read["pending"] is False)

# 旧审批自动生成的那张申请同样可登记
old_auto_stamp_id = old_auto_stamps[0]["id"]
e2, msg2 = stamp_svc.run_action(old_auto_stamp_id, "登记用章")
check("旧链自动签章申请同样凭快照登记成功", e2 is not None and e2["status"] == "已确认", msg2)

# ---------- 新审批在中断期间不受影响：批准 -> 新签章 -> 登记 ----------
e, msg = appr_svc.run_action(new_appr["id"], "审批通过")
check("新审批在旧来源中断期间仍可批准", e is not None, msg)
new_stamps = [s for s in store.rows("stamp") if s.get("_approval_id") == new_appr["id"]]
check("新审批出具的签章申请携带新来源", len(new_stamps) == 1
      and new_stamps[0]["_source_ref"]["suggestion_code"] == "REPL-NEW-V2"
      and new_stamps[0]["_source_ref"]["risk_level"] == "中风险")
e, msg = stamp_svc.run_action(new_stamps[0]["id"], "登记用章")
check("新签章登记成功且来源为新建议", e is not None and e["status"] == "已确认", msg)

# ---------- 手工登记的用章不受影响（无审批引用） ----------
manual_stamp, missing = stamp_svc.create_entry({
    "签章类型": "公章", "用章时间": "2026-12-02 09:30", "用章人员": "手工签章员",
    "备注说明": "手工登记用章，无审批来源",
})
check("手工签章登记", manual_stamp is not None and not missing, str(missing))
e, msg = stamp_svc.run_action(manual_stamp["id"], "登记用章")
check("手工登记用章按原手续成功", e is not None and msg == "签章记录已登记用章" and e["status"] == "已确认", msg)

# ---------- 手工录入且无自动来源的审批：原手续 ----------
manual_appr, missing = appr_svc.create_entry({
    "审批人": "手工审批员", "审批意见": "同意用章", "审批时间": "2026-12-02 10:00",
    "登记编号": "APPR-MANUAL-9", "流转状态": "待审批", "负责人": "手工审批员",
})
check("手工审批登记（带原始编号）", manual_appr is not None and not missing, str(missing))
e, msg = appr_svc.run_action(manual_appr["id"], "审批通过")
check("手工审批批准回执不变", e is not None and msg == "审批节点已审批通过", msg)
mstamps = [s for s in store.rows("stamp") if s.get("_approval_id") == manual_appr["id"]]
check("手工审批照常生成签章申请且标记 manual", len(mstamps) == 1 and mstamps[0]["_source_kind"] == "manual")
e, msg = stamp_svc.run_action(mstamps[0]["id"], "登记用章")
check("手工审批生成的签章可登记用章", e is not None and e["status"] == "已确认", msg)

source_ref.resolve_replacement = orig_resolve

# ---------- 引用核验失败的两个阻断 ----------
# (a) 送审时来源解不出 -> 建议不流转、不建审批
def broken_resolve(*, code=None, entry_id=None):
    if code == "REPL-BROKEN":
        raise RuntimeError("down")
    return orig_resolve(code=code, entry_id=entry_id)
source_ref.resolve_replacement = broken_resolve
broken, _ = repl_svc.create_entry({
    "原文摘录": "断裂来源条款", "风险说明": "x", "修正方案": "断裂改写",
    "登记编号": "REPL-BROKEN",
})
e, msg = repl_svc.run_action(broken["id"], "采纳建议")
check("核验失败时采纳被阻断", e is None and "核验失败" in msg, msg)
check("失败后建议仍为草稿（未看似送审）", repl_svc.get_entry(broken["id"])["status"] == "草稿")
check("失败后未创建对应审批", not [a for a in store.rows("approval") if a.get("_replacement_code") == "REPL-BROKEN"])
source_ref.resolve_replacement = orig_resolve

# (b) 签章收到解不出的审批引用 -> 拒绝登记，保持草稿
with store.edit("stamp"):
    ss = store.rows("stamp")
    gid = max(int(r.get("id", 0)) for r in ss) + 1
    ss.append({"id": gid, "status": "草稿", "pending": True, "abnormal": False,
               "签章类型": "合同专用章", "用章时间": "", "用章人员": "x",
               "审批单号": "APPR-GHOST-404", "登记编号": f"STAM-GHOST-{gid}",
               "负责人": "x", "生效版本": "", "备注说明": "引用不存在的审批"})
e, msg = stamp_svc.run_action(gid, "登记用章")
check("幽灵审批引用的签章被拒绝", e is None and "无法解出" in msg, msg)
check("被拒签章仍为草稿", stamp_svc.get_entry(gid)["status"] == "草稿")

# (c) 审批存在但来源建议缺失（旧文本引用 REPL-MISSING）-> 签章拒绝
with store.edit("approval"):
    aa = store.rows("approval")
    aid = max(int(r.get("id", 0)) for r in aa) + 1
    aa.append({"id": aid, "status": "已确认", "pending": False, "abnormal": False,
               "审批人": "x", "审批意见": "", "审批时间": "", "流转状态": "已审批",
               "登记编号": "APPR-MISS-SRC", "负责人": "x", "生效版本": "",
               "备注说明": "修正建议REPL-MISSING已采纳", "_replacement_code": "REPL-MISSING"})
with store.edit("stamp"):
    ss = store.rows("stamp")
    sid = max(int(r.get("id", 0)) for r in ss) + 1
    ss.append({"id": sid, "status": "草稿", "pending": True, "abnormal": False,
               "签章类型": "合同专用章", "用章时间": "", "用章人员": "x",
               "审批单号": "APPR-MISS-SRC", "登记编号": f"STAM-MISS-{sid}",
               "负责人": "x", "生效版本": "", "备注说明": ""})
e, msg = stamp_svc.run_action(sid, "登记用章")
check("未解出来源的审批引用不允许签章接收", e is None and ("无法解出" in msg or "核验失败" in msg), msg)
check("被拒签章仍为草稿", stamp_svc.get_entry(sid)["status"] == "草稿")

# ---------- 恢复后旧建议详情可读，原始编号查询一切正常 ----------
check("中断恢复后旧建议详情可读", repl_svc.get_entry(1)["登记编号"] == "REPL-0001")
items, total = appr_svc.list_entries(filters={"登记编号": "APPR-0001"})
check("按原始登记编号过滤旧审批", total == 1 and items[0]["id"] == 1)
items, total = stamp_svc.list_entries(filters={"登记编号": "STAM-0001"})
check("按原始登记编号过滤旧签章", total == 1 and items[0]["id"] == 1)

print()
if failures:
    print(f"{len(failures)} FAILURES:", failures)
    sys.exit(1)
print("ALL SCENARIO CHECKS PASSED")

"""来源引用交接重构的场景测试。

覆盖任务约定的关键行为：

1. 审批与签章共用同一份「审批来源引用」解释（``app.services.source_ref``），
   两侧各自保留办理责任；
2. 同一份合同新旧两版自动修订引用不同来源，旧链（REPL-0001/APPR-0001/
   STAM-0001）保留原始查询与字段格式；
3. 旧审批已通过、签章申请已生成、新建议刚送审时，旧建议详情查询中断，
   签章仍能凭审批环节已取得的核验引用登记用章；新审批与手工用章不受影响；
4. 引用核验失败时，采纳不能看似正式送审，签章不能接收解不出的批准来源；
5. 手工录入、本来没有自动来源的审批/签章仍按原手续办理；
6. 一次审批引用的建议编号、风险等级、改写内容核对到同一来源，
   重构不会把旧来源误标成新建议。
"""
from __future__ import annotations

import os

import pytest

os.environ["WORKBENCH_DB"] = "runtime/test_workbench.sqlite3"

pytestmark = pytest.mark.usefixtures("clean_db")


def _services():
    from app.services import source_ref
    from app.services.replacement import ReplacementService
    from app.services.approval import ApprovalService
    from app.services.stamp import StampService
    from app.store import store

    return (
        source_ref,
        ReplacementService(),
        ApprovalService(),
        StampService(),
        store,
    )


# ---------------------------------------------------------------
# 1. 共同解释被审批、签章、建议三方共用
# ---------------------------------------------------------------
def test_shared_source_interpreter_is_used_by_all_three_services():
    from app.services import source_ref
    import app.services.replacement as replacement_mod
    import app.services.approval as approval_mod
    import app.services.stamp as stamp_mod

    assert replacement_mod.source_ref is source_ref
    assert approval_mod.source_ref is source_ref
    assert stamp_mod.source_ref is source_ref

    for name in (
        "SourceRef",
        "build_from_replacement",
        "interpret_approval",
        "verify_reference",
        "check_approval_for_pass",
        "check_stamp_reference",
        "persist_approval_snapshot",
        "format_approval_remark",
        "format_stamp_remark",
        "resolve_replacement",
    ):
        assert hasattr(source_ref, name), f"共同解释缺少 {name}"


# ---------------------------------------------------------------
# 2. 旧链保持原查询、原字段格式，可按原始登记编号找到
# ---------------------------------------------------------------
def test_legacy_chain_still_queryable_by_original_registration_numbers():
    source_ref, repl_svc, appr_svc, stamp_svc, store = _services()

    old_repl = repl_svc.get_entry(1)
    old_appr = appr_svc.get_entry(1)
    old_stamp = stamp_svc.get_entry(1)
    assert old_repl["登记编号"] == "REPL-0001"
    assert old_appr["登记编号"] == "APPR-0001"
    assert old_stamp["登记编号"] == "STAM-0001"
    assert old_stamp["审批单号"] == "APPR-0001"

    # 旧审批备注是旧版拼接格式，共同解释仍能解出原始建议编号。
    legacy_ref = source_ref.interpret_approval(old_appr)
    assert legacy_ref.kind == source_ref.KIND_AUTO
    assert legacy_ref.suggestion_code == "REPL-0001"
    assert legacy_ref.legacy is True

    # 列表按原始登记编号过滤仍可用。
    items, total = appr_svc.list_entries(filters={"登记编号": "APPR-0001"})
    assert total == 1 and items[0]["id"] == 1
    items, total = stamp_svc.list_entries(filters={"登记编号": "STAM-0001"})
    assert total == 1 and items[0]["id"] == 1
    items, total = repl_svc.list_entries(filters={"登记编号": "REPL-0001"})
    assert total == 1 and items[0]["id"] == 1

    # 旧签章在旧建议可读时直接登记，沿用原手续且回执不变。
    entry, msg = stamp_svc.run_action(1, "登记用章")
    assert entry is not None and msg == "签章记录已登记用章"
    assert entry["status"] == "已确认"
    # 旧审批被签章侧实时核验后收拢了快照，三要素核对到 REPL-0001 同一来源。
    enriched = appr_svc.get_entry(1)
    ref = source_ref.interpret_approval(enriched)
    assert ref.verified is True
    assert ref.suggestion_code == "REPL-0001"
    assert ref.risk_level == "高风险"  # 经备注中的 RISK-0001 解出
    assert ref.rewrite == old_repl["修正方案"]


# ---------------------------------------------------------------
# 3. 核心场景：旧建议详情中断，旧签章凭已取得的批准引用登记；
#    新审批与手工用章不受影响；新旧来源不串。
# ---------------------------------------------------------------
def test_old_stamp_uses_obtained_approval_ref_when_old_suggestion_unreadable(monkeypatch):
    source_ref, repl_svc, appr_svc, stamp_svc, store = _services()

    # --- 旧链：种子旧审批 APPR-0001 已通过，签章列表已有原申请 STAM-0001 ---
    entry, msg = appr_svc.run_action(1, "审批通过")
    assert entry is not None and msg == "审批节点已审批通过"
    old_appr = appr_svc.get_entry(1)
    old_ref = source_ref.interpret_approval(old_appr)
    assert old_ref.verified is True
    assert old_ref.suggestion_code == "REPL-0001"
    assert old_ref.risk_level == "高风险"
    assert old_ref.rewrite == "调整违约金上限至合同总额20%，排除间接损失"
    assert old_appr["流转状态"] == "已审批"

    old_generated_stamps = [
        s for s in store.rows("stamp") if s.get("_approval_id") == 1
    ]
    assert old_generated_stamps, "旧审批通过应生成签章申请"
    assert old_generated_stamps[0]["_source_ref"]["suggestion_code"] == "REPL-0001"

    # --- 新链：同一合同的新版自动修订，引用另一个来源（不同编号/等级/改写） ---
    new_repl, missing = repl_svc.create_entry({
        "原文摘录": "2026年度软件开发服务合同 第2条 知识产权（新版修订）",
        "风险说明": "新版知识产权归属约定仍需细化",
        "修正方案": "新版改写：项目成果IP归委托方，背景IP各自保留",
        "登记编号": "REPL-NEW-V2",
        "负责人": "张法务",
        "生效版本": "v2.0",
    })
    assert new_repl is not None and not missing
    new_repl_id = new_repl["id"]

    with store.edit("risk_entry"):
        risk_rows = store.rows("risk_entry")
        new_risk_id = max(int(r.get("id", 0)) for r in risk_rows) + 1
        risk_rows.append({
            "id": new_risk_id, "status": "草稿", "pending": True, "abnormal": False,
            "风险类型": "知识产权归属不明", "涉及条款": "2026年度软件开发服务合同",
            "严重程度": "中风险", "处置状态": "待处置", "登记编号": "RISK-NEW-02",
            "负责人": "张法务", "生效版本": "scan-v2", "备注说明": "新版扫描",
        })
    with store.edit("replacement"):
        row = store.find("replacement", new_repl_id)
        row["_risk_id"] = new_risk_id
        row["_linked_risk"] = "RISK-NEW-02"

    entry, msg = repl_svc.run_action(new_repl_id, "采纳建议")
    assert entry is not None and msg == "建议条目已采纳建议"
    new_approvals = [
        a for a in store.rows("approval") if a.get("_replacement_code") == "REPL-NEW-V2"
    ]
    assert len(new_approvals) == 1
    new_appr = new_approvals[0]
    new_ref = source_ref.interpret_approval(new_appr)
    assert new_ref.verified is True
    assert new_ref.suggestion_code == "REPL-NEW-V2"
    assert new_ref.risk_level == "中风险"
    assert new_ref.rewrite == "新版改写：项目成果IP归委托方，背景IP各自保留"

    # 旧审批的来源没有被新建议覆盖。
    assert source_ref.interpret_approval(appr_svc.get_entry(1)).suggestion_code == "REPL-0001"

    # --- 此刻让旧建议详情暂不可读：旧编号查询中断 ---
    original_resolve = source_ref.resolve_replacement
    resolve_calls: list[tuple] = []

    def flaky_resolve(*, code=None, entry_id=None):
        resolve_calls.append((code, entry_id))
        if code == "REPL-0001" or entry_id == 1:
            raise RuntimeError("原建议查询发生中断")
        return original_resolve(code=code, entry_id=entry_id)

    monkeypatch.setattr(source_ref, "resolve_replacement", flaky_resolve)

    # --- 签章员从签章列表打开原申请 STAM-0001，点击登记用章 ---
    entry, msg = stamp_svc.run_action(1, "登记用章")
    assert entry is not None, f"中断期间旧申请应凭已取得的批准引用登记成功：{msg}"
    assert msg == "签章记录已登记用章"
    assert entry["status"] == "已确认"
    # 签章核验的是本次收到的审批引用，不应回头实时查询不可读的旧建议。
    assert not any(code == "REPL-0001" or rid == 1 for code, rid in resolve_calls), (
        f"签章登记不应依赖旧建议实时查询，实际查询：{resolve_calls}"
    )
    assert stamp_svc.get_entry(1)["status"] == "已确认"

    # 旧审批自动生成的那张签章申请同样凭快照登记成功。
    old_auto_id = old_generated_stamps[0]["id"]
    entry, msg = stamp_svc.run_action(old_auto_id, "登记用章")
    assert entry is not None and entry["status"] == "已确认", msg

    # --- 新审批在旧来源中断期间不受影响：批准并出具新签章、登记 ---
    entry, msg = appr_svc.run_action(new_appr["id"], "审批通过")
    assert entry is not None, f"新审批不应受旧来源中断影响：{msg}"
    new_stamps = [s for s in store.rows("stamp") if s.get("_approval_id") == new_appr["id"]]
    assert len(new_stamps) == 1
    assert new_stamps[0]["_source_ref"]["suggestion_code"] == "REPL-NEW-V2"
    assert new_stamps[0]["_source_ref"]["risk_level"] == "中风险"
    entry, msg = stamp_svc.run_action(new_stamps[0]["id"], "登记用章")
    assert entry is not None and entry["status"] == "已确认", msg

    # --- 手工登记的用章不受影响（本就没有审批来源引用） ---
    manual_stamp, missing = stamp_svc.create_entry({
        "签章类型": "公章",
        "用章时间": "2026-12-02 09:30",
        "用章人员": "手工签章员",
        "备注说明": "手工登记用章，无审批来源",
    })
    assert manual_stamp is not None and not missing
    entry, msg = stamp_svc.run_action(manual_stamp["id"], "登记用章")
    assert entry is not None and msg == "签章记录已登记用章"
    assert entry["status"] == "已确认"

    # --- 手工录入且本来没有自动来源的审批：按原有手续批准、出签章、登记 ---
    manual_appr, missing = appr_svc.create_entry({
        "审批人": "手工审批员",
        "审批意见": "同意用章",
        "审批时间": "2026-12-02 10:00",
        "登记编号": "APPR-MANUAL-9",
        "流转状态": "待审批",
        "负责人": "手工审批员",
    })
    assert manual_appr is not None and not missing
    entry, msg = appr_svc.run_action(manual_appr["id"], "审批通过")
    assert entry is not None and msg == "审批节点已审批通过"
    manual_stamps = [
        s for s in store.rows("stamp") if s.get("_approval_id") == manual_appr["id"]
    ]
    assert len(manual_stamps) == 1
    assert manual_stamps[0]["_source_kind"] == source_ref.KIND_MANUAL
    entry, msg = stamp_svc.run_action(manual_stamps[0]["id"], "登记用章")
    assert entry is not None and entry["status"] == "已确认", msg

    # monkeypatch 由 fixture 自动撤销；恢复后旧建议详情可按原编号读取。
    monkeypatch.undo()
    assert repl_svc.get_entry(1)["登记编号"] == "REPL-0001"


# ---------------------------------------------------------------
# 4. 引用核验失败：送审阻断 + 签章拒收
# ---------------------------------------------------------------
def test_adoption_verification_failure_blocks_formal_submission(monkeypatch):
    source_ref, repl_svc, _appr_svc, _stamp_svc, store = _services()

    broken, missing = repl_svc.create_entry({
        "原文摘录": "断裂来源条款",
        "风险说明": "违约金约定不明",
        "修正方案": "断裂的改写内容",
        "登记编号": "REPL-BROKEN",
    })
    assert broken is not None and not missing

    # 来源解析对该编号返回 None（来源解不出），模拟引用核验失败。
    original_resolve = source_ref.resolve_replacement

    def resolve_or_none(*, code=None, entry_id=None):
        if code == "REPL-BROKEN":
            return None
        return original_resolve(code=code, entry_id=entry_id)

    monkeypatch.setattr(source_ref, "resolve_replacement", resolve_or_none)

    entry, msg = repl_svc.run_action(broken["id"], "采纳建议")
    assert entry is None
    assert "核验失败" in msg and "未正式送审" in msg
    # 建议没有被推进到已确认，不能看似已正式送审。
    assert repl_svc.get_entry(broken["id"])["status"] == "草稿"
    assert not [
        a for a in store.rows("approval")
        if a.get("_replacement_code") == "REPL-BROKEN"
    ]


def test_stamp_rejects_unresolvable_approval_reference():
    source_ref, _repl_svc, _appr_svc, stamp_svc, store = _services()

    # 4a. 签章单上的审批单号根本不存在。
    with store.edit("stamp"):
        rows = store.rows("stamp")
        ghost_id = max(int(r.get("id", 0)) for r in rows) + 1
        rows.append({
            "id": ghost_id, "status": "草稿", "pending": True, "abnormal": False,
            "签章类型": "合同专用章", "用章时间": "", "用章人员": "x",
            "审批单号": "APPR-GHOST-404", "登记编号": f"STAM-GHOST-{ghost_id}",
            "负责人": "x", "生效版本": "", "备注说明": "引用不存在的审批",
        })
    entry, msg = stamp_svc.run_action(ghost_id, "登记用章")
    assert entry is None and "无法解出" in msg
    assert stamp_svc.get_entry(ghost_id)["status"] == "草稿"

    # 4b. 审批存在但其引用的建议来源缺失（旧文本引用 REPL-MISSING）。
    with store.edit("approval"):
        approvals = store.rows("approval")
        missing_appr_id = max(int(r.get("id", 0)) for r in approvals) + 1
        approvals.append({
            "id": missing_appr_id, "status": "已确认", "pending": False, "abnormal": False,
            "审批人": "x", "审批意见": "", "审批时间": "", "流转状态": "已审批",
            "登记编号": "APPR-MISS-SRC", "负责人": "x", "生效版本": "",
            "备注说明": "修正建议REPL-MISSING已采纳",
            "_replacement_code": "REPL-MISSING",
        })
    with store.edit("stamp"):
        stamps = store.rows("stamp")
        missing_stamp_id = max(int(r.get("id", 0)) for r in stamps) + 1
        stamps.append({
            "id": missing_stamp_id, "status": "草稿", "pending": True, "abnormal": False,
            "签章类型": "合同专用章", "用章时间": "", "用章人员": "x",
            "审批单号": "APPR-MISS-SRC", "登记编号": f"STAM-MISS-{missing_stamp_id}",
            "负责人": "x", "生效版本": "", "备注说明": "",
        })
    entry, msg = stamp_svc.run_action(missing_stamp_id, "登记用章")
    assert entry is None
    assert "无法解出" in msg or "核验失败" in msg
    assert stamp_svc.get_entry(missing_stamp_id)["status"] == "草稿"


# ---------------------------------------------------------------
# 5. 规则引擎全链路生成的新来源同样通过核验并可登记用章
# ---------------------------------------------------------------
def test_pipeline_generated_chain_passes_reference_verification_and_stamp():
    from app.services.contract import ContractService
    from app.services.clause_scanner import ClauseScannerService
    from app.services.risk_entry import RiskEntryService
    from app.services.rule_set import RuleSetService

    source_ref, repl_svc, appr_svc, stamp_svc, store = _services()
    RuleSetService().import_builtin_rules()
    ContractService().create_entry({
        "合同名称": "来源核验链路合同", "签约主体": "测试公司", "合同金额": 300000,
    })
    scanner = ClauseScannerService()
    scanner.scan_contract(
        "来源核验链路合同",
        "违约金过高超过总额百分之五十.甲方可随时单方解除合同.",
    )
    risk_svc = RiskEntryService()
    risks = risk_svc.query_by_contract("来源核验链路合同")
    assert len(risks) > 0
    risk_svc.run_action(risks[0]["id"], "登记风险")

    linked_repl = [
        r for r in store.rows("replacement") if r.get("_risk_id") == risks[0]["id"]
    ]
    assert len(linked_repl) == 1
    repl = linked_repl[0]

    entry, msg = repl_svc.run_action(repl["id"], "采纳建议")
    assert entry is not None and msg == "建议条目已采纳建议"
    approvals = [
        a for a in store.rows("approval") if a.get("_replacement_id") == repl["id"]
    ]
    assert len(approvals) == 1
    appr = approvals[0]
    ref = source_ref.interpret_approval(appr)
    assert ref.verified is True
    assert ref.suggestion_code == repl["登记编号"]
    assert ref.rewrite == repl["修正方案"]
    assert ref.risk_level == risks[0]["严重程度"]

    entry, msg = appr_svc.run_action(appr["id"], "审批通过")
    assert entry is not None and msg == "审批节点已审批通过"
    stamps = [s for s in store.rows("stamp") if s.get("_approval_id") == appr["id"]]
    assert len(stamps) == 1
    assert stamps[0]["_source_ref"]["suggestion_code"] == repl["登记编号"]

    entry, msg = stamp_svc.run_action(stamps[0]["id"], "登记用章")
    assert entry is not None and msg == "签章记录已登记用章"
    assert entry["status"] == "已确认"

"""审批流程领域服务：审批通过后触发签章流程，关联修正建议。"""
from __future__ import annotations

from typing import Any

from app.services import source_ref
from app.services.base import BaseModuleService
from app.store import store


class ApprovalService(BaseModuleService):
    MODULE = "approval"
    ENTITY = "审批节点"
    OPERATION_TERM = "审批通过"
    LIST_FIELDS = ["审批人", "审批意见", "审批时间", "流转状态", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["审批人", "审批意见", "审批时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"审批通过": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """审批通过后依有效的审批来源引用出具签章申请。

        来源解释与核验统一走 :mod:`app.services.source_ref`；审批服务保留
        审批状态流转和「批准后出具签章申请」的办理责任。来源引用核验失败时
        不执行批准流转、不创建签章申请。成功回执文案与旧行为保持一致。
        """
        issuance_ref: source_ref.SourceRef | None = None
        if action == "审批通过":
            current = store.find(self.MODULE, entry_id)
            if current is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            verdict = source_ref.check_approval_for_pass(current)
            if not verdict.ok or verdict.ref is None:
                return None, verdict.message
            issuance_ref = verdict.ref

        with store.edit(self.MODULE):
            entry, msg = super()._run_action(entry_id, action)
            if entry and action == "审批通过":
                self._mark_approved_flow_state(entry)
                self._seal_source_reference(entry, issuance_ref)
        # 在 edit 上下文外创建跨模块记录
        if entry and action == "审批通过":
            self._create_stamp_record(entry, issuance_ref)
        return entry, msg

    @staticmethod
    def _mark_approved_flow_state(entry: dict[str, Any]) -> None:
        """把流转状态收敛为已审批（在事务内修改，保证列表重读一致）。"""

        flow = str(entry.get("流转状态") or "").strip()
        if "待审批" in flow:
            entry["流转状态"] = flow.replace("待审批", "已审批")
        elif not flow or flow == "None":
            # 手工录入时未填流转状态，批准后补齐为已审批。
            entry["流转状态"] = "已审批"

    @staticmethod
    def _seal_source_reference(
        entry: dict[str, Any], ref: source_ref.SourceRef | None
    ) -> None:
        """把核验后的来源快照收拢到审批行，并补齐旧格式交接字段。"""

        if ref is None:
            return
        entry["_source_ref"] = ref.to_dict()
        entry["_source_kind"] = ref.kind
        if ref.kind == source_ref.KIND_AUTO:
            if ref.suggestion_code:
                entry["_replacement_code"] = ref.suggestion_code
            if ref.suggestion_id is not None:
                entry["_replacement_id"] = ref.suggestion_id

    def _create_stamp_record(
        self,
        approval: dict[str, Any],
        source: source_ref.SourceRef | None = None,
    ) -> None:
        """审批通过后自动创建签章记录到签章管理模块。

        签章申请携带本次审批实际持有的同一份来源快照；备注仍沿用既有
        拼接格式，审批单号等原始字段不变。
        """
        if source is None:
            source = source_ref.interpret_approval(approval)
        suggestion_code = (
            source.suggestion_code if source.kind == source_ref.KIND_AUTO else ""
        )
        with store.edit("stamp"):
            stamp_rows = store.rows("stamp")
            max_id = max((int(row.get("id", 0)) for row in stamp_rows), default=0) + 1

            stamp_record = {
                "id": max_id,
                "签章类型": "合同专用章",
                "用章时间": approval.get("审批时间", ""),
                "用章人员": approval.get("审批人", ""),
                "审批单号": approval.get("登记编号", ""),
                "登记编号": f"STAM-{max_id:04d}",
                "负责人": approval.get("审批人", ""),
                "生效版本": approval.get("生效版本", ""),
                "备注说明": source_ref.format_stamp_remark(approval, suggestion_code),
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                "_approval_id": approval.get("id"),
                "_approval_code": approval.get("登记编号", ""),
                "_source_ref": source.to_dict(),
                "_source_kind": source.kind,
            }
            stamp_rows.append(stamp_record)

    def get_approval_chain(self, replacement_id: int) -> list[dict[str, Any]]:
        """获取某个修正建议的审批流转链。"""
        rows = store.rows(self.MODULE)
        return sorted(
            [row for row in rows if row.get("_replacement_id") == replacement_id],
            key=lambda r: r.get("id", 0),
        )

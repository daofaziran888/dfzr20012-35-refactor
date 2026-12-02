"""修正建议领域服务：采纳建议后触发审批流程，审批通过后触发签章。"""
from __future__ import annotations

from typing import Any

from app.services import source_ref
from app.services.base import BaseModuleService
from app.store import store


class ReplacementService(BaseModuleService):
    MODULE = "replacement"
    ENTITY = "建议条目"
    OPERATION_TERM = "采纳建议"
    LIST_FIELDS = ["原文摘录", "风险说明", "修正方案", "增补条款", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["原文摘录", "风险说明", "修正方案"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"采纳建议": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """采纳建议即送审：先核验同一条风险建议来源，通过后再落状态、建审批。

        来源引用的解释与核验统一走 :mod:`app.services.source_ref`；本服务只保留
        建议模块自身的状态流转和「采纳后出具审批节点」的办理责任。核验失败时
        不做状态流转、不创建审批，避免建议看似已正式送审。
        """
        verified_ref: source_ref.SourceRef | None = None
        if action == "采纳建议":
            current = store.find(self.MODULE, entry_id)
            if current is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            ref = source_ref.build_from_replacement(current)
            ok, message, verified_ref = source_ref.verify_reference(ref)
            if not ok or verified_ref is None:
                return None, f"建议来源引用核验失败，未正式送审：{message}"

        with store.edit(self.MODULE):
            entry, msg = super()._run_action(entry_id, action)
        # 在 edit 上下文外创建跨模块记录
        if entry and action == "采纳建议":
            self._create_approval_node(entry, verified_ref)
        return entry, msg

    def _create_approval_node(
        self,
        replacement: dict[str, Any],
        source: source_ref.SourceRef | None = None,
    ) -> None:
        """为采纳的修正建议创建审批节点到审批流程模块。

        审批与签章拼接的是同一条风险建议来源：这里写入统一解释出的
        ``_source_ref`` 核验快照，同时保留原有的 ``_replacement_id`` /
        ``_replacement_code`` 字段和备注格式，旧查询方式不变。
        """
        if source is None:
            source = source_ref.build_from_replacement(replacement)
        with store.edit("approval"):
            approval_rows = store.rows("approval")
            max_id = max((int(row.get("id", 0)) for row in approval_rows), default=0) + 1

            approval_record = {
                "id": max_id,
                "审批人": replacement.get("负责人", ""),
                "审批意见": "",
                "审批时间": "",
                "流转状态": "待审批",
                "登记编号": f"APPR-{max_id:04d}",
                "负责人": replacement.get("负责人", ""),
                "生效版本": replacement.get("生效版本", ""),
                "备注说明": source_ref.format_approval_remark(replacement),
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                "_replacement_id": replacement.get("id"),
                "_replacement_code": replacement.get("登记编号", ""),
                "_source_ref": source.to_dict(),
                "_source_kind": source.kind,
            }
            approval_rows.append(approval_record)

    def get_suggestions_for_contract(self, contract_name: str) -> list[dict[str, Any]]:
        """获取指定合同的所有修正建议。"""
        rows = store.rows(self.MODULE)
        return [
            row for row in rows
            if contract_name in str(row.get("原文摘录", ""))
        ]

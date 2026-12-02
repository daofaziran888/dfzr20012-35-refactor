"""签章管理领域服务：审批通过后签章登记，与审批流程联动。"""
from __future__ import annotations

from typing import Any

from app.services import source_ref
from app.services.base import BaseModuleService
from app.store import store


class StampService(BaseModuleService):
    MODULE = "stamp"
    ENTITY = "签章记录"
    OPERATION_TERM = "登记用章"
    LIST_FIELDS = ["签章类型", "用章时间", "用章人员", "审批单号", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["签章类型", "用章时间", "用章人员"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记用章": "已确认", "确认登记": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """登记用章前核验本次签章实际收到的审批引用。

        来源解释与审批侧共用 :mod:`app.services.source_ref`；签章服务保留
        签章状态流转和登记用章的办理责任。核验失败（审批引用解不出、来源
        核对不一致）时不执行状态流转，签章申请保持草稿，绝不接收未解出的
        批准来源。已取得审批核验快照时，即使原建议详情暂时不可读也可登记。
        """
        verdict: source_ref.ReferenceVerdict | None = None
        if action == "登记用章":
            current = store.find(self.MODULE, entry_id)
            if current is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            verdict = source_ref.check_stamp_reference(current)
            if not verdict.ok:
                return None, verdict.message

        with store.edit(self.MODULE):
            entry, msg = super()._run_action(entry_id, action)

        if verdict is not None and verdict.ok and verdict.persist_approval and verdict.ref is not None:
            # 旧格式审批在签章侧首次完成实时核验：把快照回写审批行，收拢交接。
            approval_id = verdict.approval.get("id") if verdict.approval else None
            source_ref.persist_approval_snapshot(approval_id, verdict.ref)

        return entry, msg

    def get_stamps_by_approval(self, approval_code: str) -> list[dict[str, Any]]:
        """获取某审批单号下的所有签章记录。"""
        rows = store.rows(self.MODULE)
        return [
            row for row in rows
            if row.get("审批单号") == approval_code
        ]

    def get_pending_stamps(self) -> list[dict[str, Any]]:
        """获取所有待签章的记录。"""
        rows = store.rows(self.MODULE)
        return [row for row in rows if row.get("pending")]

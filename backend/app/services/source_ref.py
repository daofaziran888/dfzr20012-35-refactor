"""审批来源引用的共同解释与核验。

修订建议（replacement）→ 审批节点（approval）→ 签章申请（stamp）三段交接中，
“这条审批引用的是哪一条风险建议来源”原先在审批与签章两侧各写了一遍拼接和判断。
本模块把来源引用的拼装、解析、核对与回执文案收拢到同一套解释：

- 修正建议采纳（送审）时，由 ``ReplacementService`` 用
  :func:`build_from_replacement` 拼装引用并经 :func:`verify_reference` 核验，
  核验通过才把 ``_source_ref`` 快照交给审批节点；
- 审批通过时，由 ``ApprovalService`` 用 :func:`check_approval_for_pass`
  核对本次审批持有的来源引用，依有效引用出具签章申请，并把同一份快照
  交接给签章记录；
- 签章管理执行「登记用章」前，由 ``StampService`` 调用
  :func:`check_stamp_reference`，核验的是**这次签章记录实际收到的审批引用**
  （签章单上的审批单号/``_approval_id`` → 审批节点 → 来源快照）。

两侧各自保留状态流转与办理责任，本模块只做无状态（除读库外）的解释和核验，
不修改任何模块状态（快照落库由各服务在自己的事务里完成）。

一次审批引用的三个核对要素——建议编号（原始登记编号）、风险等级、
改写内容（修正方案）——必须能核对到同一条修正建议及其关联风险，
重构不得把旧来源误标成新建议。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.store import store

#: 自动修订建议来源（引用可解到 replacement 行）。
KIND_AUTO = "auto_replacement"
#: 手工录入、本来就没有自动来源的审批/建议，按原有手续办理。
KIND_MANUAL = "manual"

# 登记编号约定为「前缀-数字」，新旧版本可能带版本段（如 REPL-OLD-01）。
_REPL_CODE_RE = re.compile(r"REPL-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
_RISK_CODE_RE = re.compile(r"RISK-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
_LEVEL_RE = re.compile(r"严重程度[：:]\s*(高风险|中风险|低风险)")
_REWRITE_LINE_RE = re.compile(r"修正方案[：:]\s*(.+)")


@dataclass
class SourceRef:
    """一条审批来源引用的统一解释结果。

    ``verified=True`` 表示三个要素已经与同一来源核对一致，``to_dict``
    快照随审批/签章记录持久化；之后即使原建议详情暂时不可读，签章侧也能
    使用审批环节已经取得的这份批准引用。
    """

    kind: str = KIND_MANUAL
    suggestion_code: str = ""
    suggestion_id: int | None = None
    risk_code: str = ""
    risk_level: str = ""
    rewrite: str = ""
    version: str = ""
    legacy: bool = False
    verified: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "suggestion_code": self.suggestion_code,
            "suggestion_id": self.suggestion_id,
            "risk_code": self.risk_code,
            "risk_level": self.risk_level,
            "rewrite": self.rewrite,
            "version": self.version,
            "legacy": self.legacy,
            "verified": self.verified,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SourceRef":
        if not isinstance(data, dict):
            return cls()
        raw_id = data.get("suggestion_id")
        suggestion_id: int | None
        if isinstance(raw_id, int):
            suggestion_id = raw_id
        elif raw_id is not None and str(raw_id).strip().isdigit():
            suggestion_id = int(str(raw_id).strip())
        else:
            suggestion_id = None
        return cls(
            kind=str(data.get("kind") or KIND_MANUAL),
            suggestion_code=str(data.get("suggestion_code") or "").strip(),
            suggestion_id=suggestion_id,
            risk_code=str(data.get("risk_code") or "").strip(),
            risk_level=str(data.get("risk_level") or "").strip(),
            rewrite=str(data.get("rewrite") or ""),
            version=str(data.get("version") or ""),
            legacy=bool(data.get("legacy")),
            verified=bool(data.get("verified")),
            note=str(data.get("note") or ""),
        )

    @property
    def has_identity(self) -> bool:
        """是否携带可解的建议身份（原始编号或行 id）。"""

        return bool(self.suggestion_code or self.suggestion_id is not None)

    def core_complete(self) -> bool:
        """建议编号、风险等级、改写内容三要素是否齐备。"""

        return bool(self.suggestion_code and self.risk_level and self.rewrite)


@dataclass
class ReferenceVerdict:
    """一次来源引用核验的结论；``approval`` 是本次实际收到引用的审批行。"""

    ok: bool
    message: str
    ref: SourceRef | None = None
    approval: dict[str, Any] | None = None
    #: 签章侧对旧格式审批做了实时核验时，是否需要把快照回写到审批行。
    persist_approval: bool = False


# ---------------------------------------------------------------------------
# 来源解析（查询接缝：测试可 monkeypatch 本模块的 resolve_* 模拟查询中断）
# ---------------------------------------------------------------------------


def _as_int(value: Any) -> int | None:
    if isinstance(value, int):
        return value
    if value is not None and str(value).strip().isdigit():
        return int(str(value).strip())
    return None


def resolve_replacement(
    *, code: str | None = None, entry_id: int | None = None
) -> dict[str, Any] | None:
    """按原始登记编号（优先）或行 id 解析修正建议来源。"""

    rows = store.rows("replacement")
    if code and str(code).strip():
        wanted = str(code).strip()
        for row in rows:
            if str(row.get("登记编号") or "").strip() == wanted:
                return row
        wanted_fold = wanted.casefold()
        for row in rows:
            if str(row.get("登记编号") or "").strip().casefold() == wanted_fold:
                return row
    if entry_id is not None:
        for row in rows:
            if row.get("id") == entry_id:
                return row
    return None


def resolve_risk(
    *, code: str | None = None, entry_id: int | None = None
) -> dict[str, Any] | None:
    """按原始登记编号或行 id 解析关联风险记录。"""

    rows = store.rows("risk_entry")
    if code and str(code).strip():
        wanted = str(code).strip()
        for row in rows:
            if str(row.get("登记编号") or "").strip() == wanted:
                return row
    if entry_id is not None:
        for row in rows:
            if row.get("id") == entry_id:
                return row
    return None


def resolve_approval(
    *, code: str | None = None, entry_id: int | None = None
) -> dict[str, Any] | None:
    """按审批原始登记编号或行 id 解析审批节点（签章实际收到的审批引用）。"""

    rows = store.rows("approval")
    if code and str(code).strip():
        wanted = str(code).strip()
        for row in rows:
            if str(row.get("登记编号") or "").strip() == wanted:
                return row
        wanted_fold = wanted.casefold()
        for row in rows:
            if str(row.get("登记编号") or "").strip().casefold() == wanted_fold:
                return row
    if entry_id is not None:
        for row in rows:
            if row.get("id") == entry_id:
                return row
    return None


def risk_level_of_replacement(
    replacement: dict[str, Any],
) -> tuple[str, str]:
    """从同一条建议的关联风险来源解释出 ``(风险编号, 风险等级)``。

    依次使用自动生成时写入的 ``_risk_id`` / ``_linked_risk``、备注里的
    原始 RISK 编号、风险说明中的「严重程度：X风险」，最后兜底行内等级字段。
    """

    risk: dict[str, Any] | None = None
    risk_code = ""

    risk_id = _as_int(replacement.get("_risk_id"))
    if risk_id is not None:
        risk = resolve_risk(entry_id=risk_id)

    linked_code = str(replacement.get("_linked_risk") or "").strip()
    if risk is None and linked_code:
        risk = resolve_risk(code=linked_code)
        risk_code = linked_code

    if risk is None:
        haystack = f"{replacement.get('备注说明', '')} {replacement.get('风险说明', '')}"
        match = _RISK_CODE_RE.search(str(haystack))
        if match:
            risk_code = match.group(0)
            risk = resolve_risk(code=risk_code)

    if risk is not None:
        risk_code = risk_code or str(risk.get("登记编号") or "")
        level = str(risk.get("严重程度") or "").strip()
        if level:
            return risk_code, level

    level_match = _LEVEL_RE.search(str(replacement.get("风险说明") or ""))
    if level_match:
        return risk_code, level_match.group(1)

    inline_level = str(replacement.get("风险等级") or "").strip()
    return risk_code, inline_level


# ---------------------------------------------------------------------------
# 拼装与解析：审批、签章共用的同一种解释
# ---------------------------------------------------------------------------


def build_from_replacement(replacement: dict[str, Any]) -> SourceRef:
    """把一条被采纳的修正建议拼成统一来源引用（不做跨记录核验）。"""

    code = str(replacement.get("登记编号") or "").strip()
    suggestion_id = _as_int(replacement.get("id"))
    risk_code, risk_level = risk_level_of_replacement(replacement)

    text_for_source = f"{replacement.get('备注说明', '')} {replacement.get('风险说明', '')}"
    has_auto_source = bool(
        code
        or replacement.get("_risk_id") is not None
        or str(replacement.get("_linked_risk") or "").strip()
        or _RISK_CODE_RE.search(str(text_for_source))
    )
    rewrite = str(replacement.get("修正方案") or "")
    version = str(replacement.get("生效版本") or "")

    if not has_auto_source:
        # 手工录入、本来就没有自动来源的建议：保留原手续，不伪造来源身份。
        return SourceRef(
            kind=KIND_MANUAL, rewrite=rewrite, version=version, verified=True
        )

    return SourceRef(
        kind=KIND_AUTO,
        suggestion_code=code,
        suggestion_id=suggestion_id,
        risk_code=risk_code,
        risk_level=risk_level,
        rewrite=rewrite,
        version=version,
        verified=False,
    )


def parse_replacement_code(text: Any) -> str:
    """从旧版拼接文案中解出原始建议编号（如 ``修正建议REPL-0001已采纳``）。"""

    match = _REPL_CODE_RE.search(str(text or ""))
    return match.group(0) if match else ""


def interpret_approval(approval: dict[str, Any]) -> SourceRef:
    """解释一条审批节点上的来源引用。

    优先读取重构后写入的结构化 ``_source_ref`` 快照；否则按旧版字段
    （``_replacement_code`` / ``_replacement_id``）和备注拼接文案兜底解析，
    保证旧审批、旧字段格式仍能按原始登记编号找到同一来源；
    完全没有来源标记的审批视为手工录入。
    """

    raw_ref = approval.get("_source_ref")
    if isinstance(raw_ref, dict) and raw_ref.get("kind"):
        ref = SourceRef.from_dict(raw_ref)
        if ref.kind == KIND_AUTO and not ref.suggestion_code:
            ref.suggestion_code = (
                str(approval.get("_replacement_code") or "").strip()
                or parse_replacement_code(approval.get("备注说明"))
            )
        if ref.kind == KIND_AUTO and ref.suggestion_id is None:
            ref.suggestion_id = _as_int(approval.get("_replacement_id"))
        return ref

    code = str(approval.get("_replacement_code") or "").strip()
    suggestion_id = _as_int(approval.get("_replacement_id"))
    if not code:
        code = parse_replacement_code(approval.get("备注说明"))

    if code or suggestion_id is not None:
        ref = SourceRef(
            kind=KIND_AUTO,
            suggestion_code=code,
            suggestion_id=suggestion_id,
            legacy=True,
            verified=False,
        )
        rewrite_match = _REWRITE_LINE_RE.search(str(approval.get("备注说明") or ""))
        if rewrite_match:
            ref.rewrite = rewrite_match.group(1).strip()
        return ref

    return SourceRef(kind=KIND_MANUAL, verified=True)


# ---------------------------------------------------------------------------
# 核对：三个要素必须指向同一来源
# ---------------------------------------------------------------------------


def reconcile(ref: SourceRef, source: dict[str, Any]) -> list[str]:
    """把引用中已声明的要素与 canonical 来源行逐项核对，返回不一致说明。"""

    problems: list[str] = []

    source_code = str(source.get("登记编号") or "").strip()
    if ref.suggestion_code and source_code and ref.suggestion_code != source_code:
        problems.append(
            f"建议编号不一致：引用「{ref.suggestion_code}」，"
            f"来源为「{source_code}」，不能把旧来源误标成新建议"
        )

    source_id = _as_int(source.get("id"))
    if ref.suggestion_id is not None and source_id is not None and ref.suggestion_id != source_id:
        problems.append(
            f"建议行 id 不一致：引用 {ref.suggestion_id}，来源为 {source_id}"
        )

    source_rewrite = str(source.get("修正方案") or "")
    if ref.rewrite and source_rewrite and ref.rewrite != source_rewrite:
        problems.append("改写内容（修正方案）与所引用建议的同一来源不一致")

    if ref.risk_level:
        _, actual_level = risk_level_of_replacement(source)
        if actual_level and ref.risk_level != actual_level:
            problems.append(
                f"风险等级不一致：引用「{ref.risk_level}」，来源为「{actual_level}」"
            )

    return problems


def verify_reference(ref: SourceRef) -> tuple[bool, str, SourceRef | None]:
    """核验一条来源引用可解且三要素核对到同一来源。

    成功时返回以 canonical 来源回填的 ``verified`` 快照；查询中断或来源缺失
    返回失败结论（不抛异常，便于动作接口给出干净回执）。
    """

    if ref.kind == KIND_MANUAL:
        ref.verified = True
        return True, "手工来源，按原有手续办理", ref

    try:
        source = resolve_replacement(
            code=ref.suggestion_code or None,
            entry_id=ref.suggestion_id,
        )
    except Exception as exc:  # noqa: BLE001 - 查询中断要转成业务核验失败
        return False, f"建议来源查询中断，批准引用暂不能解出（{exc}）", None

    if source is None:
        identity = ref.suggestion_code or ref.suggestion_id or "未知"
        return (
            False,
            f"审批引用的建议来源「{identity}」无法解出，"
            "引用核验失败，不能作为正式送审/用章依据",
            None,
        )

    problems = reconcile(ref, source)
    if problems:
        return False, "来源引用核对失败：" + "；".join(problems), None

    canonical = build_from_replacement(source)
    verified_ref = SourceRef(
        kind=KIND_AUTO,
        suggestion_code=str(source.get("登记编号") or ref.suggestion_code),
        suggestion_id=_as_int(source.get("id")),
        risk_code=canonical.risk_code or ref.risk_code,
        risk_level=canonical.risk_level or ref.risk_level,
        rewrite=str(source.get("修正方案") or ref.rewrite),
        version=str(source.get("生效版本") or ref.version),
        legacy=ref.legacy,
        verified=True,
        note=ref.note,
    )
    return True, "来源引用核验通过，建议编号、风险等级与改写内容核对到同一来源", verified_ref


# ---------------------------------------------------------------------------
# 两侧办理责任各自的入口核验
# ---------------------------------------------------------------------------


def check_approval_for_pass(approval: dict[str, Any]) -> ReferenceVerdict:
    """审批通过（出具签章申请）前核验该审批持有的来源引用。"""

    ref = interpret_approval(approval)
    if ref.kind == KIND_MANUAL:
        return ReferenceVerdict(
            ok=True,
            message="手工录入审批，无自动来源引用，按原有手续办理",
            ref=ref,
            approval=approval,
        )

    ok, message, verified_ref = verify_reference(ref)
    if not ok or verified_ref is None:
        return ReferenceVerdict(ok=False, message=message, ref=ref, approval=approval)
    return ReferenceVerdict(ok=True, message=message, ref=verified_ref, approval=approval)


def check_stamp_reference(stamp: dict[str, Any]) -> ReferenceVerdict:
    """登记用章前核验「本次签章记录实际收到的审批引用」。

    链路：签章单上的审批单号 / ``_approval_id`` → 审批节点 → 审批携带的
    来源快照。审批环节已经核验并落库的完整快照可直接使用，不再实时查询
    原建议详情（旧建议详情暂时不可读时，旧申请仍可凭已取得的批准引用登记）；
    没有任何审批引用的签章视为手工登记用章，沿用原手续。
    """

    code = str(stamp.get("审批单号") or stamp.get("_approval_code") or "").strip()
    approval_id = _as_int(stamp.get("_approval_id"))

    if not code and approval_id is None:
        return ReferenceVerdict(
            ok=True,
            message="手工登记用章，未携带审批来源引用，按原有手续办理",
            ref=SourceRef(kind=KIND_MANUAL, verified=True),
        )

    try:
        approval = resolve_approval(code=code or None, entry_id=approval_id)
    except Exception as exc:  # noqa: BLE001
        return ReferenceVerdict(
            ok=False,
            message=f"签章收到的审批引用查询中断，无法核验（{exc}）",
            approval=None,
        )

    if approval is None:
        identity = code or approval_id or "未知"
        return ReferenceVerdict(
            ok=False,
            message=(
                f"签章记录实际收到的审批引用「{identity}」无法解出，"
                "不能登记用章；请核对审批单号"
            ),
        )

    ref = interpret_approval(approval)
    if ref.kind == KIND_MANUAL:
        return ReferenceVerdict(
            ok=True,
            message="关联审批为手工录入且无自动来源，按原有手续办理",
            ref=ref,
            approval=approval,
        )

    # 审批环节已经取得并持久化的完整核验快照：这是“已经取得的批准引用”，
    # 登记用章只核验本次收到的审批引用，不依赖原建议此刻是否可读。
    if ref.verified and ref.suggestion_code and ref.core_complete():
        return ReferenceVerdict(
            ok=True,
            message="已核验本次签章实际收到的审批来源引用",
            ref=ref,
            approval=approval,
        )

    # 旧格式审批（仅有文本编号、尚无快照）：实时核验一次，通过后由
    # StampService 在动作事务外把快照回写审批行，收拢交接状态。
    ok, message, verified_ref = verify_reference(ref)
    if not ok or verified_ref is None:
        return ReferenceVerdict(
            ok=False, message=message, ref=ref, approval=approval
        )
    return ReferenceVerdict(
        ok=True,
        message=message,
        ref=verified_ref,
        approval=approval,
        persist_approval=True,
    )


def persist_approval_snapshot(approval_id: int | None, ref: SourceRef) -> None:
    """把签章侧实时核验得到的来源快照回写到审批行（跨模块、独立事务）。"""

    if approval_id is None:
        return
    with store.edit("approval"):
        rows = store.rows("approval")
        approval = next((row for row in rows if row.get("id") == approval_id), None)
        if approval is None:
            return
        approval["_source_ref"] = ref.to_dict()
        approval["_source_kind"] = ref.kind
        if ref.kind == KIND_AUTO:
            if ref.suggestion_code and not str(approval.get("_replacement_code") or "").strip():
                approval["_replacement_code"] = ref.suggestion_code
            if ref.suggestion_id is not None and approval.get("_replacement_id") is None:
                approval["_replacement_id"] = ref.suggestion_id


# ---------------------------------------------------------------------------
# 统一回执文案：保留既有字段格式与成功回执内容
# ---------------------------------------------------------------------------


def format_approval_remark(replacement: dict[str, Any]) -> str:
    """送审审批节点备注（沿用原拼接格式，解释规则集中在此）。"""

    return (
        f"修正建议「{replacement.get('登记编号', '')}」已采纳，待审批\n"
        f"修正方案：{replacement.get('修正方案', '')}"
    )


def format_stamp_remark(approval: dict[str, Any], suggestion_code: str = "") -> str:
    """签章申请备注（沿用原拼接格式；建议编号取共同解释结果）。"""

    code = suggestion_code or str(approval.get("_replacement_code") or "")
    return (
        "审批通过后自动生成签章申请\n"
        f"关联审批：{approval.get('登记编号', '')}\n"
        f"原修正建议：{code}"
    )

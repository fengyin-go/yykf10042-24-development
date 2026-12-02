"""通信检查领域服务：通用确认流转之外，接入信号实测确认凭据销项/再测。

新动作（统一走 ``POST /api/commcheck/{id}/actions``）：

- ``凭据销项``（别名 ``凭据消项`` / ``销项`` / ``消项`` 等）：remark 可传
  凭据号；留空时按本记录「关联办理号」自动匹配已签发凭据。设备不一致
  （旧机 45dB vs 换设备后的新 C8）一律拒绝。
- ``安排再测``：把通信待办退回待确认并回写再测原因。
- ``发起拆检``：从本通信待办（旧设备）发出拆检单。
"""
from __future__ import annotations

from app.services import workflow as wf
from app.services.base import BaseModuleService
from app.store import store


class CommcheckService(BaseModuleService):
    MODULE = "commcheck"
    ENTITY = "通信检查"
    OPERATION_TERM = "确认通信"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "检查时间", "通信设备", "设备编号", "信号质量", "数据传输率",
        "登记编号", "关联办理号", "凭据号", "处置结果", "确认结果",
        "销项时间", "接收时间", "凭据检测设备", "关联拆检编号",
        "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["检查时间", "通信设备", "信号质量"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认通信": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # 动作名 -> 处理器；包含题目中「销项/消项」等不同措辞。
    WORKFLOW_ACTIONS: dict[str, str] = {
        "凭据销项": "redeem",
        "凭据消项": "redeem",
        "凭证销项": "redeem",
        "凭证消项": "redeem",
        "凭据办理销项": "redeem",
        "凭据办理消项": "redeem",
        "销项": "redeem",
        "消项": "redeem",
        "通信销项": "redeem",
        "通信消项": "redeem",
        "安排再测": "retest",
        "安排补测": "retest",
        "退回再测": "retest",
        "通知再测": "retest",
        "发起拆检": "create_dismantle",
        "送交拆检": "create_dismantle",
        "提交拆检": "create_dismantle",
        "发拆检": "create_dismantle",
    }

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action in self.ACTION_RULES:
            return super().run_action(entry_id, action, remark)
        handler = self.WORKFLOW_ACTIONS.get(action)
        if handler is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        try:
            with store.transaction(
                self.MODULE, wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.DISMANTLE_MODULE
            ) as tx:
                row = tx.find(self.MODULE, entry_id)
                if row is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

                if handler == "redeem":
                    cred_no = (remark or "").strip() or None
                    updated, message, _meta = wf.redeem_by_credential(tx, entry_id, cred_no)
                    updated["workflow"] = {
                        "处置结果": updated.get("处置结果"),
                        "凭据号": updated.get("凭据号"),
                        "接收时间": updated.get("接收时间"),
                        "凭据检测设备": updated.get("凭据检测设备"),
                        "销项时间": updated.get("销项时间"),
                    }
                    return updated, message

                if handler == "retest":
                    updated, message = wf.arrange_retest(tx, entry_id, remark)
                    updated["workflow"] = {
                        "处置结果": updated.get("处置结果"),
                        "确认结果": updated.get("确认结果"),
                        "再测时间": updated.get("再测时间"),
                    }
                    return updated, message

                # 发起拆检：以本通信待办登记的设备与关联办理号为来源。
                handling_no = wf.handling_of_row(row)
                dismantle, message, _created = wf.create_dismantle(
                    tx,
                    handling_no=handling_no or None,
                    comm_id=entry_id,
                    actor="交接人",
                )
                row["关联拆检编号"] = dismantle["拆检编号"]
                return row, message
        except wf.WorkflowFailure as exc:
            return None, str(exc)

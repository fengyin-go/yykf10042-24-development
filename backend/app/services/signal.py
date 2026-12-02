"""信号测试领域服务：通用登记/状态流转之外，承载 S19 实测确认回查工作流。

新动作（均可走统一的 ``POST /api/signal/{id}/actions`` 入口）：

- ``确认回查``：按本记录的原测试号/办理号核对实测是否已收下，命中即签发凭据；
- ``接收实测确认`` / ``上报实测确认`` / ``重传确认``：现场读数到达或重传，
  幂等收敛到同一回执并保留原接收时间；
- ``签发凭据``：对已收下的实测补发/取回信号实测确认凭据；
- ``发起拆检``：从该信号对应的旧设备待办发出一笔拆检单。

另外，原有 ``确认信号`` 按钮在完成标准状态流转的同时，会把本行携带的读数
登记为一笔实测回执（幂等），使「确认按钮收下读数」与「确认回查恢复」连通。
动作名保留题目用语的常见别名，便于不同入口编排。
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.services import workflow as wf
from app.services.base import BaseModuleService
from app.store import store


class SignalService(BaseModuleService):
    MODULE = "signal"
    ENTITY = "信号测试"
    OPERATION_TERM = "确认信号"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "测试时间", "信号频率", "信号强度", "通信协议", "登记编号",
        "办理号", "设备位号", "检测设备", "设备编号",
        "接收时间", "凭据号", "回查状态", "处置结果", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["测试时间", "信号频率", "信号强度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认信号": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # 规范动作 -> 工作流处理器；键同时包含题目里的同义说法。
    WORKFLOW_ACTIONS: dict[str, str] = {
        "确认回查": "recheck",
        "回查确认": "recheck",
        "确认回查凭据": "recheck",
        "接收实测确认": "receive",
        "上报实测确认": "receive",
        "上报确认": "receive",
        "重传确认": "receive",
        "接收确认": "receive",
        "确认实测": "receive",
        "提交实测确认": "receive",
        "签发凭据": "credential",
        "发出凭据": "credential",
        "签发信号实测确认凭据": "credential",
        "开具凭据": "credential",
        "获取凭据": "credential",
        "发起拆检": "create_dismantle",
        "送交拆检": "create_dismantle",
        "提交拆检": "create_dismantle",
        "发拆检": "create_dismantle",
        "拆检申请": "create_dismantle",
        "发起拆检单": "create_dismantle",
    }

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action == "确认信号":
            return self._confirm_signal_with_receipt(entry_id)
        if action in self.ACTION_RULES:
            return super().run_action(entry_id, action, remark)
        handler_name = self.WORKFLOW_ACTIONS.get(action)
        if handler_name is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        try:
            with store.transaction(
                self.MODULE, wf.CASES_MODULE, wf.COMM_MODULE, wf.DISMANTLE_MODULE
            ) as tx:
                row = tx.find(self.MODULE, entry_id)
                if row is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
                handling_no = wf.handling_of_row(row)
                if not handling_no:
                    return None, "该信号记录缺少登记编号/办理号，无法按原测试号回查"

                if handler_name == "recheck":
                    wf.get_or_create_case(tx, handling_no, signal_row=row)
                    result = wf.recheck(tx, handling_no, actor=remark or "记录员")
                    row["workflow"] = wf.public_case(result["case"])
                    return row, result["message"]

                if handler_name == "receive":
                    payload: dict[str, Any] = {}
                    if remark and remark.strip().startswith("{"):
                        try:
                            payload = json.loads(remark)
                        except json.JSONDecodeError:
                            payload = {}
                    receipt, case, created = wf.receive_confirmation(tx, handling_no, payload)
                    result = wf.recheck(tx, handling_no, actor="记录员回查")
                    row["workflow"] = wf.public_case(case)
                    if not created:
                        message = (
                            f"重传已幂等核对：{handling_no} 的 {receipt.get('reading')} 沿用原回执 "
                            f"{receipt['receipt_id']}，原接收时间 {receipt['received_at']}、"
                            f"检测设备 {receipt.get('device_name') or receipt.get('device_id')} 均未改变；"
                            f"确认凭据 {case.get('credential', {}).get('credential_no', '待回查签发')}。"
                        )
                    else:
                        message = result["message"]
                    return row, message

                if handler_name == "credential":
                    case = wf.get_or_create_case(tx, handling_no, signal_row=row)
                    credential = wf.issue_credential(case)
                    wf._stamp_signal_rows(
                        tx, handling_no, 凭据号=credential["credential_no"],
                        接收时间=credential["received_at"], 回查状态="已收下实测",
                    )
                    row["凭据号"] = credential["credential_no"]
                    row["接收时间"] = credential["received_at"]
                    row["回查状态"] = "已收下实测"
                    row["workflow"] = wf.public_case(case)
                    return row, (
                        f"信号实测确认凭据已发出：{credential['credential_no']}"
                        f"（{credential['reading']}，原接收时间 {credential['received_at']}，"
                        f"检测设备 {credential['device_name'] or credential['device_id']}），"
                        "可交通信检查人员凭此办理销项。"
                    )

                if handler_name == "create_dismantle":
                    dismantle, message, _created = wf.create_dismantle(
                        tx, handling_no=handling_no, signal_id=entry_id, actor="交接人"
                    )
                    row["关联拆检编号"] = dismantle["拆检编号"]
                    row["workflow"] = wf.public_case(wf.find_case(tx, handling_no))
                    return row, message

            return None, "工作流事务未产生结果"
        except wf.WorkflowFailure as exc:
            return None, str(exc)

    def _confirm_signal_with_receipt(self, entry_id: int):
        """原有「确认信号」按钮：标准状态流转 + 顺手登记实测回执（幂等）。"""
        try:
            with store.transaction(
                self.MODULE, wf.CASES_MODULE, wf.COMM_MODULE, wf.DISMANTLE_MODULE
            ) as tx:
                row = tx.find(self.MODULE, entry_id)
                if row is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
                row["status"] = "已确认"
                row["pending"] = False
                row["abnormal"] = False
                note = ""
                handling_no = wf.handling_of_row(row)
                reading = str(row.get("信号强度") or "").strip()
                # 仅当本行携带像样的实测读数（含数字，如 45dB）时才顺手登记回执；
                # 「待实测」「信号测试样例」这类占位/样例值不构成实测收下。
                if handling_no and reading and re.search(r"\d", reading):
                    try:
                        receipt, _case, created = wf.receive_confirmation(
                            tx,
                            handling_no,
                            {
                                "reading": reading,
                                "device_id": row.get("设备编号") or None,
                                "device_name": row.get("检测设备") or None,
                                "source": "确认信号按钮收下读数",
                            },
                        )
                        note = (
                            f" 同时登记实测回执 {receipt['receipt_id']}：接收时间 {receipt['received_at']}，"
                            f"检测设备 {receipt.get('device_name') or receipt.get('device_id') or '未登记'}；"
                            f"{'首次收下' if created else '重传幂等，沿用原回执'}，可执行「确认回查」签发凭据。"
                        )
                    except wf.WorkflowFailure as exc:
                        note = f" 实测回执未登记（{exc}）；可在补充检测设备后用「接收实测确认」上报。"
                return row, f"{self.ENTITY}已确认信号。{note}".rstrip()
        except wf.WorkflowFailure as exc:
            return None, str(exc)

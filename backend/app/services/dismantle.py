"""拆检管理领域服务：旧设备退役交接后的拆检单与台架送检资格分层。

拆检单的关键不是状态翻转，而是区分两层事实：

- 「准备申请已收下」：交接人从旧设备待办发出拆检，系统收下申请；
- 「已具备实际送检资格」：机务退役交接已独立签收（证明有权送检），
  且按关联办理号回查到同一台旧机的原实测与有效凭据（45dB 可作现场备查），
  经 ``核对进台架`` 后才成立。

动作（含题目用语的别名，统一走 ``/api/dismantle/{id}/actions``）：
签收退役交接 / 提交台架送检 / 核对进台架 / 完成拆检（登记拆开）/
原机补测（仅未拆开时允许）。
"""
from __future__ import annotations

from app.services import workflow as wf
from app.services.base import BaseModuleService
from app.store import store


class DismantleService(BaseModuleService):
    MODULE = "dismantle"
    ENTITY = "拆检单"
    OPERATION_TERM = "办理拆检"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "拆检编号", "关联办理号", "设备位号", "设备编号", "检测设备",
        "拆检阶段", "申请性质", "发起来源", "发起时间", "发起人",
        "退役交接状态", "退役交接签收人", "退役交接时间",
        "台架送检状态", "台架送检时间", "台架班", "台架送检说明",
        "送检资格", "备查读数", "备查凭据号", "原接收时间", "备查检测设备",
        "是否已拆开", "拆开时间", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["拆检编号", "检测设备"]
    STATUS_ORDER = ["草稿", "待确认", "已受理", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    WORKFLOW_ACTIONS: dict[str, str] = {
        # 机务独立签收旧机退役交接
        "签收退役交接": "retirement",
        "退役交接签收": "retirement",
        "签收退役交接单": "retirement",
        "机务签收": "retirement",
        "退役交接": "retirement",
        "签收交接": "retirement",
        # 台架班提交实际送检申请（不指定先拆/等确认）
        "提交台架送检": "bench",
        "台架送检": "bench",
        "提交送检": "bench",
        "台架班送检": "bench",
        "申请台架送检": "bench",
        "提交实际送检": "bench",
        # 核对旧机能否进台架（资格闸门）
        "核对进台架": "bench_check",
        "进台架核对": "bench_check",
        "核对台架资格": "bench_check",
        "台架核对": "bench_check",
        "能否进台架": "bench_check",
        "核对能否进台架": "bench_check",
        # 登记拆开 / 完成拆检
        "完成拆检": "disassemble",
        "登记拆开": "disassemble",
        "拆开": "disassemble",
        "拆检完成": "disassemble",
        "拆检完毕": "disassemble",
        # 暂不拆时在原机补测
        "原机补测": "retest",
        "原机复测": "retest",
        "旧机补测": "retest",
        "在原机补测": "retest",
        "原机补测一次": "retest",
    }

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action in self.ACTION_RULES:
            return super().run_action(entry_id, action, remark)
        handler = self.WORKFLOW_ACTIONS.get(action)
        if handler is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        try:
            with store.transaction(
                self.MODULE, wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.COMM_MODULE
            ) as tx:
                row = tx.find(self.MODULE, entry_id)
                if row is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

                if handler == "retirement":
                    updated, message = wf.sign_retirement(
                        tx, entry_id, {"signer": remark} if remark else None
                    )
                    return updated, message

                if handler == "bench":
                    updated, message = wf.submit_bench(
                        tx, entry_id, {"team": remark} if remark else None
                    )
                    return updated, message

                if handler == "bench_check":
                    updated, message, meta = wf.bench_check(tx, entry_id)
                    updated["bench_check"] = meta
                    return updated, message

                if handler == "disassemble":
                    updated, message = wf.disassemble(tx, entry_id)
                    return updated, message

                if handler == "retest":
                    updated, message = wf.retest_on_original(
                        tx, entry_id, {"actor": remark} if remark else None
                    )
                    case = wf.find_case(tx, str(updated.get("关联办理号") or ""))
                    updated["workflow"] = wf.public_case(case)
                    return updated, message

            return None, "拆检工作流未产生结果"
        except wf.WorkflowFailure as exc:
            return None, str(exc)

"""S19 实测确认工作流的语义化接口。

通用资源动作（``POST /api/{module}/{id}/actions``）已能驱动全部流程，
这里另外提供按办理号/凭据操作的细粒度接口，方便现场入口与验收脚本编排
「两种断网情形 → 先发拆检 → 再恢复 S19」的完整链路。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.services import workflow as wf
from app.store import store

router = APIRouter(prefix="/api/workflow", tags=["S19 实测确认工作流"])


class ReceiveBody(BaseModel):
    request_id: str | None = None
    seq: int | None = None
    device_id: str | None = None
    device_name: str | None = None
    reading: str | None = None
    received_at: str | None = None
    source: str | None = None
    is_retest: bool = False
    actor: str | None = None


class RecheckBody(BaseModel):
    actor: str | None = None


class RequestBody(BaseModel):
    request_id: str
    seq: int | None = None
    sent_at: str | None = None
    response_state: str | None = None
    reading: str | None = None
    device_id: str | None = None
    note: str | None = None


class RedeemBody(BaseModel):
    credential_no: str | None = None
    remark: str | None = None


class RemarkBody(BaseModel):
    remark: str | None = None
    actor: str | None = None
    signer: str | None = None
    team: str | None = None
    reason: str | None = None


def _failure(exc: wf.WorkflowFailure) -> dict[str, Any]:
    return {"ok": False, "message": str(exc)}


@router.get("/cases")
def list_cases() -> dict[str, Any]:
    cases = store.rows(wf.CASES_MODULE)
    return {"ok": True, "items": [wf.public_case(c) for c in cases], "total": len(cases)}


@router.get("/cases/{handling_no}")
def get_case(handling_no: str) -> dict[str, Any]:
    with store.transaction(
        wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.DISMANTLE_MODULE, wf.COMM_MODULE
    ) as tx:
        snapshot = wf.case_snapshot(tx, handling_no)
    if snapshot is None:
        return {"ok": True, "case": None, "message": f"办理号 {handling_no} 暂无确认回查台账"}
    return {"ok": True, "case": snapshot}


@router.post("/cases/{handling_no}/recheck")
def recheck_case(handling_no: str, body: RecheckBody | None = None) -> dict[str, Any]:
    body = body or RecheckBody()
    with store.transaction(
        wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.DISMANTLE_MODULE, wf.COMM_MODULE
    ) as tx:
        wf.get_or_create_case(tx, handling_no)
        result = wf.recheck(tx, handling_no, actor=body.actor or "记录员")
        snapshot = wf.case_snapshot(tx, handling_no)
    return {"ok": True, "message": result["message"], "found": result["found"], "case": snapshot}


@router.post("/cases/{handling_no}/receive")
def receive_case(handling_no: str, body: ReceiveBody) -> dict[str, Any]:
    try:
        with store.transaction(
            wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.DISMANTLE_MODULE, wf.COMM_MODULE
        ) as tx:
            payload = body.model_dump(exclude_none=True)
            receipt, case, created = wf.receive_confirmation(tx, handling_no, payload)
            snapshot = wf.case_snapshot(tx, handling_no)
        return {
            "ok": True,
            "created": created,
            "message": (
                f"已收下 {handling_no} 实测 {receipt.get('reading')}："
                f"接收时间 {receipt['received_at']}，检测设备 "
                f"{receipt.get('device_name') or receipt.get('device_id')}"
                + ("（首次写入）" if created else "（重传幂等，沿用原回执）")
            ),
            "receipt": receipt,
            "case": snapshot,
        }
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/cases/{handling_no}/requests")
def record_request(handling_no: str, body: RequestBody) -> dict[str, Any]:
    with store.transaction(wf.CASES_MODULE) as tx:
        result = wf.record_request(tx, handling_no, body.model_dump(exclude_none=True))
    return {"ok": True, "message": f"已登记确认请求 {body.request_id}", **result}


@router.post("/cases/{handling_no}/credential")
def issue_credential(handling_no: str) -> dict[str, Any]:
    try:
        with store.transaction(wf.CASES_MODULE, wf.SIGNAL_MODULE) as tx:
            case = wf.get_or_create_case(tx, handling_no)
            credential = wf.issue_credential(case)
            wf._stamp_signal_rows(
                tx, handling_no, 凭据号=credential["credential_no"],
                接收时间=credential["received_at"], 回查状态="已收下实测",
            )
            snapshot = wf.case_snapshot(tx, handling_no)
        return {
            "ok": True,
            "message": f"信号实测确认凭据已签发：{credential['credential_no']}",
            "credential": credential,
            "case": snapshot,
        }
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/cases/{handling_no}/dismantle")
def create_case_dismantle(handling_no: str, body: RecheckBody | None = None) -> dict[str, Any]:
    try:
        actor = (body.actor if body else None) or "交接人"
        with store.transaction(
            wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.COMM_MODULE, wf.DISMANTLE_MODULE
        ) as tx:
            row, message, created = wf.create_dismantle(
                tx, handling_no=handling_no, actor=actor
            )
            snapshot = wf.case_snapshot(tx, handling_no)
        return {"ok": True, "message": message, "created": created, "entry": row, "case": snapshot}
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/commcheck/{entry_id}/redeem")
def redeem_comm(entry_id: int, body: RedeemBody | None = None) -> dict[str, Any]:
    body = body or RedeemBody()
    try:
        with store.transaction(
            wf.COMM_MODULE, wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.DISMANTLE_MODULE
        ) as tx:
            comm, message, meta = wf.redeem_by_credential(
                tx, entry_id, (body.credential_no or body.remark or "").strip() or None
            )
            return {"ok": True, "message": message, "entry": comm, "meta": meta}
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/commcheck/{entry_id}/retest")
def retest_comm(entry_id: int, body: RemarkBody | None = None) -> dict[str, Any]:
    body = body or RemarkBody()
    try:
        with store.transaction(wf.COMM_MODULE, wf.CASES_MODULE) as tx:
            comm, message = wf.arrange_retest(tx, entry_id, body.reason or body.remark)
            return {"ok": True, "message": message, "entry": comm}
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/dismantle/{entry_id}/retirement-sign")
def sign_retirement(entry_id: int, body: RemarkBody | None = None) -> dict[str, Any]:
    body = body or RemarkBody()
    try:
        with store.transaction(wf.DISMANTLE_MODULE, wf.CASES_MODULE) as tx:
            row, message = wf.sign_retirement(
                tx, entry_id, {"signer": body.signer or body.actor} if (body.signer or body.actor) else None
            )
            return {"ok": True, "message": message, "entry": row}
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/dismantle/{entry_id}/bench-submit")
def bench_submit(entry_id: int, body: RemarkBody | None = None) -> dict[str, Any]:
    body = body or RemarkBody()
    try:
        with store.transaction(wf.DISMANTLE_MODULE, wf.CASES_MODULE) as tx:
            row, message = wf.submit_bench(
                tx, entry_id, {"team": body.team or body.actor} if (body.team or body.actor) else None
            )
            return {"ok": True, "message": message, "entry": row}
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/dismantle/{entry_id}/bench-check")
def bench_check(entry_id: int) -> dict[str, Any]:
    try:
        with store.transaction(wf.DISMANTLE_MODULE, wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.COMM_MODULE) as tx:
            row, message, meta = wf.bench_check(tx, entry_id)
            return {"ok": True, "message": message, "eligible": meta["eligible"], "conditions": meta["conditions"], "entry": row}
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/dismantle/{entry_id}/disassemble")
def disassemble(entry_id: int, body: RemarkBody | None = None) -> dict[str, Any]:
    body = body or RemarkBody()
    try:
        with store.transaction(wf.DISMANTLE_MODULE, wf.CASES_MODULE) as tx:
            row, message = wf.disassemble(tx, entry_id, {"at": body.remark} if body.remark else None)
            return {"ok": True, "message": message, "entry": row}
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/dismantle/{entry_id}/retest-original")
def retest_original(entry_id: int, body: RemarkBody | None = None) -> dict[str, Any]:
    body = body or RemarkBody()
    try:
        with store.transaction(wf.DISMANTLE_MODULE, wf.CASES_MODULE, wf.SIGNAL_MODULE, wf.COMM_MODULE) as tx:
            row, message = wf.retest_on_original(
                tx, entry_id, {"actor": body.actor or body.signer} if (body.actor or body.signer) else None
            )
            return {"ok": True, "message": message, "entry": row}
    except wf.WorkflowFailure as exc:
        return _failure(exc)


@router.post("/reset")
def reset_workflow() -> dict[str, Any]:
    with store.transaction(wf.CASES_MODULE, wf.DISMANTLE_MODULE, wf.SIGNAL_MODULE, wf.COMM_MODULE) as tx:
        info = wf.reset_scenario(tx)
    return {"ok": True, "message": "S19 场景已复位到初始基线", **info}

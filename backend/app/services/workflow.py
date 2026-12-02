"""S19 信号实测确认工作流领域引擎。

覆盖题目要求的完整链路：

1. 记录员按原测试号（办理号，如 S19）执行「确认回查」，核对服务器到底
   有没有收下读数；命中已收下的实测时签发「信号实测确认凭据」。
2. 中断后重试/重传按 ``(办理号, 检测设备, 读数)`` 幂等收敛到同一笔回执，
   始终保留第一次收下时的接收时间与检测设备；S19 只有一个实测办理号。
3. 通信检查凭凭据「销项」或「安排再测」，确认结果回写通信待办；
   销项强制校验凭据设备与通信记录设备一致，旧机 45dB 不能替新 C8 通过检查。
4. 旧设备待办可发起一笔拆检：拆检单先只代表「准备申请已收下」；
   机务退役交接签收只证明旧机有权送检，台架送检申请不指定先拆还是等确认；
   只有「退役交接已签收 + 同机原实测已回查且有凭据」才具备实际送检资格、
   可以进台架。旧机拆开后不能再原机补测，未拆则可以在原机补测。

引擎函数都接收 store 的 ``Transaction``，由服务层或路由层开启事务，
保证信号行、案例台账、通信记录、拆检单在同一写事务内落库。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import re
from typing import Any, TYPE_CHECKING

from app.seed import SEED_ROWS

if TYPE_CHECKING:  # pragma: no cover
    from app.store import Transaction

# 业务现场统一使用北京时间（UTC+8），与种子场景时间戳保持同一口径。
BEIJING_TZ = timezone(timedelta(hours=8))

SIGNAL_MODULE = "signal"
COMM_MODULE = "commcheck"
DISMANTLE_MODULE = "dismantle"
CASES_MODULE = "signal_cases"

# 拆检阶段 / 资格的标准文案，前端与验收脚本都按这些词核对。
STAGE_PREP = "准备申请已收下"
STAGE_QUALIFIED = "已具备实际送检资格（可进台架，45dB 作现场备查）"
STAGE_DISASSEMBLED = "旧机已拆开（不能再补做本次现场实测）"
QUALIFICATION_NO = "不具备（仅收下准备申请，S19 尚未查到实测）"
QUALIFICATION_YES = "已具备实际送检资格（同机原实测凭据可作现场备查）"
RETIREMENT_SIGNED = "机务已独立签收"

CREDENTIAL_PREFIX = "QZ-XH"


class WorkflowFailure(Exception):
    """业务校验失败：路由/动作层据此返回 ok=False 与可读原因。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(BEIJING_TZ).isoformat(timespec="seconds")


def is_retirement_signed(row: dict[str, Any]) -> bool:
    status = str(row.get("退役交接状态") or "").strip()
    # 标准值为「机务已独立签收」；初始值为「未签收」。
    return bool(status) and "签收" in status and "未签收" not in status and not status.startswith("未")


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def handling_of_row(row: dict[str, Any] | None) -> str:
    if not row:
        return ""
    for key in ("办理号", "关联办理号", "登记编号", "测试编号", "原测试号"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return ""


def _reading_parts(reading: Any) -> tuple[str, int | None, str]:
    text = str(reading or "").strip()
    match = re.search(r"(-?\d+(?:\.\d+)?)", text)
    value = float(match.group(1)) if match else None
    unit = "dB" if "db" in text.lower() else ""
    if value is not None and value == int(value):
        value = int(value)
    return text, value, unit


def device_fingerprint(device_id: Any, device_name: Any) -> dict[str, Any]:
    """把设备标识归一成可比较的强指纹，避免 C8 这种位号把新旧机误判为同一台。"""
    ids = str(device_id or "").strip()
    names = str(device_name or "").strip()
    blob = f"{ids} {names}"
    strong: set[str] = set()
    if ids:
        strong.add(ids.upper())
        for code in re.findall(r"[A-Za-z]{2,}(?:-[A-Za-z0-9]+)+", ids):
            strong.add(code.upper())
    for code in re.findall(r"[A-Za-z]{2,}(?:-[A-Za-z0-9]+)+", blob):
        strong.add(code.upper())
    # 形如 C8-OLD / C8-NEW-01 的带角色后缀位号
    for code in re.findall(r"C\d+[-_][A-Za-z0-9]+", blob, flags=re.IGNORECASE):
        strong.add(code.upper().replace("_", "-"))
    role = ""
    if "旧" in blob or "退役" in blob:
        role = "old"
    elif "新" in blob:
        role = "new"
    beacon = ""
    beacon_match = re.search(r"C\d+", blob)
    if beacon_match:
        beacon = beacon_match.group(0).upper()
    return {"strong": strong, "role": role, "beacon": beacon}


def devices_match(
    cred_device_id: Any,
    cred_device_name: Any,
    comm_device_id: Any,
    comm_device_name: Any,
) -> bool:
    """凭据设备与通信记录设备是否为同一台检测设备（新旧 C8 必须判为不一致）。"""
    cred = device_fingerprint(cred_device_id, cred_device_name)
    comm = device_fingerprint(comm_device_id, comm_device_name)
    if cred["strong"] and comm["strong"] and (cred["strong"] & comm["strong"]):
        return True
    # 有明确新旧角色且角色冲突时，绝不允许通过（旧机读数不能替新设备）。
    if cred["role"] and comm["role"] and cred["role"] != comm["role"]:
        return False
    # 仅有共同位号（如 C8）不足以认定同一台；但若双方都没有强标识且角色一致，
    # 退化为位号+角色比较，兼容只填了中文设备名的历史记录。
    if cred["beacon"] and cred["beacon"] == comm["beacon"]:
        if cred["role"] or comm["role"]:
            return cred["role"] == comm["role"] or not (cred["role"] and comm["role"])
        return True
    return False


def credential_no_for(handling_no: str, reading: str, device_id: str) -> str:
    reading_code = re.sub(r"[^0-9A-Za-z]+", "", str(reading or "")).upper() or "READ"
    device_code = re.sub(r"[^0-9A-Za-z]+", "-", str(device_id or "DEV")).strip("-").upper()
    return f"{CREDENTIAL_PREFIX}-{handling_no}-{device_code}-{reading_code}"


# ---------------------------------------------------------------------------
# 案例台账
# ---------------------------------------------------------------------------

def find_case(tx: "Transaction", handling_no: str) -> dict[str, Any] | None:
    return next(
        (c for c in tx.rows(CASES_MODULE) if c.get("handling_no") == handling_no),
        None,
    )


def _case_defaults_from_signal(tx: "Transaction", handling_no: str) -> dict[str, Any]:
    row = next(
        (r for r in tx.rows(SIGNAL_MODULE) if handling_of_row(r) == handling_no),
        None,
    )
    if row is None:
        return {}
    _, value, unit = _reading_parts(row.get("信号强度"))
    return {
        "signal_id": row.get("id"),
        "beacon": str(row.get("设备位号") or "").strip(),
        "reading": str(row.get("信号强度") or "").strip() or None,
        "reading_value": value,
        "unit": unit,
        "old_device": {
            "device_id": str(row.get("设备编号") or "").strip(),
            "device_name": str(row.get("检测设备") or "").strip(),
        }
        if str(row.get("设备编号") or row.get("检测设备") or "").strip()
        else None,
    }


def get_or_create_case(
    tx: "Transaction",
    handling_no: str,
    *,
    signal_row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    case = find_case(tx, handling_no)
    if case is not None:
        return case
    defaults = _case_defaults_from_signal(tx, handling_no)
    if signal_row is not None:
        defaults.update(
            {
                "signal_id": signal_row.get("id"),
                "beacon": str(signal_row.get("设备位号") or defaults.get("beacon") or ""),
                "reading": str(signal_row.get("信号强度") or defaults.get("reading") or "").strip() or defaults.get("reading"),
            }
        )
        device_id = str(signal_row.get("设备编号") or "").strip()
        device_name = str(signal_row.get("检测设备") or "").strip()
        if device_id or device_name:
            defaults["old_device"] = {"device_id": device_id, "device_name": device_name}
    _, reading_value, unit = _reading_parts(defaults.get("reading"))
    case = {
        "handling_no": handling_no,
        "title": f"{handling_no} 信号实测确认案例",
        "beacon": defaults.get("beacon") or "",
        "signal_id": defaults.get("signal_id"),
        "new_signal_id": None,
        "old_device": defaults.get("old_device") or {"device_id": "", "device_name": ""},
        "new_device": {"device_id": "", "device_name": ""},
        "reading": defaults.get("reading") or "",
        "reading_value": reading_value,
        "unit": unit or "dB",
        "phase": "等待回查",
        "receipt": None,
        "credential": None,
        "requests": [],
        "intake_log": [],
        "rechecks": [],
        "links": {"dismantle_ids": [], "comm_ids": []},
        "updated_at": now_iso(),
    }
    tx.rows(CASES_MODULE).append(case)
    return case


def _stamp_signal_rows(tx: "Transaction", handling_no: str, **stamps: Any) -> list[dict[str, Any]]:
    touched = []
    for row in tx.rows(SIGNAL_MODULE):
        if handling_of_row(row) == handling_no:
            row.update({k: v for k, v in stamps.items() if v is not None})
            touched.append(row)
    return touched


def public_case(case: dict[str, Any] | None) -> dict[str, Any] | None:
    """返回可直接给前端/接口的案例快照（深拷贝，避免序列化期间被改动）。"""
    return deepcopy(case) if case is not None else None


def case_snapshot(tx: "Transaction", handling_no: str) -> dict[str, Any] | None:
    case = find_case(tx, handling_no)
    if case is None:
        return None
    snap = deepcopy(case)
    snap["signal_rows"] = [
        deepcopy(r) for r in tx.rows(SIGNAL_MODULE) if handling_of_row(r) == handling_no
    ]
    snap["dismantle"] = [
        deepcopy(r)
        for r in tx.rows(DISMANTLE_MODULE)
        if str(r.get("关联办理号") or "") == handling_no
    ]
    snap["comm_records"] = [
        deepcopy(r)
        for r in tx.rows(COMM_MODULE)
        if str(r.get("关联办理号") or handling_of_row(r)) == handling_no
    ]
    return snap


# ---------------------------------------------------------------------------
# 确认请求与实测收下（幂等）
# ---------------------------------------------------------------------------

def record_request(tx: "Transaction", handling_no: str, payload: dict[str, Any]) -> dict[str, Any]:
    case = get_or_create_case(tx, handling_no)
    request_id = str(payload.get("request_id") or f"REQ-{handling_no}-{len(case['requests']) + 1}")
    existing = next((r for r in case["requests"] if r.get("request_id") == request_id), None)
    if existing is not None:
        existing.update({k: v for k, v in payload.items() if v is not None})
        event = existing
        created = False
    else:
        event = {
            "seq": int(payload.get("seq") or len(case["requests"]) + 1),
            "request_id": request_id,
            "sent_at": payload.get("sent_at") or now_iso(),
            "response_state": payload.get("response_state") or "已发送",
            "reading": payload.get("reading") or case.get("reading") or "",
            "device_id": payload.get("device_id")
            or (case.get("old_device") or {}).get("device_id")
            or "",
            "note": payload.get("note") or "",
        }
        case["requests"].append(event)
        created = True
    case["updated_at"] = now_iso()
    return {"request": event, "created": created, "case": public_case(case)}


def receive_confirmation(
    tx: "Transaction",
    handling_no: str,
    payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """收下一笔现场实测确认。

    同一 ``(办理号, 检测设备, 读数)`` 的重传幂等返回原回执，保留原接收时间；
    只有真正首次写入才生成新回执。
    """
    payload = payload or {}
    case = get_or_create_case(tx, handling_no)

    device_id = str(
        payload.get("device_id")
        or (case.get("old_device") or {}).get("device_id")
        or ""
    ).strip()
    device_name = str(
        payload.get("device_name")
        or (case.get("old_device") or {}).get("device_name")
        or ""
    ).strip()
    reading = str(payload.get("reading") or case.get("reading") or "").strip()
    reading_text, reading_value, unit = _reading_parts(reading)
    if not reading_text:
        raise WorkflowFailure(f"办理号 {handling_no} 缺少信号强度读数，无法收下实测确认")
    if not device_id and not device_name:
        raise WorkflowFailure(f"办理号 {handling_no} 缺少检测设备，重试须能给出检测设备")

    idem_key = f"{handling_no}|{device_id or device_name}|{reading_text.upper()}"
    existing = case.get("receipt")
    if existing is not None and existing.get("idempotency_key") == idem_key:
        existing["retransmit_count"] = int(existing.get("retransmit_count", 0)) + 1
        existing["last_retransmit_at"] = now_iso()
        case["intake_log"].append(
            {
                "at": now_iso(),
                "request_id": payload.get("request_id") or existing.get("request_id"),
                "result": "幂等命中：重传沿用原回执与原接收时间",
                "receipt_id": existing["receipt_id"],
            }
        )
        if payload.get("request_id"):
            _attach_request(case, payload, reading_text, device_id)
        case["updated_at"] = now_iso()
        _stamp_receipt_on_signal_rows(tx, handling_no, existing)
        return existing, case, False

    request_id = str(
        payload.get("request_id")
        or f"REQ-{handling_no}-{len(case['requests']) + 1:02d}"
    )
    received_at = str(payload.get("received_at") or now_iso())
    stamp = re.sub(r"[^0-9]", "", received_at)[:14] or datetime.now().strftime("%Y%m%d%H%M%S")
    receipt_seq = len(case["intake_log"]) + 1
    receipt_id = f"RCV-{handling_no}-{stamp}-{receipt_seq:02d}"
    receipt = {
        "receipt_id": receipt_id,
        "handling_no": handling_no,
        "request_id": request_id,
        "seq": len(case["requests"]) + 1,
        "device_id": device_id,
        "device_name": device_name,
        "reading": reading_text,
        "reading_value": reading_value,
        "unit": unit or "dB",
        "received_at": received_at,
        "idempotency_key": idem_key,
        "source": payload.get("source") or "现场实测确认",
        "kind": "原机补测" if payload.get("is_retest") else "现场实测",
        "retransmit_count": 0,
    }
    case["receipt"] = receipt
    case["phase"] = "已收下实测"
    case["reading"] = reading_text
    case["reading_value"] = reading_value
    case["unit"] = unit or "dB"
    if device_id or device_name:
        case["old_device"] = {"device_id": device_id, "device_name": device_name}
    if payload.get("request_id"):
        _attach_request(case, payload, reading_text, device_id)
    case["intake_log"].append(
        {
            "at": now_iso(),
            "request_id": request_id,
            "result": "首次收下读数",
            "receipt_id": receipt_id,
            "received_at": received_at,
        }
    )
    case["updated_at"] = now_iso()
    _stamp_receipt_on_signal_rows(tx, handling_no, receipt)
    return receipt, case, True


def _signal_row_reading(tx: "Transaction", handling_no: str) -> str:
    row = next((r for r in tx.rows(SIGNAL_MODULE) if handling_of_row(r) == handling_no), None)
    return str(row.get("信号强度") or "") if row else ""


def _stamp_receipt_on_signal_rows(
    tx: "Transaction",
    handling_no: str,
    receipt: dict[str, Any],
) -> None:
    """把回执关键字段回写到原信号测试行，保证列表/刷新后与案例台账一致。"""
    for row in tx.rows(SIGNAL_MODULE):
        if handling_of_row(row) != handling_no:
            continue
        current_reading = str(row.get("信号强度") or "").strip()
        if not current_reading or current_reading.startswith("待"):
            row["信号强度"] = receipt.get("reading") or current_reading
        row["接收时间"] = receipt["received_at"]
        row["检测设备"] = receipt.get("device_name") or row.get("检测设备") or ""
        row["设备编号"] = receipt.get("device_id") or row.get("设备编号") or ""
        row["回查状态"] = "已收下实测"


def _attach_request(case: dict[str, Any], payload: dict[str, Any], reading: str, device_id: str) -> None:
    request_id = payload.get("request_id")
    if not request_id:
        return
    if any(r.get("request_id") == request_id for r in case["requests"]):
        return
    case["requests"].append(
        {
            "seq": len(case["requests"]) + 1,
            "request_id": request_id,
            "sent_at": payload.get("sent_at") or now_iso(),
            "response_state": payload.get("response_state") or "重传",
            "reading": reading,
            "device_id": device_id,
            "note": payload.get("note") or "",
        }
    )


# ---------------------------------------------------------------------------
# 确认回查与凭据签发
# ---------------------------------------------------------------------------

def issue_credential(case: dict[str, Any]) -> dict[str, Any]:
    if case.get("credential"):
        return case["credential"]
    receipt = case.get("receipt")
    if not receipt:
        raise WorkflowFailure(
            f"办理号 {case.get('handling_no')} 尚无已收下的实测读数，不能签发信号实测确认凭据"
        )
    credential_no = credential_no_for(
        case["handling_no"], receipt.get("reading") or case.get("reading") or "",
        receipt.get("device_id") or (case.get("old_device") or {}).get("device_id") or "DEV",
    )
    credential = {
        "credential_no": credential_no,
        "title": "信号实测确认凭据",
        "handling_no": case["handling_no"],
        "receipt_id": receipt["receipt_id"],
        "device_id": receipt.get("device_id") or "",
        "device_name": receipt.get("device_name") or "",
        "reading": receipt.get("reading") or "",
        "received_at": receipt["received_at"],
        "issued_at": now_iso(),
        "issued_by": "记录员·确认回查",
        "status": "有效",
        "redeemed": [],
    }
    case["credential"] = credential
    case["phase"] = "已签发凭据"
    case["updated_at"] = now_iso()
    return credential


def recheck(tx: "Transaction", handling_no: str, *, actor: str = "记录员") -> dict[str, Any]:
    """确认回查：命中则签发/返回凭据；未命中则明确「尚未登记」。"""
    case = get_or_create_case(tx, handling_no)
    receipt = case.get("receipt")
    event: dict[str, Any] = {"at": now_iso(), "actor": actor, "handling_no": handling_no}
    if receipt:
        credential = issue_credential(case)
        event.update(
            {
                "found": True,
                "receipt_id": receipt["receipt_id"],
                "received_at": receipt["received_at"],
                "device_id": receipt.get("device_id"),
                "device_name": receipt.get("device_name"),
                "reading": receipt.get("reading"),
                "credential_no": credential["credential_no"],
            }
        )
        case["rechecks"].append(event)
        _stamp_signal_rows(
            tx, handling_no,
            回查状态="已收下实测",
            接收时间=receipt["received_at"],
            凭据号=credential["credential_no"],
            检测设备=receipt.get("device_name") or "",
            设备编号=receipt.get("device_id") or "",
        )
        message = (
            f"确认回查命中：按原测试号 {handling_no} 核对到已收下的实测 "
            f"{receipt.get('reading')}，当时接收时间 {receipt['received_at']}，"
            f"检测设备 {receipt.get('device_name') or receipt.get('device_id')}"
            f"（{receipt.get('device_id') or '未编号'}）；已发出信号实测确认凭据 "
            f"{credential['credential_no']}。重传与重试始终沿用 {handling_no} 这一个实测办理号和原接收时间。"
        )
        return {"found": True, "message": message, "event": event, "case": case}

    expected = case.get("old_device") or {}
    event.update(
        {
            "found": False,
            "received_at": None,
            "device_id": expected.get("device_id") or "",
            "device_name": expected.get("device_name") or "",
            "credential_no": None,
        }
    )
    case["rechecks"].append(event)
    case["phase"] = "找不到实测"
    case["updated_at"] = now_iso()
    _stamp_signal_rows(tx, handling_no, 回查状态="找不到实测（尚未登记）")
    message = (
        f"确认回查完成：按原测试号 {handling_no} 在系统中找不到已收下的实测读数，"
        f"本笔状态为「尚未登记」；本次重试对应的检测设备为 "
        f"{expected.get('device_name') or expected.get('device_id') or '未登记设备'}。"
        "现场可据此判断写入前断网导致读数未达，旧机暂未拆开时可在原机补测后再次回查。"
    )
    return {"found": False, "message": message, "event": event, "case": case}


# ---------------------------------------------------------------------------
# 拆检单与台架送检资格
# ---------------------------------------------------------------------------

def _linked_comm_rows(tx: "Transaction", handling_no: str, device_id: str) -> list[dict[str, Any]]:
    result = []
    for row in tx.rows(COMM_MODULE):
        linked = str(row.get("关联办理号") or "").strip()
        if handling_no and linked == handling_no:
            result.append(row)
        elif device_id and str(row.get("设备编号") or "").strip().upper() == device_id.upper():
            result.append(row)
    return result


def create_dismantle(
    tx: "Transaction",
    *,
    handling_no: str | None = None,
    signal_id: int | None = None,
    comm_id: int | None = None,
    values: dict[str, Any] | None = None,
    actor: str = "交接人",
) -> tuple[dict[str, Any], str, bool]:
    """从旧设备待办发出一笔拆检。重复发起收敛到同一拆检单。"""
    values = dict(values or {})
    signal_row = tx.find(SIGNAL_MODULE, signal_id) if signal_id is not None else None
    comm_row = tx.find(COMM_MODULE, comm_id) if comm_id is not None else None

    handling = (
        handling_no
        or handling_of_row(signal_row)
        or str(values.get("关联办理号") or "").strip()
        or handling_of_row(comm_row)
    ).strip()
    case = find_case(tx, handling) if handling else None
    if case is None and handling:
        case = get_or_create_case(tx, handling, signal_row=signal_row)

    device_id = str(
        values.get("设备编号")
        or (signal_row or {}).get("设备编号")
        or (comm_row or {}).get("设备编号")
        or (case or {}).get("old_device", {}).get("device_id")
        or ""
    ).strip()
    device_name = str(
        values.get("检测设备")
        or (signal_row or {}).get("检测设备")
        or (comm_row or {}).get("通信设备")
        or (case or {}).get("old_device", {}).get("device_name")
        or ""
    ).strip()
    beacon = str(
        values.get("设备位号")
        or (signal_row or {}).get("设备位号")
        or (case or {}).get("beacon")
        or ""
    ).strip()
    reading = str(
        values.get("备查读数")
        or (signal_row or {}).get("信号强度")
        or (case or {}).get("reading")
        or ""
    ).strip()

    existing = next(
        (
            row
            for row in tx.rows(DISMANTLE_MODULE)
            if str(row.get("关联办理号") or "") == handling
            and str(row.get("设备编号") or "").strip().upper() == device_id.upper()
            and row.get("status") != "已撤回"
        ),
        None,
    )
    if existing is not None:
        if comm_row is not None:
            comm_row["关联拆检编号"] = existing.get("拆检编号", "")
        if case is not None and existing["id"] not in case["links"]["dismantle_ids"]:
            case["links"]["dismantle_ids"].append(existing["id"])
        return existing, (
            f"拆检单 {existing.get('拆检编号')} 已存在（{handling} / {device_name or device_id}），"
            "本次发起沿用原拆检单，不重复建单。"
        ), False

    rows = tx.rows(DISMANTLE_MODULE)
    entry_id = next_id(rows)
    code = f"CJ-{handling or 'DEV'}-{entry_id:02d}"
    source_parts = []
    if signal_row is not None or handling:
        source_parts.append(f"信号测试 {handling or signal_row and signal_row.get('登记编号')} 旧设备待办")
    if comm_row is not None:
        source_parts.append(f"通信检查 {comm_row.get('登记编号')} 通信待办")
    source = "、".join(source_parts) or "旧设备待办"

    row = {
        "id": entry_id,
        "拆检编号": code,
        "关联办理号": handling,
        "设备位号": beacon,
        "设备编号": device_id,
        "检测设备": device_name,
        "拆检阶段": STAGE_PREP,
        "申请性质": "拆检准备申请（仅收下申请，不代表已具备实际送检资格）",
        "发起来源": source,
        "发起时间": now_iso(),
        "发起人": actor,
        "退役交接状态": "未签收",
        "退役交接签收人": "",
        "退役交接时间": "",
        "台架送检状态": "未提交",
        "台架送检时间": "",
        "台架班": "",
        "台架送检说明": "台架班只提交送检申请，不指定是先拆还是等确认",
        "送检资格": QUALIFICATION_NO,
        "备查读数": reading,
        "备查凭据号": "",
        "原接收时间": "",
        "备查检测设备": "",
        "是否已拆开": False,
        "拆开时间": "",
        "负责人": str(values.get("负责人") or "交接人").strip(),
        "附注": str(values.get("附注") or "").strip(),
        "status": "待确认",
        "pending": True,
        "abnormal": False,
    }
    # 允许调用方补充其它已登记字段。
    for key, value in values.items():
        if key not in row and value is not None:
            row[key] = value
    rows.append(row)

    if case is not None:
        case["links"]["dismantle_ids"].append(entry_id)
        case["updated_at"] = now_iso()
    for linked_comm in _linked_comm_rows(tx, handling, device_id):
        linked_comm["关联拆检编号"] = code
        if case is not None and linked_comm.get("id") not in case["links"]["comm_ids"]:
            case["links"]["comm_ids"].append(linked_comm["id"])

    message = (
        f"已从{source}发出拆检一笔：{code}（{device_name or device_id}，办理号 {handling or '—'}，"
        f"备查读数 {reading or '—'}）。当前阶段为「{STAGE_PREP}」——仅表示拆检准备申请已收下；"
        "是否已具备实际送检资格，须经退役交接签收与原实测回查核对，不能凭这项准备关掉新 C8。"
    )
    return row, message, True


def sign_retirement(tx: "Transaction", dismantle_id: int, payload: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
    payload = payload or {}
    row = tx.find(DISMANTLE_MODULE, dismantle_id)
    if row is None:
        raise WorkflowFailure(f"拆检单 {dismantle_id} 不存在或已归档")
    if is_retirement_signed(row):
        return row, f"拆检单 {row.get('拆检编号')} 的旧机退役交接已由机务独立签收，沿用原签收记录。"
    signer = str(payload.get("signer") or payload.get("actor") or "机务·签收人").strip()
    row["退役交接状态"] = RETIREMENT_SIGNED
    row["退役交接签收人"] = signer
    row["退役交接时间"] = payload.get("signed_at") or now_iso()
    row["pending"] = True
    return row, (
        f"机务已独立签收 {row.get('检测设备') or row.get('设备编号')} 的旧机退役交接"
        f"（签收人 {signer}，时间 {row['退役交接时间']}）。"
        "退役交接只证明旧机有权送检，不能证明 45dB 已收下，也不能替换设备后的新 C8 消项。"
    )


def submit_bench(tx: "Transaction", dismantle_id: int, payload: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
    payload = payload or {}
    row = tx.find(DISMANTLE_MODULE, dismantle_id)
    if row is None:
        raise WorkflowFailure(f"拆检单 {dismantle_id} 不存在或已归档")
    if row.get("是否已拆开"):
        raise WorkflowFailure("旧机已拆开，不能再按原机现场实测路径办理台架送检")
    team = str(payload.get("team") or payload.get("actor") or "台架班").strip()
    row["台架送检状态"] = "台架班已提交实际送检申请"
    row["台架送检时间"] = now_iso()
    row["台架班"] = team
    row["台架送检说明"] = "台架班只提交送检申请，不指定是先拆还是等确认"
    row["pending"] = True
    return row, (
        f"台架班（{team}）已就 {row.get('拆检编号')} 提交实际送检申请；申请本身不指定先拆还是等确认。"
        "能否进台架仍须核对退役交接资格与 S19 原实测/凭据。"
    )


def bench_check(tx: "Transaction", dismantle_id: int) -> tuple[dict[str, Any], str, dict[str, Any]]:
    row = tx.find(DISMANTLE_MODULE, dismantle_id)
    if row is None:
        raise WorkflowFailure(f"拆检单 {dismantle_id} 不存在或已归档")
    handling = str(row.get("关联办理号") or "").strip()
    case = find_case(tx, handling) if handling else None
    receipt = (case or {}).get("receipt")
    credential = (case or {}).get("credential")

    retirement_ok = is_retirement_signed(row)
    device_ok = bool(
        receipt
        and devices_match(
            receipt.get("device_id"),
            receipt.get("device_name"),
            row.get("设备编号"),
            row.get("检测设备"),
        )
    )
    measurement_ok = bool(receipt and credential and credential.get("status") == "有效" and device_ok)
    eligible = bool(retirement_ok and measurement_ok)

    conditions = {
        "retirement_signed": retirement_ok,
        "retirement_proves": "旧机有权送检（不证明 45dB 已收、不替新 C8 消项）",
        "measurement_found": bool(receipt),
        "credential_valid": bool(credential and credential.get("status") == "有效"),
        "device_matches": device_ok,
        "same_handling_no": handling,
        "original_received_at": (receipt or {}).get("received_at"),
        "receipt_device": (receipt or {}).get("device_name") or (receipt or {}).get("device_id"),
        "credential_no": (credential or {}).get("credential_no"),
    }

    if eligible:
        row["送检资格"] = QUALIFICATION_YES
        row["拆检阶段"] = STAGE_QUALIFIED
        row["备查凭据号"] = credential["credential_no"]
        row["原接收时间"] = receipt["received_at"]
        row["备查检测设备"] = receipt.get("device_name") or receipt.get("device_id") or ""
        row["备查读数"] = receipt.get("reading") or row.get("备查读数") or ""
        row["status"] = "已受理"
        row["pending"] = True
        message = (
            f"核对通过：{row.get('检测设备') or row.get('设备编号')} 退役交接已签收（有权送检），"
            f"且 {handling} 真正使用的原实测 {receipt.get('reading')} 已于 {receipt['received_at']} "
            f"由 {receipt.get('device_name') or receipt.get('device_id')} 收下，"
            f"凭据 {credential['credential_no']} 可作为现场备查；该拆检能接着办理进台架。"
            "此资格仅对这台旧机有效，不能用于换设备后的新 C8。"
        )
    else:
        row["送检资格"] = QUALIFICATION_NO
        if row.get("拆检阶段") == STAGE_QUALIFIED:
            row["拆检阶段"] = STAGE_PREP
        missing = []
        if not retirement_ok:
            missing.append("机务尚未签收旧机退役交接")
        if not receipt:
            missing.append(f"{handling} 还找不到已收下实测（回查未命中）")
        elif not device_ok:
            missing.append("实测检测设备与拆检旧机不一致")
        if receipt and not credential:
            missing.append("实测凭据尚未签发")
        reason = "；".join(missing) or "条件不足"
        message = (
            f"核对不通过：{reason}。拆检单 {row.get('拆检编号')} 只能停留在「{STAGE_PREP}」，"
            "不能凭准备申请或未命中的 45dB 接着进台架；若旧机暂未拆开，可在原机补测后重新回查核对。"
        )
    return row, message, {"eligible": eligible, "conditions": conditions}


def disassemble(tx: "Transaction", dismantle_id: int, payload: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
    payload = payload or {}
    row = tx.find(DISMANTLE_MODULE, dismantle_id)
    if row is None:
        raise WorkflowFailure(f"拆检单 {dismantle_id} 不存在或已归档")
    if row.get("是否已拆开"):
        return row, f"拆检单 {row.get('拆检编号')} 的旧机已登记拆开，不重复操作。"
    row["是否已拆开"] = True
    row["拆开时间"] = payload.get("at") or now_iso()
    row["拆检阶段"] = STAGE_DISASSEMBLED
    row["status"] = "已确认"
    row["pending"] = False
    return row, (
        f"拆检单 {row.get('拆检编号')} 已登记旧机拆开（{row['拆开时间']}）。"
        "旧机拆开后不能再补做这次现场实测；此前回查到的原实测、原接收时间与凭据仍保留备查。"
    )


def retest_on_original(
    tx: "Transaction",
    dismantle_id: int,
    payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    payload = payload or {}
    row = tx.find(DISMANTLE_MODULE, dismantle_id)
    if row is None:
        raise WorkflowFailure(f"拆检单 {dismantle_id} 不存在或已归档")
    if row.get("是否已拆开"):
        raise WorkflowFailure("旧机拆开后不能再补做这次现场实测；请改走拆检结论或新设备补测")
    handling = str(row.get("关联办理号") or "").strip()
    if not handling:
        raise WorkflowFailure("拆检单缺少关联办理号，无法在原机补测")
    receive_payload = {
        "reading": payload.get("reading") or row.get("备查读数") or "45dB",
        "device_id": row.get("设备编号"),
        "device_name": row.get("检测设备"),
        "is_retest": True,
        "source": "旧机原机补测",
        "request_id": payload.get("request_id"),
    }
    receipt, _case, created = receive_confirmation(tx, handling, receive_payload)
    result = recheck(tx, handling, actor=payload.get("actor") or "记录员")
    row["原接收时间"] = receipt["received_at"]
    row["备查读数"] = receipt.get("reading")
    row["备查检测设备"] = receipt.get("device_name") or ""
    row["拆检阶段"] = "原机补测已收下实测，可重新核对进台架资格"
    return row, f"原机补测完成：{result['message']}"


# ---------------------------------------------------------------------------
# 通信检查：凭据销项 / 安排再测，结果回写通信待办
# ---------------------------------------------------------------------------

def _find_credential(tx: "Transaction", credential_no: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    for case in tx.rows(CASES_MODULE):
        cred = case.get("credential")
        if cred and cred.get("credential_no") == credential_no:
            return case, cred
    return None


def redeem_by_credential(
    tx: "Transaction",
    comm_id: int,
    credential_no: str | None = None,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    comm = tx.find(COMM_MODULE, comm_id)
    if comm is None:
        raise WorkflowFailure(f"通信检查记录 {comm_id} 不存在或已归档")

    # 已销项记录的处置结果不得被后续（尤其新设备）检查替换。
    if comm.get("处置结果") == "凭据销项" and comm.get("凭据号"):
        return comm, (
            f"通信记录 {comm.get('登记编号')} 已凭凭据 {comm.get('凭据号')} 销项，"
            "原处置结果、原接收时间保持不变，不会被新设备的检查替换。"
        ), {"idempotent": True, "credential_no": comm.get("凭据号")}

    explicit_no = (credential_no or "").strip()
    case: dict[str, Any] | None = None
    cred: dict[str, Any] | None = None
    if explicit_no:
        found = _find_credential(tx, explicit_no)
        if found is None:
            raise WorkflowFailure(f"信号实测确认凭据 {explicit_no} 不存在或尚未签发，请先在信号测试执行确认回查")
        case, cred = found
    else:
        handling = str(comm.get("关联办理号") or handling_of_row(comm)).strip()
        case = find_case(tx, handling) if handling else None
        cred = (case or {}).get("credential")
        if not cred:
            raise WorkflowFailure(
                f"通信记录 {comm.get('登记编号')} 关联办理号 {handling or '—'} 尚无已签发的信号实测确认凭据；"
                "请先由记录员按原测试号确认回查，或在销项时填写凭据号"
            )

    assert cred is not None
    if not devices_match(
        cred.get("device_id"),
        cred.get("device_name"),
        comm.get("设备编号"),
        comm.get("通信设备"),
    ):
        raise WorkflowFailure(
            f"设备不一致，拒绝凭据销项：凭据 {cred['credential_no']} 属于 "
            f"{cred.get('device_name') or cred.get('device_id')}（{cred.get('device_id') or '无编号'}）"
            f"的 {cred.get('reading')} 实测、原接收时间 {cred.get('received_at')}；"
            f"而本通信记录 {comm.get('登记编号')} 的设备是 "
            f"{comm.get('通信设备')}（{comm.get('设备编号') or '未登记设备编号'}）。"
            "旧设备的读数不能替新设备通过检查；当前 C8 仍须使用新设备自己的测量与凭据。"
        )

    closed_at = now_iso()
    summary = (
        f"凭信号实测确认凭据 {cred['credential_no']} 消项：实测读数 {cred.get('reading')}，"
        f"原接收时间 {cred.get('received_at')}，检测设备 {cred.get('device_name') or cred.get('device_id')}"
        f"（{cred.get('device_id') or '无编号'}），原测试/办理号 {cred.get('handling_no')}。"
        "旧设备读数仅对同一台旧机有效。"
    )
    comm.update(
        {
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "处置结果": "凭据销项",
            "凭据号": cred["credential_no"],
            "确认结果": summary,
            "销项时间": closed_at,
            "接收时间": cred.get("received_at") or comm.get("接收时间") or "",
            "凭据检测设备": cred.get("device_name") or cred.get("device_id") or "",
        }
    )
    cred.setdefault("redeemed", []).append(
        {"comm_id": comm["id"], "comm_no": comm.get("登记编号"), "at": closed_at}
    )
    if case is not None and comm["id"] not in case["links"]["comm_ids"]:
        case["links"]["comm_ids"].append(comm["id"])
        case["updated_at"] = closed_at
    return comm, (
        f"通信检查记录 {comm.get('登记编号')} 已用信号实测确认凭据 {cred['credential_no']} 办理消项；"
        "确认结果已回写通信待办（处置结果=凭据销项，保留原接收时间与检测设备）。"
    ), {"idempotent": False, "credential_no": cred["credential_no"], "closed_at": closed_at}


def arrange_retest(
    tx: "Transaction", comm_id: int, reason: str | None = None
) -> tuple[dict[str, Any], str]:
    comm = tx.find(COMM_MODULE, comm_id)
    if comm is None:
        raise WorkflowFailure(f"通信检查记录 {comm_id} 不存在或已归档")
    if comm.get("处置结果") == "凭据销项":
        raise WorkflowFailure(
            f"通信记录 {comm.get('登记编号')} 已凭凭据 {comm.get('凭据号')} 销项，"
            "处置结果不能被安排再测覆盖；如需复查请另开通信记录"
        )
    at = now_iso()
    reason_text = (reason or "").strip() or "凭据缺失、设备不一致或回查未命中实测，须由当前设备重新实测"
    comm.update(
        {
            "status": "待确认",
            "pending": True,
            "abnormal": True,
            "处置结果": "安排再测",
            "确认结果": f"通信检查安排再测（{at}）：{reason_text}；须由本记录登记的当前设备重新实测，"
            "并经确认回查取得与设备一致的信号实测确认凭据后再销项。",
            "再测时间": at,
        }
    )
    return comm, f"通信记录 {comm.get('登记编号')} 已安排再测并回写通信待办：{reason_text}"


# ---------------------------------------------------------------------------
# 场景复位（供验收脚本在同一库内重复演练两条链路）
# ---------------------------------------------------------------------------

def reset_scenario(tx: "Transaction") -> dict[str, Any]:
    tx.rows(CASES_MODULE)[:] = deepcopy(SEED_ROWS.get(CASES_MODULE, []))
    tx.rows(DISMANTLE_MODULE)[:] = deepcopy(SEED_ROWS.get(DISMANTLE_MODULE, []))
    seed_ids = {
        SIGNAL_MODULE: {4, 5},
        COMM_MODULE: {4, 5},
    }
    for module, ids in seed_ids.items():
        rows = tx.rows(module)
        seed_by_id = {r["id"]: deepcopy(r) for r in SEED_ROWS[module] if r.get("id") in ids}
        for index, row in enumerate(rows):
            if row.get("id") in seed_by_id:
                rows[index] = seed_by_id[row["id"]]
    return {"reset": True, "cases": len(tx.rows(CASES_MODULE)), "dismantle": 0}

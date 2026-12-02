#!/usr/bin/env python3
"""S19 工作流端到端验收演练（标准库 urllib + 子进程 uvicorn）。

分别用两个全新 sqlite 库演练：
- A 写入前断网：S19 始终查不到实测 -> 拆检只能停在准备申请；原机补测后才放行。
- B 收下读数后应答丢失：重传幂等保留原接收时间 -> 凭据 -> 旧机销项成功；
  旧凭据不能替新 C8 销项；新 C8 须有自己的测量；重启后状态与原接收时间保留。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path("/workspace/backend")
PY = str(BACKEND / ".venv" / "bin" / "python")
UVICORN = str(BACKEND / ".venv" / "bin" / "uvicorn")

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    if condition:
        print(f"  PASS  {name}")
    else:
        FAILURES.append(f"{name} :: {detail}")
        print(f"  FAIL  {name} :: {detail}")


def http(method: str, path: str, body=None, port: int = 8011):
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def start_server(db: Path, port: int, fresh: bool = True) -> subprocess.Popen:
    if fresh:
        db.unlink(missing_ok=True)
    env = dict(os.environ)
    env["WORKBENCH_DB"] = str(db)
    env["PYTHONPATH"] = str(BACKEND)
    proc = subprocess.Popen(
        [UVICORN, "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 40
    while time.time() < deadline:
        try:
            status, payload = http("GET", "/api/health", port=port)
            if status == 200 and payload.get("ok"):
                return proc
        except Exception:
            pass
        if proc.poll() is not None:
            out = proc.stdout.read().decode() if proc.stdout else ""
            raise RuntimeError(f"server exited early:\n{out[-3000:]}")
        time.sleep(0.5)
    proc.kill()
    raise RuntimeError("server did not become healthy")


def stop_server(proc: subprocess.Popen) -> None:
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def action(port: int, module: str, entry_id: int, act: str, remark: str | None = None):
    body = {"action": act}
    if remark is not None:
        body["remark"] = remark
    return http("POST", f"/api/{module}/{entry_id}/actions", body, port=port)


# ---------------------------------------------------------------------------
# 路径 A：写入前断网（读数从未到达服务器）
# ---------------------------------------------------------------------------

def path_a(port: int) -> None:
    print("\n=== 路径 A：写入前断网（S19 找不到实测）===")
    st, health = http("GET", "/api/health", port=port)
    check("A health", st == 200 and health["ok"], str(health))

    st, case_resp = http("GET", "/api/workflow/cases/S19", port=port)
    c = case_resp["case"]
    check("A 基线 S19 案例存在", c is not None and c["handling_no"] == "S19")
    check("A 基线无回执", c["receipt"] is None and c["credential"] is None)
    check("A 两次确认请求在案", len(c["requests"]) == 2, str(c.get("requests")))
    check("A 第一次回包迟到", c["requests"][0]["response_state"] == "回包迟到")
    check("A 第二次为 45dB 重传", c["requests"][1]["reading"] == "45dB" and "重传" in c["requests"][1]["note"])

    # 1) 先从旧设备待办（信号 S19 行）发一笔拆检
    st, r = action(port, "signal", 4, "发起拆检")
    check("A 发起拆检 ok", r.get("ok") is True, r.get("message", ""))
    check("A 拆检阶段=准备申请已收下", "准备申请已收下" in r["message"], r.get("message", ""))

    st, dl = http("GET", "/api/dismantle?size=200", port=port)
    items = dl["items"]
    check("A 拆检单共 1 笔", len(items) == 1, str(len(items)))
    d = items[0]
    did = d["id"]
    check("A 拆检编号 CJ-S19-01", d["拆检编号"] == "CJ-S19-01", d.get("拆检编号"))
    check("A 关联 S19/旧机", d["关联办理号"] == "S19" and d["设备编号"] == "DEV-C8-OLD")
    check("A 初始资格=不具备", "不具备" in d["送检资格"], d.get("送检资格"))
    check("A 备查读数 45dB", d["备查读数"] == "45dB")
    check("A 退役交接未签收", d["退役交接状态"] == "未签收")

    # 从通信待办再发起 -> 幂等收敛到同一拆检单
    st, r = action(port, "commcheck", 4, "发起拆检")
    check("A 通信待办发起拆检幂等", r.get("ok") and "已存在" in r.get("message", ""), r.get("message", ""))
    st, dl = http("GET", "/api/dismantle?size=200", port=port)
    check("A 拆检仍只有 1 笔", dl["total"] == 1, str(dl["total"]))

    # 2) 机务独立签收退役交接
    st, r = action(port, "dismantle", did, "签收退役交接", "机务·周")
    check("A 机务签收 ok", r.get("ok") is True, r.get("message", ""))
    st, d = http("GET", f"/api/dismantle/{did}", port=port)
    check("A 退役交接=机务已独立签收", d["退役交接状态"] == "机务已独立签收", d.get("退役交接状态"))
    check("A 签收人记录", "周" in d["退役交接签收人"])

    # 3) 台架班提交实际送检申请（不指定先拆/等确认）
    st, r = action(port, "dismantle", did, "提交台架送检", "台架班·吴")
    check("A 台架送检提交 ok", r.get("ok") is True, r.get("message", ""))
    st, d = http("GET", f"/api/dismantle/{did}", port=port)
    check("A 台架申请已提交", "已提交实际送检申请" in d["台架送检状态"], d.get("台架送检状态"))
    check("A 不指定先拆还是等确认", "不指定" in d["台架送检说明"])

    # 4) 记录员同时回查原 S19 -> 找不到实测
    st, r = action(port, "signal", 4, "确认回查")
    check("A 确认回查动作 ok", r.get("ok") is True, r.get("message", ""))
    check("A 回查结论=找不到/尚未登记", ("找不到" in r["message"] and "尚未登记" in r["message"]), r["message"])
    check("A 信号行回查状态", r["entry"]["回查状态"] == "找不到实测（尚未登记）", r["entry"].get("回查状态"))
    st, rc = http("POST", "/api/workflow/cases/S19/recheck", {"actor": "记录员·林"}, port=port)
    check("A 专用回查 found=False", rc.get("found") is False, str(rc)[:300])
    last = rc["case"]["rechecks"][-1]
    check("A 回查给出重试设备", last["device_id"] == "DEV-C8-OLD" and last["received_at"] is None, str(last))

    # 5) 核对能否进台架 -> 不通过（测量缺失是唯一缺口，退役已签）
    st, r = action(port, "dismantle", did, "核对进台架")
    meta = r["entry"]["bench_check"]
    check("A 进台架核对不通过", meta["eligible"] is False)
    check("A 退役条件已满足", meta["conditions"]["retirement_signed"] is True)
    check("A 测量条件不满足", meta["conditions"]["measurement_found"] is False)
    check("A 原因指向找不到实测", "还找不到已收下实测" in r["message"], r["message"])
    check("A 不再误报退役未签", "机务尚未签收" not in r["message"], r["message"])
    st, d = http("GET", f"/api/dismantle/{did}", port=port)
    check("A 阶段停在准备申请", d["拆检阶段"] == "准备申请已收下", d["拆检阶段"])
    check("A 无凭据/原接收时间", not d["备查凭据号"] and not d["原接收时间"])

    # 6) 通信销项在无凭据时被拒；凭据尚未签发时显式凭据号也应被拒
    st, r = action(port, "commcheck", 4, "凭据销项")
    check("A 旧通信记录无凭据销项被拒", r.get("ok") is False and "尚无已签发" in r["message"], r.get("message"))
    st, r = http("POST", "/api/workflow/commcheck/5/redeem",
                 {"credential_no": "QZ-XH-S19-DEV-C8-OLD-45DB"}, port=port)
    check("A 凭据未签发时销新C8被拒", r.get("ok") is False and "不存在或尚未签发" in r["message"], r.get("message"))
    st, c5 = http("GET", "/api/commcheck/5", port=port)
    check("A 新 C8 通信记录仍待办", c5["status"] == "待确认" and not c5.get("处置结果"))

    # 7) 当前 C8 新设备仍需自己的测量
    st, s5 = http("GET", "/api/signal/5", port=port)
    check("A 新 C8 任务在案且设备为 NEW", s5["设备编号"] == "DEV-C8-NEW" and s5["办理号"] == "S20")
    st, r = action(port, "signal", 5, "确认回查")
    check("A 新 C8 回查同样无实测", r.get("ok") and "找不到" in r["message"], r.get("message"))

    # 8) 分支：旧机暂未拆开 -> 原机补测成功 -> 再核对可进台架
    st, r = action(port, "dismantle", did, "原机补测")
    check("A 原机补测 ok", r.get("ok") is True, r.get("message", ""))
    st, c = http("GET", "/api/workflow/cases/S19", port=port)
    rec = c["case"]["receipt"]
    check("A 补测生成回执(kind=原机补测)", rec is not None and rec.get("kind") == "原机补测")
    t_retest = rec["received_at"]
    check("A 补测回执设备为旧机", rec["device_id"] == "DEV-C8-OLD")
    cred_no = c["case"]["credential"]["credential_no"]
    check("A 补测后签发凭据", cred_no == "QZ-XH-S19-DEV-C8-OLD-45DB", cred_no)
    st, r = action(port, "dismantle", did, "核对进台架")
    check("A 补测后进台架核对通过", r["entry"]["bench_check"]["eligible"] is True, r["message"][:200])
    st, d = http("GET", f"/api/dismantle/{did}", port=port)
    check("A 资格升级为已具备", "已具备实际送检资格" in d["送检资格"])
    check("A 拆检保留补测接收时间", d["原接收时间"] == t_retest and d["备查凭据号"] == cred_no)

    # 凭据已签发后，旧机凭据仍不能替新 C8 通信记录销项
    st, r = http("POST", "/api/workflow/commcheck/5/redeem", {"credential_no": cred_no}, port=port)
    check("A 旧凭据销新 C8 设备不一致被拒", r.get("ok") is False and "设备不一致" in r["message"], r.get("message"))
    st, c5 = http("GET", "/api/commcheck/5", port=port)
    check("A 新 C8 记录仍未被旧凭据处置", c5["status"] == "待确认" and not c5.get("处置结果"))

    # 9) 拆开后不能再补测
    st, r = action(port, "dismantle", did, "完成拆检")
    check("A 登记拆开 ok", r.get("ok") is True)
    st, r = action(port, "dismantle", did, "原机补测")
    check("A 拆开后原机补测被拒", r.get("ok") is False and "拆开后不能再补做" in r["message"], r.get("message"))


# ---------------------------------------------------------------------------
# 路径 B：收下读数后应答丢失（重传幂等 + 凭据销项 + 设备隔离 + 持久化）
# ---------------------------------------------------------------------------

def path_b(port: int) -> None:
    print("\n=== 路径 B：收下读数后应答丢失（重传/凭据/销项）===")

    # 1) 先从旧设备待办发拆检（顺序要求）
    st, r = action(port, "signal", 4, "发起拆检")
    check("B 第一步发起拆检", r.get("ok") is True, r.get("message", ""))
    st, dl = http("GET", "/api/dismantle?size=200", port=port)
    did = dl["items"][0]["id"]
    check("B 拆检单阶段=准备申请", dl["items"][0]["拆检阶段"] == "准备申请已收下")

    # 2) 首次确认写入已在服务器收下（回包迟到/丢失），给出当时接收时间与设备
    t1 = "2026-11-28T09:12:06+08:00"
    st, r1 = http("POST", "/api/workflow/cases/S19/receive", {
        "request_id": "S19-REQ-01", "device_id": "DEV-C8-OLD",
        "device_name": "C8旧通信机（退役交接中）", "reading": "45dB",
        "received_at": t1, "source": "现场实测确认",
    }, port=port)
    check("B 首次收下 created=True", r1.get("created") is True, str(r1)[:300])
    check("B 原接收时间=T1", r1["receipt"]["received_at"] == t1, r1["receipt"].get("received_at"))
    receipt_id = r1["receipt"]["receipt_id"]

    # 3) 同一旧机 45dB 重传（REQ-02）-> 幂等，原回执/原时间不变
    st, r2 = http("POST", "/api/workflow/cases/S19/receive", {
        "request_id": "S19-REQ-02", "device_id": "DEV-C8-OLD",
        "device_name": "C8旧通信机（退役交接中）", "reading": "45dB",
        "source": "重传确认",
    }, port=port)
    check("B 重传 created=False", r2.get("created") is False, str(r2)[:300])
    check("B 重传沿用原回执号", r2["receipt"]["receipt_id"] == receipt_id)
    check("B 重传保留原接收时间", r2["receipt"]["received_at"] == t1)
    check("B 重传计数=1", r2["receipt"]["retransmit_count"] == 1)

    # 通用动作再重传一次，仍然幂等
    st, r3 = action(port, "signal", 4, "接收实测确认")
    check("B 通用重传动作幂等", r3.get("ok") and "沿用原回执" in r3["message"], r3.get("message", ""))

    st, c = http("GET", "/api/workflow/cases/S19", port=port)
    check("B 只有一笔回执/一个办理号", c["case"]["receipt"]["receipt_id"] == receipt_id)
    check("B 两次请求事件未重复", len([q for q in c["case"]["requests"] if q["request_id"] in ("S19-REQ-01", "S19-REQ-02")]) == 2)

    # 4) 记录员确认回查 -> 签发凭据（重复回查凭据号不变）
    st, r = action(port, "signal", 4, "确认回查")
    check("B 回查命中 ok", r.get("ok") is True and "命中" in r["message"], r.get("message", ""))
    cred_no = "QZ-XH-S19-DEV-C8-OLD-45DB"
    check("B 签发确定性凭据号", r["entry"]["凭据号"] == cred_no, r["entry"].get("凭据号"))
    check("B 信号行保留原接收时间", r["entry"]["接收时间"] == t1)
    st, rc2 = http("POST", "/api/workflow/cases/S19/recheck", {"actor": "记录员·林"}, port=port)
    check("B 专用回查 found=True", rc2.get("found") is True)
    check("B 凭据号稳定", rc2["case"]["credential"]["credential_no"] == cred_no)
    check("B 凭据内原接收时间=T1", rc2["case"]["credential"]["received_at"] == t1)
    last_recheck = rc2["case"]["rechecks"][-1]
    check("B 回查事件含设备", last_recheck["device_id"] == "DEV-C8-OLD" and last_recheck["found"] is True)

    # 5) 机务签收 + 台架提交 + 进台架核对通过（拆检能接着做）
    action(port, "dismantle", did, "签收退役交接", "机务·周")
    action(port, "dismantle", did, "提交台架送检", "台架班·吴")
    st, r = action(port, "dismantle", did, "核对进台架")
    meta = r["entry"]["bench_check"]
    check("B 进台架核对通过", meta["eligible"] is True, r["message"][:300])
    check("B 条件全满足", all(meta["conditions"][k] for k in
          ("retirement_signed", "measurement_found", "credential_valid", "device_matches")))
    st, d = http("GET", f"/api/dismantle/{did}", port=port)
    check("B 拆检阶段升级", "已具备实际送检资格" in d["拆检阶段"], d["拆检阶段"])
    check("B 拆检与原实测一致(凭据/时间/读数)",
          d["备查凭据号"] == cred_no and d["原接收时间"] == t1 and d["备查读数"] == "45dB",
          json.dumps({k: d.get(k) for k in ("备查凭据号", "原接收时间", "备查读数")}, ensure_ascii=False))

    # 6) 通信检查凭凭据为【旧机原通信记录 COMM-S19】销项（显式凭据号走 remark）
    st, r = action(port, "commcheck", 4, "凭据销项", cred_no)
    check("B 旧通信记录凭据销项 ok", r.get("ok") is True, r.get("message", ""))
    check("B 通信状态=已确认", r["entry"]["status"] == "已确认", r["entry"].get("status"))
    check("B 处置结果=凭据销项", r["entry"]["处置结果"] == "凭据销项")
    check("B 回写凭据号/原时间", r["entry"]["凭据号"] == cred_no and r["entry"]["接收时间"] == t1)
    check("B 确认结果含读数时间设备",
          "45dB" in r["entry"]["确认结果"] and t1 in r["entry"]["确认结果"] and "DEV-C8-OLD" in r["entry"]["确认结果"])
    closed_at = r["entry"]["销项时间"]
    check("B 有销项时间", bool(closed_at))

    # 重复销项幂等且不覆盖
    st, r = action(port, "commcheck", 4, "凭据销项")
    check("B 重复销项幂等保持", r.get("ok") and "保持不变" in r["message"], r.get("message", ""))

    # 7) 旧凭据销【新 C8 通信记录 COMM-C8-NEW】-> 设备不一致拒绝
    st, r = action(port, "commcheck", 5, "凭据销项", cred_no)
    check("B 旧凭据销新C8被拒(动作)", r.get("ok") is False and "设备不一致" in r["message"], r.get("message"))
    st, r = http("POST", "/api/workflow/commcheck/5/redeem", {"credential_no": cred_no}, port=port)
    check("B 旧凭据销新C8被拒(专用)", r.get("ok") is False and "不能替新设备" in r["message"], r.get("message"))
    st, c5 = http("GET", "/api/commcheck/5", port=port)
    check("B 新 C8 通信记录未被旧凭据处置", c5["status"] == "待确认" and not c5.get("处置结果"))

    # 已销项记录拒绝被安排再测覆盖
    st, r = action(port, "commcheck", 4, "安排再测", "想覆盖")
    check("B 已销项拒绝再测覆盖", r.get("ok") is False and "不能被安排再测覆盖" in r["message"], r.get("message"))

    # 8) 新 C8 办理自己的新一轮实测（S20 / DEV-C8-NEW / 46dB）并销项
    t2 = "2026-11-28T10:20:11+08:00"
    st, r20 = http("POST", "/api/workflow/cases/S20/receive", {
        "device_id": "DEV-C8-NEW", "device_name": "C8新通信机",
        "reading": "46dB", "received_at": t2,
    }, port=port)
    check("B 新 C8 实测收下", r20.get("ok") and r20["receipt"]["device_id"] == "DEV-C8-NEW", str(r20)[:200])
    st, rc20 = http("POST", "/api/workflow/cases/S20/recheck", {"actor": "记录员·林"}, port=port)
    cred20 = rc20["case"]["credential"]["credential_no"]
    check("B 新 C8 自有凭据", cred20 == "QZ-XH-S20-DEV-C8-NEW-46DB", cred20)
    st, r = action(port, "commcheck", 5, "凭据销项", cred20)
    check("B 新 C8 凭自己凭据销项", r.get("ok") is True, r.get("message", ""))
    check("B 新记录时间=T2/设备新", r["entry"]["接收时间"] == t2 and "DEV-C8-NEW" in r["entry"]["确认结果"])

    # 9) 刷新/重进：两条通信记录、拆检、原实测互不替换且一致
    st, c4 = http("GET", "/api/commcheck/4", port=port)
    st, c5b = http("GET", "/api/commcheck/5", port=port)
    st, s4 = http("GET", "/api/signal/4", port=port)
    st, d1 = http("GET", f"/api/dismantle/{did}", port=port)
    check("B 原通信记录处置仍是旧机凭据", c4["处置结果"] == "凭据销项" and c4["凭据号"] == cred_no and c4["接收时间"] == t1)
    check("B 新 C8 记录是自己的处置", c5b["凭据号"] == cred20 and c5b["接收时间"] == t2)
    check("B 信号原实测时间保留", s4["接收时间"] == t1 and s4["凭据号"] == cred_no and s4["信号强度"] == "45dB")
    check("B 拆检与原实测显示一致", d1["原接收时间"] == t1 and d1["备查凭据号"] == cred_no)
    check("B 处置结果未被新设备替换", "S19" in c4["确认结果"] and "S20" not in c4["确认结果"])

    return {"port": port, "did": did, "t1": t1, "cred": cred_no, "cred20": cred20}


def persistence_restart(info: dict) -> None:
    print("\n=== 路径 B 续：重启服务（刷新后重新进入）===")
    db, port = info["db"], info["port"]
    # 由调用方负责重启；这里只做断言的函数化封装由 main 控制进程。


def main() -> int:
    only = sys.argv[1] if len(sys.argv) > 1 else "all"
    procs: list[subprocess.Popen] = []
    try:
        if only in ("a", "all"):
            db_a = Path("/tmp/s19-verify-a.sqlite3")
            p_a = start_server(db_a, 8011)
            procs.append(p_a)
            path_a(8011)
            stop_server(p_a)
            procs.remove(p_a)

        if only in ("b", "all"):
            db_b = Path("/tmp/s19-verify-b.sqlite3")
            p_b = start_server(db_b, 8012)
            procs.append(p_b)
            info = path_b(8012)
            # 重启同一库，验证持久化与“刷新后重新进入原通信记录”
            stop_server(p_b)
            procs.remove(p_b)
            print("\n=== 路径 B 续：重启同一数据库 ===")
            p_b2 = start_server(db_b, 8012, fresh=False)
            procs.append(p_b2)
            port = 8012
            st, c = http("GET", "/api/workflow/cases/S19", port=port)
            cs = c["case"]
            check("重启后 S19 原接收时间保留", cs["receipt"]["received_at"] == info["t1"])
            check("重启后凭据保留", cs["credential"]["credential_no"] == info["cred"])
            st, d = http("GET", f"/api/dismantle/{info['did']}", port=port)
            check("重启后拆检资格保留", "已具备实际送检资格" in d["拆检阶段"] and d["原接收时间"] == info["t1"])
            st, c4 = http("GET", "/api/commcheck/4", port=port)
            check("重启后原通信销项处置保留", c4["处置结果"] == "凭据销项" and c4["凭据号"] == info["cred"])
            st, c5 = http("GET", "/api/commcheck/5", port=port)
            check("重启后新 C8 处置独立保留", c5["凭据号"] == info["cred20"])
            st, lst = http("GET", "/api/commcheck?size=200", port=port)
            rows = {r["id"]: r for r in lst["items"]}
            check("列表接口回写字段可见", rows[4]["处置结果"] == "凭据销项" and rows[5]["处置结果"] == "凭据销项")
            stop_server(p_b2)
            procs.remove(p_b2)
    finally:
        for p in procs:
            stop_server(p)

    print(f"\n共 {CHECKS} 项检查，失败 {len(FAILURES)} 项")
    if FAILURES:
        print("\n失败明细：")
        for f in FAILURES:
            print(" -", f)
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

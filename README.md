# 航标巡检调度中心

接收巡检任务请求，分配可过期的航道巡检租约并核对完成回执与设备状态上报。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台（含 S19 工作流面板）
│   ├── src/views/workflow/WorkflowPanel.vue  确认回查/凭据/销项控制台
│   ├── src/data/modules.ts              21个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/workflow.py   S19 确认回查/凭据/销项/拆检语义接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/workflow.py  S19 实测确认工作流引擎（台账/幂等/资格闸门）
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据（sqlite 持久化）
├── scripts/s19_e2e_check.py  S19 两条断网链路的端到端演练脚本
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 航标登记 | `beacon` | 航标 | 航标编号、航标类型、安装位置 |
| 航段划分 | `waterway` | 航段 | 航段名称、起点坐标、终点坐标 |
| 巡检路线 | `route` | 巡检路线 | 路线名称、包含航段、巡检周期 |
| 巡检排期 | `schedule` | 巡检排期 | 计划日期、巡检路线、船员班组 |
| 船员档案 | `crew` | 船员 | 船员姓名、技术等级、证书编号 |
| 巡检报告 | `inspection` | 巡检报告 | 报告日期、巡检路线、巡检结果 |
| 维修记录 | `maintenance` | 维修记录 | 维修日期、维修内容、更换部件 |
| 故障上报 | `fault` | 故障上报 | 故障时间、故障现象、影响范围 |
| 备件管理 | `sparepart` | 备件 | 备件名称、规格型号、现有数量 |
| 气象记录 | `weather` | 气象记录 | 记录日期、风速风向、浪高等级 |
| 船舶轨迹 | `vessel` | 船舶轨迹 | 船舶名称、轨迹时间、途经航段 |
| 航行通告 | `notice` | 航行通告 | 通告编号、发布单位、发布时间 |
| 灯光检测 | `light` | 灯光检测 | 检测日期、光强读数、闪烁频率 |
| 电源状态 | `power` | 电源状态 | 航标编号、电池电压、太阳能板功率 |
| 信号测试 | `signal` | 信号测试 | 测试时间、信号频率、信号强度（S19=45dB/旧机 DEV-C8-OLD） |
| 浮标定位 | `position` | 浮标定位 | 浮标编号、当前经度、当前纬度 |
| 塔台巡检 | `tower` | 塔台巡检 | 塔台编号、结构评估、防腐状态 |
| 电池日志 | `battery` | 电池日志 | 电池编号、安装日期、预期寿命 |
| 太阳能板 | `panel` | 太阳能板 | 板体编号、额定功率、清洁日期 |
| 通信检查 | `commcheck` | 通信检查 | 检查时间、通信设备、信号质量（凭据销项/安排再测回写） |
| 拆检管理 | `dismantle` | 拆检单 | 拆检编号、关联办理号、设备、拆检阶段、送检资格 |

## S19 信号实测确认工作流

场景基线已写入示例数据：`S19` 是 C8 旧机（`DEV-C8-OLD`）45dB 补测的**唯一实测办理号**，
同一次补测有两次确认请求（第一次回包迟到、第二次为重传）；C8 换设备后的新一轮补测为
`S20`（新设备 `DEV-C8-NEW`）。两条通信待办 `COMM-S19`（旧机）与 `COMM-C8-NEW`（新 C8）
分别绑定设备。

链路与不变量（全部由 `app/services/workflow.py` 在同一 sqlite 写事务内落库）：

1. **确认回查**：信号测试页工作流面板输入原测试号（默认 S19）点「确认回查」，
   或对信号行执行动作 `确认回查`。命中已收下实测时返回**当时接收时间 + 检测设备 + 读数**，
   并签发确定性凭据号 `QZ-XH-{办理号}-{设备编号}-{读数}`（重复回查/重传不变）；
   未命中则明确返回「尚未登记」，不签发凭据。
2. **幂等重传**：`接收实测确认` / `上报/重传实测` 与
   `POST /api/workflow/cases/{no}/receive` 按 `(办理号, 设备, 读数)` 去重，
   重传沿用原回执号与原接收时间，S19 始终只有一个实测办理号。
   原有 `确认信号` 按钮在记录携带含数字读数与设备时也会顺手登记回执。
3. **通信销项**：通信检查行动作 `凭据销项`（`remark` 可带凭据号，别名 `凭据消项/销项/消项`）
   或 `POST /api/workflow/commcheck/{id}/redeem`。销项强制校验凭据设备与通信记录设备一致：
   旧机 45dB 凭据销新 C8 记录会被拒绝；销项后状态置 `已确认`，
   `处置结果/凭据号/确认结果/销项时间/接收时间` 回写通信待办，且不可被后续再测或新设备检查覆盖。
   `安排再测` 把待办退回 `待确认` 并回写原因。
4. **拆检与台架资格分层**：从旧设备待办（信号/通信行 `发起拆检`，或
   `POST /api/workflow/cases/{no}/dismantle`）发出拆检，阶段仅为
   `准备申请已收下`。`签收退役交接`（机务独立签收，只证明有权送检）、
   `提交台架送检`（台架班只交申请，不指定先拆/等确认）之后，`核对进台架`
   只有在「退役已签收 + 同机同办理号原实测 + 有效凭据 + 设备一致」全部满足时，
   才把阶段升级为 `已具备实际送检资格` 并把 45dB 凭据登记为现场备查；
   否则停在准备申请。`完成拆检` 登记拆开后 `原机补测` 被拒；未拆开时 `原机补测`
   会在同一办理号下收下补测回执并可重新核对资格。
5. **刷新一致性**：所有状态持久化在 sqlite；刷新后重新进入原通信记录，
   通信记录、拆检单、信号行与案例台账显示同一凭据/读数/原接收时间；
   旧记录处置不会被新 C8 的检查替换。

语义接口前缀 `/api/workflow`：`GET cases`、`GET cases/{no}`、
`POST cases/{no}/recheck|receive|requests|credential|dismantle`、
`POST commcheck/{id}/redeem|retest`、
`POST dismantle/{id}/retirement-sign|bench-submit|bench-check|disassemble|retest-original`、
`POST reset`（把 S19 场景复位到初始基线）。

端到端演练：`python3 scripts/s19_e2e_check.py`（会在 8011/8012 端口自行拉起后端，
分别演练「写入前断网」与「收下后应答丢失」两条链路并重启验证持久化）。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

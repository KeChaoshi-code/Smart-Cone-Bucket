# 三角警示牌任务

本文描述现有Device Token任务接口。8082 App/主车相对路线协议另见 [业务联调](BUSINESS_INTEGRATION.md)，两类任务分别记录。

三角架App的完整接入流程、双入口配置、用户鉴权与请求响应示例见[三角架App开发接口说明](../三角架APP开发接口说明.md)。

## 数据模型与迁移

新增 `triangle_tasks`，建表迁移 `0003_triangle_tasks`，前序为 `0002_device_credentials`；另有 `0004_triangle_revision` 任务版本迁移，整个项目当前迁移头为 `0012_binding_secret`。不修改旧迁移、不重建现有六表。

字段：`id/task_code/device_id/event_id/road_scene/traffic_direction/target_distance_m/target_position/actual_position/task_status/created_at/started_at/deployed_at/return_requested_at/returned_at/completed_at/failure_reason/revision`。

- `task_code` 唯一；设备、事件外键采用 RESTRICT。
- 目标和实际位置分别为 `Geometry(POINT,4326)`，实际位置可空，分别有 GiST 索引和经纬度 CHECK。
- 计划距离 `(0,10000]` 米；状态有数据库 CHECK。
- 部分唯一索引 `uq_triangle_tasks_active_device` 限制同一设备只有一个活动任务，包括 created、checking、deploying、deployed、return_requested、returning、paused。暂停仍占用设备；终止状态释放占用。
- 设备必须为启用的 triangle，事件必须存在且未 closed/invalid。服务锁定设备，再锁定任务，避免与设备接入反向锁顺序；创建时同时检查事件。
- 任务实际点来自设备认证确认，表示最近一次任务确认位置，不从普通设备上报自动推断任务完成。移动期间设备当前位置来自独立 `device_status.current_position`。

## 状态机与安全边界

状态迁移集中在 `services/triangle_rules.py` 和 `services/triangle.py`。

| 当前状态 | 操作 / 确认 | 新状态 | 身份 |
| --- | --- | --- | --- |
| created | start | checking | admin/operator |
| checking | deploying | deploying | 关联设备 |
| deploying | deployed | deployed | 关联设备，必须提供实际点 |
| deployed | request-return | return_requested | admin/operator |
| return_requested | returning | returning | 关联设备 |
| returning | completed | completed | 关联设备，必须提供实际点 |
| checking | rejected | rejected | 关联设备，必须说明原因 |
| deploying/deployed/returning | paused | paused | 关联设备，必须说明原因 |
| paused | request-return | return_requested | admin/operator |
| created/checking | abort | aborted | admin/operator，取消尚未执行任务 |
| checking/deploying/deployed/return_requested/returning/paused | aborted | aborted | 关联设备，必须说明原因 |
| checking/deploying/deployed/return_requested/returning/paused | failed | failed | 关联设备，必须说明原因 |

completed/rejected/aborted/failed 为终止状态，拒绝后续迁移。非法跳转返回 409；其他设备确认返回 403；Web JWT 不能用于设备确认，设备凭证不能用于 Web 管理。

start 要求服务器记录的在线心跳在最近 120 秒内，且电量至少 20%；设备或关联事件已结束则拒绝启动。checking 表示等待设备本地自检；设备确认 deploying 才进入布设中。系统不会从 work_status 自动推进任务，也不会从任务状态写入设备工作状态。

启动及申请回收是任务请求，设备可通过设备认证任务列表读取。运动、避障、急停、驻车和失联安全由本地设备/专用 App 决定。这里没有云端底盘遥控、MQTT 或远程急停功能。

时间戳由服务器设置：start、deployed、request-return、completed 对应各阶段时间；completed 同时设置 returned_at/completed_at；异常终止设置 completed_at，不能伪造 returned_at。

**任务完成不调用事件服务、不关闭事件、不添加事件关闭历史。** 即使事件后来由用户独立关闭，已有设备仍可确认回收。

## API

统一前缀 `/api/v1`。

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | /triangle-tasks | admin/operator/viewer |
| POST | /triangle-tasks | admin/operator |
| GET | /triangle-tasks/{id} | admin/operator/viewer |
| POST | /triangle-tasks/{id}/start | admin/operator |
| POST | /triangle-tasks/{id}/request-return | admin/operator |
| POST | /triangle-tasks/{id}/abort | admin/operator，仅未执行任务 |
| GET | /device-ingest/{device_code}/triangle-tasks | 独立设备凭证，仅该设备 |
| POST | /device-ingest/{device_code}/triangle-tasks/{id}/confirm | 独立设备凭证，仅关联设备 |

列表使用 limit（1～200）/offset（0～100000）。设备列表包含该设备的任务记录及当前状态，客户端可按状态处理。所有端点沿用统一认证、校验和脱敏错误处理。

创建请求（编号和坐标仅为示例，需使用真实 device_id/event_id）：

```json
{
  "task_code": "TriangleTask-demo",
  "device_id": 1,
  "event_id": 1,
  "road_scene": "vehicle_breakdown",
  "traffic_direction": "北向南，来车方向",
  "target_distance_m": 150,
  "target_longitude": 116.401,
  "target_latitude": 39.9
}
```

设备确认示例：

```json
{"state":"deployed","actual_longitude":116.401,"actual_latitude":39.9}
```

```json
{"state":"failed","failure_reason":"设备本地报告回收失败"}
```

deployed/completed 必须带实际经纬度；异常状态必须带原因；客户端不能直接设置创建状态或服务器时间。

响应附带目标点、实际点、`position_error_m` 和 `event_target_distance_m`。距离采用 PostGIS `ST_Distance(geometry::geography, geometry::geography)` 的椭球测地距离，单位米。计划距离是业务设定；事件到目标的测地距离是独立计算值，不等同沿道路里程，不据此自动生成布设方案。

提交成功之后广播 `triangle_task_created` / `triangle_task_updated`，使用统一实时消息封装，data.triangle_task 为公开任务。失败不广播成功。仍使用单 worker 的进程内广播；重连拉取 REST 快照，没有持久化消息队列。

## Web 与 GIS

新增 `/triangle-tasks`：筛选、分页、创建、启动自检、申请回收、取消未执行任务、详情、阶段时间和异常说明。viewer 只读；设备确认按钮不放在 Web 用户界面。

任务详情地图同时展示：! 事件点、◎ 目标点、× 任务实际点、△ 设备当前位置。使用不同图形与文字，不只用颜色区分。全局 `/map` 提供任务图层，展示活动任务的目标及实际点；任务详情可查看已结束任务。

Marker 使用 event/device/task_target/task_actual 独立键，ID 相同不会覆盖；移动设备仅更新其标记，任务位置不会覆写设备真实位置。切换任务重新适配视野，同一任务更新不反复重置地图。前端统一实时 service 接收任务广播，重连快照包含任务列表。


复测命令与实机验收范围见 [测试与验证](TESTING.md)。

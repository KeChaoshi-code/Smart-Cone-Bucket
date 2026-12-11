# 三角架 App 开发接口说明

核对日期：2026-11-09。本文以当前云平台代码为准，供三角架 App、三角架固件及联调人员使用。“三角架”“三角牌”在现有接口中均对应设备类型 `triangle`。

本文整理现有接口，不修改后端协议。示例中的账号、绑定码、ID、时间和坐标均为演示值，接入时须使用实际配置和接口返回值。

## 1. App 应实现的业务流程

三角架 App 的现有云端闭环为：**登录 → 绑定三角架 → 读取状态与位置 → 选择或创建道路事件 → 创建任务 → 启动自检 → 等待设备布设回执 → 申请回收 → 等待设备回收回执 → 查看历史与告警**。

云端保存任务并协调任务状态。三角架固件需要主动查询任务、自检、执行运动并确认结果；仅开发 App、但设备未接入任务查询与确认接口，不能完成实机闭环。

```mermaid
sequenceDiagram
    participant App as 三角架 App
    participant Gateway as App 接口 TCP 8082
    participant Task as 三角架任务接口（经 TCP 8080）
    participant Device as 三角架固件
    App->>Gateway: 登录取得 App token
    App->>Gateway: device_code + binding_code 绑定
    App->>Task: 同一 token 查询 my-device、选择道路事件
    App->>Task: 创建 triangle-task，启动 start
    Task-->>App: checking（等待设备自检）
    Device->>Task: Device Token 查询本机活动任务
    Device->>Task: 确认 deploying → deployed
    Task-->>App: WebSocket 通知；REST 可重新查询
    App->>Task: request-return 申请回收
    Device->>Task: 查询并确认 returning → completed
    Task-->>App: 回收结果、实际位置与历史
```

三角架没有主从桶、从桶绑定、`L/d/turns` 协同布设功能，不使用锥桶 `/deployments` 流程。

## 2. 服务地址：当前需要配置两个 Base URL

| 配置项 | 示例 | 使用范围 |
| --- | --- | --- |
| `APP_BASE_URL` | `http://服务器IP:8082` | App 登录、刷新、退出、绑定和解绑 |
| `TRIANGLE_BASE_URL` | `http://服务器IP:8080` | 原生 API：当前绑定设备、状态、位置、道路事件、三角架任务、告警、历史 |
| `REALTIME_URL` | `ws://服务器IP:8082/ws/realtime` | 使用 App token 订阅实时更新；也可使用 `ws://服务器IP:8080/ws/realtime` |

所有 REST 路径均包含 `/api/v1`，Base URL 不再追加这一前缀。服务器本机的 8000 是原生后端，8080 把 `/api` 与 `/ws` 代理到该后端；远程 App 使用服务器 8080，无需直接访问本机 8000。

**不能把本文全部接口都发往 8082。** 当前 `business.py` 没有挂载 `/triangle-tasks`、`/my-device`、原生道路事件及 Device Token 接入路由；这些请求发往 8082 会得到 404。同一个 App token 可以访问上述两个入口，不需要再次以 Web 身份登录。

手机上的 `127.0.0.1` 指手机自身；实机配置服务器可达 IP 或域名。若部署入口使用 HTTPS，对应地址改为 `https://` 和 `wss://`。原生 App 可直接使用 HTTP 客户端；若使用 H5/浏览器调试，应通过受控同源代理接入，当前后端未提供任意来源的跨域开放配置。

## 3. 账号、权限和身份字段

### 3.1 管理员提前准备

管理员在 Web 完成以下配置，不属于 App 用户自行调用的功能：

1. 创建启用的 App 账号：`account_type=app`，三角架操作用户使用 `role=operator`。`viewer` 只能读取原生三角架任务，不能创建、启动或回收任务；账号用途和角色是两个独立字段。
2. 登记 `device_type=triangle` 的设备，推荐编号格式 `EIE-001`；登记不等同于用户绑定。
3. 配置设备绑定码。现有 EIE 识别接口使用 6 位数字字符串，例如 `"582731"`，保留前导零。
4. 为设备签发独立 `Device Token`，配置到固件。它用于设备上报和任务确认，不能放入普通 App 的用户登录流程。
5. 固件接入状态/位置和任务接口。启动任务要求有最近 120 秒内的在线心跳，且云端已收到电量，电量至少 20%。

账号由管理员创建，当前没有面向普通 App 用户的匿名注册接口。

### 3.2 不要混用的字段

| 字段 | 类型与示例 | 含义 |
| --- | --- | --- |
| `device_code` | string，`"EIE-001"` | 设备业务编号，用于扫码、绑定和固件路径 |
| `device_id` | integer，`12` | 数据库主键，由 `/my-device` 等原生接口返回；任务等原生资源使用它 |
| `device_type` | string，`"triangle"` | 设备类别，不根据编号或 App 页面猜测 |
| `binding_code` | string，`"582731"` | 用户绑定设备时校验的绑定码，不是访问令牌 |
| `binding_id` / `bindingId` | integer，`21` | 绑定记录主键，不是设备主键 |
| `event_id` | integer，`101` | 道路事件主键，不是字符串 `event_code` |
| `task_id` / 响应 `id` | integer，`301` | 三角架任务主键，后续动作路径使用该值 |
| `task_code` | string，`"TRI-20261109-0001"` | App 生成的唯一业务任务编号，创建后不可当成 URL 中的任务主键 |
| `revision` | integer，`1` | 三角架任务版本，设备确认并发控制使用 |

特别注意：8082 的 `/devices` 返回对象中的 `id/deviceId` 是字符串设备编号；8080 的 `/devices` 返回原生设备数组，其中 `id` 是数据库整数。App 建议用 `/my-device` 取得明确的 `device_id`，不要把 8082 的 `id` 转成整数。

### 3.3 通用约定

- JSON 请求使用 `Content-Type: application/json`。登录后携带 `Authorization: Bearer <access_token>`，两个入口通用。
- 成功响应直接返回对象或数组，没有统一的 `code: 0`、`data` 包装；以具体接口说明为准。204 响应没有正文，不要强制解析 JSON。
- 原生任务、事件、状态时间使用带时区的 ISO 8601，例如 `2026-11-09T02:00:00Z`；App 绑定摘要的 `boundAt/lastSeenAt` 是毫秒时间戳。界面显示时再转为本地时区。
- 本文三角架原生位置统一为 WGS84。GeoJSON `coordinates` 顺序是 `[经度, 纬度]`。高德地图选点须先从 GCJ-02 转回 WGS84 再提交，不能直接照搬其他 App 风险接口的坐标约定。
- 原生任务请求不接受多余字段；不要附带 `user_id`、`task_status`、`ts` 或云端生成的时间字段。
- 活跃绑定为一对一：一个用户同时绑定一台主设备，一个设备同时归属一个用户；三角架直接绑定，不存在从桶式间接绑定。

## 4. 登录、刷新、退出

以下接口均使用 `APP_BASE_URL`。

### 4.1 登录

`POST /api/v1/auth/login`，无 Bearer token，成功 HTTP 200。

```json
{
  "username": "triangle_user",
  "password": "<管理员分配的密码>",
  "client_type": "app",
  "client": "triangle-android",
  "appVersion": "1.0.0"
}
```

`username/password` 必填；后三项是登录身份标识或客户端说明，推荐按示例填写。`client/appVersion` 仅用于描述，不决定权限。

响应示例：

```json
{
  "token": "<ACCESS_TOKEN>",
  "access_token": "<ACCESS_TOKEN>",
  "token_type": "bearer",
  "expires_in": 3600,
  "expiresIn": 3600,
  "refresh_token": "<REFRESH_TOKEN>",
  "refreshToken": "<REFRESH_TOKEN>",
  "user": {
    "id": "u-15",
    "name": "triangle_user",
    "username": "triangle_user",
    "role": "operator",
    "phone": null,
    "account_type": "app"
  }
}
```

App 统一保存 `access_token` 和 `refresh_token` 即可，其他令牌字段为兼容别名。`user.id` 是展示用的字符串，不用于指定请求归属；服务端从 token 识别用户。

### 4.2 刷新

`POST /api/v1/auth/refresh`，无须携带过期的访问令牌，成功 200。

```json
{"refresh_token":"<REFRESH_TOKEN>"}
```

响应结构与登录一致。每次刷新会轮换刷新令牌，须同时保存新的两种令牌；App 应合并并发刷新请求，避免多个请求使用同一个旧刷新令牌。访问令牌有效期 3600 秒，会话最初有效期为 7 天，刷新不会无限延长该会话截止时间。刷新失败后重新登录。

### 4.3 个人信息及退出

| 方法与路径 | 鉴权 | 响应 |
| --- | --- | --- |
| `GET /api/v1/auth/profile` | App Bearer | 200，登录响应中的 `user` 对象 |
| `POST /api/v1/auth/logout` | App Bearer，无请求体 | 204，撤销当前 App 会话，关闭该用户已有实时连接 |

退出后清除本地令牌。不要混用 8080 原生登录接口产生的旧无会话 token，否则不具备本节的完整刷新、撤销行为。

## 5. 绑定、恢复绑定和解绑

### 5.1 绑定三角架

`POST APP_BASE_URL/api/v1/devices/bind`，App Bearer，成功 201。

```json
{
  "device_code": "EIE-001",
  "binding_code": "582731",
  "device_type": "triangle"
}
```

不需要重复传账号密码，用户身份从 token 获取。响应摘录：

```json
{
  "bindingId": 21,
  "binding_id": 21,
  "device_code": "EIE-001",
  "deviceId": "EIE-001",
  "status": "bound",
  "device": {
    "id": "EIE-001",
    "device_code": "EIE-001",
    "device_type": "triangle",
    "name": "现场三角架",
    "bound": true
  }
}
```

`device` 实际还包含状态摘要与能力等字段，上述为摘录。绑定成功以 `status=bound` 为准，设备在线和任务布设成功是另外两个状态。

当前 8082 绑定接口允许同一已绑定用户重新同步同一设备，仍返回 201，不新增绑定；绑定其他用户的设备或用户已有另一台设备时返回 409。重复同步成功不表示重新校验并更换了绑定码，也不会转移归属。旧的 8080 `/device-bindings/bind` 是另一套账号密码绑定入口，重复调用行为不同，本 App 不混用它。

### 5.2 每次进入 App 恢复当前绑定

`GET TRIANGLE_BASE_URL/api/v1/my-device`，App Bearer，成功 200。

```json
{
  "binding_id": 21,
  "binding_status": "active",
  "device_id": 12,
  "device_code": "EIE-001",
  "device_type": "triangle",
  "enabled": true,
  "online_status": "online",
  "battery": 85.0,
  "work_status": "idle",
  "status": {
    "device_id": 12,
    "online_status": "online",
    "work_status": "idle",
    "battery": 85.0,
    "position_accuracy": 2.0,
    "heading": 180.0,
    "speed": 0.0,
    "health_status": "normal",
    "warning_state": "none",
    "position_recorded_at": "2026-11-09T02:00:00Z",
    "last_heartbeat_at": "2026-11-09T02:00:00Z",
    "updated_at": "2026-11-09T02:00:00Z",
    "current_position": {"type":"Point","coordinates":[116.401,39.9]}
  }
}
```

无有效绑定时返回 404 `BINDING_NOT_FOUND`，此时展示绑定页。有绑定但无可用位置时 `current_position=null`，显示“暂无定位”，不要代入手机位置作为设备位置。

**三角架状态以这里的 `status` 和原生状态接口为准。** 8082 `/devices` 的 `online/lastSeenAt` 等摘要主要依赖 `GatewayDevice` 与 `/device/exchange`；仅通过 Device Token 上报的三角架可能在该摘要中显示离线，不要据此覆盖原生心跳状态。启动前还要检查心跳是否过期，最终以启动接口的校验结果为准。

### 5.3 解绑

`DELETE APP_BASE_URL/api/v1/devices/EIE-001/bind`，App Bearer，成功 204，无正文。也兼容 `DELETE /api/v1/devices/EIE-001`。

解绑只改变归属，**不等同于三角架已回收、物理停车或远程急停**。App 应在现场结束任务并核实设备后再解绑。解绑后清空当前设备界面，重新读取绑定，重新建立实时连接。

## 6. 设备状态和轨迹

以下使用 `TRIANGLE_BASE_URL`，均为 App Bearer，成功 200。数字 `12` 使用 `/my-device.device_id`。

| 方法与路径 | 返回结构 | 用途 |
| --- | --- | --- |
| `GET /api/v1/devices/12` | 原生设备对象 | `id/device_code/name/device_type/enabled/created_at/updated_at` |
| `GET /api/v1/devices/12/status` | 状态对象 | 与 `/my-device.status` 同类字段 |
| `GET /api/v1/device-statuses?limit=50&offset=0` | 状态对象数组 | 仅返回用户有权访问的设备状态 |
| `GET /api/v1/devices/12/positions?limit=100` | 位置记录数组 | 设备真实上报的历史轨迹，不是任务预计路线 |

轨迹可带 `start_time`、`end_time`，均为带时区 ISO 8601；`limit` 为 1～1000，按采集时间和主键倒序返回。位置记录示例：

```json
[
  {
    "id": 501,
    "device_id": 12,
    "speed": 0.0,
    "heading": 180.0,
    "position_accuracy": 2.0,
    "recorded_at": "2026-11-09T02:00:00Z",
    "received_at": "2026-11-09T02:00:01Z",
    "position": {"type":"Point","coordinates":[116.401,39.9]}
  }
]
```

`battery` 是百分比 0～100；`heading` 为角度 0～小于360；位置精度和本文距离指标均为米。状态中的工作、健康与警示字符串按固件实际值展示并做中文映射，未知值保留原文，不把 `work_status` 当作任务状态。

## 7. 道路事件：三角架任务的必需关联

三角架任务必须关联真实存在的 `event_id`。以下使用 `TRIANGLE_BASE_URL` 与 App Bearer。

### 7.1 查询与选择事件

`GET /api/v1/events?limit=50&offset=0&event_status=active`，成功 200，直接返回事件数组。可选 `q` 搜索，最长 120 字符。

事件列表默认 `limit=50`，范围 1～200；`offset` 范围 0～100000。没有 `total`，App 可根据返回长度决定继续翻页。单个事件用 `GET /api/v1/events/{event_id}` 查询。

响应摘录：

```json
[
  {
    "id": 101,
    "event_code": "EVT-EXAMPLE-101",
    "event_type": "vehicle_breakdown",
    "event_status": "active",
    "title": "道路车辆故障",
    "location": {"type":"Point","coordinates":[116.4,39.9]}
  }
]
```

原生事件是共享道路态势，不只包含当前用户上报的记录。`closed/invalid` 事件不能创建或启动三角架任务；当前代码允许关联尚未结束的 `pending/active/closing` 事件。产品界面建议默认选择 `active` 事件，若新建待审核事件，应明确标注状态。

### 7.2 App 创建事件

`POST /api/v1/events`，operator/admin，成功 201。最小必填为事件类型与经纬度；其余字段可按需填写。

```json
{
  "event_type": "vehicle_breakdown",
  "title": "道路车辆故障",
  "description": "右侧车道车辆故障，准备布设三角架",
  "longitude": 116.4,
  "latitude": 39.9,
  "road_name": "示例道路",
  "road_direction": "北向南",
  "lane": 1,
  "severity": "medium",
  "source": "triangle_app"
}
```

响应为原生事件对象，使用其中整数 `id` 创建任务。新事件初始为 `pending`，不代表已经对外发布。`event_code` 可不传，由服务端生成；`lane` 若填写为 1～8 的整数，未标注时省略或 null，原生事件接口不接受 0。

| `event_type` | 中文 |
| --- | --- |
| `vehicle_breakdown` | 车辆故障 |
| `traffic_accident` | 交通事故 |
| `road_maintenance` | 道路养护 |
| `facility_repair` | 设施维修 |
| `temporary_construction` | 临时施工 |
| `other` | 其他 |

App token 不具备全局事件编辑、激活、关闭和作废权限，这些由 Web 操作者处理。三角架回收完成不会自动关闭道路事件。

## 8. 三角架任务接口

本节全部使用 `TRIANGLE_BASE_URL` 和 App Bearer；写操作要求 `operator/admin`，读取也允许 `viewer`。服务端强制检查当前有效绑定与 `device_type=triangle`，不能操作其他用户的设备任务。

### 8.1 创建任务

`POST /api/v1/triangle-tasks`，成功 201。

```json
{
  "task_code": "TRI-20261109-0001",
  "event_id": 101,
  "road_scene": "vehicle_breakdown",
  "traffic_direction": "北向南，面向来车方向",
  "target_distance_m": 150.0,
  "target_longitude": 116.401,
  "target_latitude": 39.9
}
```

| 字段 | 必填 | 规则 |
| --- | --- | --- |
| `task_code` | 是 | 全局唯一，1～64字符；首字符为字母或数字，其余仅字母、数字、`_`、`.`、`-` |
| `device_id` | App 可省略 | 服务端自动填入当前绑定三角架的整数主键；若显式传入必须一致 |
| `event_id` | 是 | 正整数，道路事件已存在且未 closed/invalid |
| `road_scene` | 是 | 去首尾空格后1～64字符，当前是自由文本，建议使用事件类型编码 |
| `traffic_direction` | 是 | 去首尾空格后1～128字符，是方向说明，不是数值航向角 |
| `target_distance_m` | 是 | 有限数值，`0 < 值 <= 10000`，单位米 |
| `target_longitude` | 是 | JSON数值，WGS84经度，-180～180 |
| `target_latitude` | 是 | JSON数值，WGS84纬度，-90～90 |

计划距离和目标点是分别提交的业务参数。云端不会根据距离自动沿路规划路线，也不会把两点直线距离当作实际沿路行驶距离。App/现场操作者应确认目标点与计划一致。

成功响应示例，距离字段仅作示意，实际由服务端根据坐标计算：

```json
{
  "revision": 1,
  "id": 301,
  "task_code": "TRI-20261109-0001",
  "device_id": 12,
  "event_id": 101,
  "road_scene": "vehicle_breakdown",
  "traffic_direction": "北向南，面向来车方向",
  "target_distance_m": 150.0,
  "task_status": "created",
  "created_at": "2026-11-09T02:00:00Z",
  "started_at": null,
  "deployed_at": null,
  "return_requested_at": null,
  "returned_at": null,
  "completed_at": null,
  "failure_reason": null,
  "target_position": {"type":"Point","coordinates":[116.401,39.9]},
  "actual_position": null,
  "position_error_m": null,
  "event_target_distance_m": 85.5
}
```

同一设备只能有一个活动任务，`created` 也占用设备；活动任务包括 `created/checking/deploying/deployed/return_requested/returning/paused`。冲突返回 409。任务创建后没有编辑、删除或自动覆盖接口。

### 8.2 查询任务列表、详情和历史

| 方法与路径 | 响应与限制 |
| --- | --- |
| `GET /api/v1/triangle-tasks?limit=50&offset=0` | 200，当前绑定设备的任务对象数组，按创建时间倒序 |
| `GET /api/v1/triangle-tasks/301` | 200，单个完整任务对象 |
| `GET /api/v1/triangle-tasks/301/history?limit=50&offset=0` | 200，任务历史数组，按时间正序；含动作、前后状态、操作者和说明 |

列表 `limit` 为1～200，`offset` 为0～100000，没有 `total` 包装。当前任务列表**没有**服务端 `task_status/event_id/task_code` 过滤参数，也没有单独“当前任务”接口。App 分页读取后按状态筛选；未读完全部分页时不能认定某个任务不存在。

任务历史记录字段为 `id/task_id/action/old_status/new_status/actor_type/actor_id/description/details/created_at`。其中 `actor_type=web` 表示用户鉴权动作，也可能来自 App，并不一定在浏览器中操作；`device` 表示设备确认，`system` 表示系统动作。

### 8.3 启动、申请回收与取消

以下接口均**无请求体**，成功 200，返回更新后的完整任务对象。

| 操作 | 方法与路径 | 允许的当前状态 | 成功后的状态 |
| --- | --- | --- | --- |
| 启动自检 | `POST /api/v1/triangle-tasks/301/start` | `created` | `checking` |
| 申请回收 | `POST /api/v1/triangle-tasks/301/request-return` | `deployed`、`paused` | `return_requested` |
| 取消未执行任务 | `POST /api/v1/triangle-tasks/301/abort` | `created`、`checking` | `aborted` |

启动额外检查：设备启用、事件未结束、在线心跳不超过120秒、电量已上报且不少于20%。返回 `checking` 只是等待设备本地自检，不代表设备开始移动。`return_requested` 只是云端回收请求，不代表设备已经回收。

云端没有本任务域的 App `pause/resume` 接口，不能从 `deploying` 直接调用 `request-return`，也不能用 `abort` 替代执行中的物理急停。`paused` 是设备上报的异常暂停状态，目前可申请回收，没有“继续原布设”动作。

### 8.4 App 状态显示与按钮

| `task_status` | 显示文案 | App 可用动作 |
| --- | --- | --- |
| `created` | 已创建 | 启动、取消 |
| `checking` | 设备自检中 | 等待设备确认、取消 |
| `deploying` | 布设中 | 查看位置和告警 |
| `deployed` | 已布设 | 申请回收 |
| `return_requested` | 已申请回收，等待设备响应 | 等待设备确认 |
| `returning` | 回收中 | 查看位置和告警 |
| `paused` | 已暂停 | 查看原因、申请回收 |
| `completed` | 已回收完成 | 查看结果与历史 |
| `rejected` | 设备拒绝执行 | 查看原因 |
| `aborted` | 已中止 | 查看原因与历史 |
| `failed` | 执行失败 | 查看原因与告警 |

`completed/rejected/aborted/failed` 是终止状态，不能重新启动；需要新建任务。任务状态必须以服务端返回值为准，不能根据经过时间、当前位置接近目标或 `work_status` 自行改成已完成。

地图建议同时展示事件点、目标点、设备当前位置及任务实际点，使用不同符号。`actual_position` 是设备最近一次任务确认位置，可能是布设点，也可能在回收完成后更新为回收点；设备连续当前位置使用 `status.current_position`。

`position_error_m` 是目标点与任务实际点的测地距离；`event_target_distance_m` 是事件点与目标点的测地距离，均不是设备累计行驶里程。回收完成后实际点变为回收点时，不能继续把 `position_error_m` 当作布设误差做判定。

## 9. 实时更新与断线恢复

推荐使用 `ws://服务器IP:8082/ws/realtime`，也支持8080入口。连接后5秒内发送第一帧：

```json
{"type":"authenticate","token":"<ACCESS_TOKEN>"}
```

服务端鉴权成功后返回 `type=ready`，App范围为 `data.scope=user`。**不要**将 token 放入 WebSocket URL，不要额外传查询参数；当前服务端会拒绝这种连接方式。

示例任务通知，其中 `triangle_task` 仅摘录关键字段，实际返回完整任务对象：

```json
{
  "type": "triangle_task_updated",
  "timestamp": "2026-11-09T02:01:00Z",
  "stream_id": "<本次连接的流标识>",
  "sequence": 3,
  "data": {
    "triangle_task": {"id":301,"device_id":12,"revision":3,"task_status":"deploying"}
  }
}
```

| 通知类型 | 数据位置 | 用途 |
| --- | --- | --- |
| `triangle_task_created`、`triangle_task_updated` | `data.triangle_task` | 任务状态、位置与版本更新 |
| `device_status_updated` | `data.device`、`data.status` | 电量、在线、工作状态 |
| `device_position_updated` | `data.device`、`data.position`、`data.current_status`、`data.current_position_updated` | 轨迹点及当前定位 |
| `alarm_created`、`alarm_updated` | `data.alarm` | 告警更新 |

客户端可定时发送 `{"type":"ping"}`，服务端返回 `type=pong`；建议30秒一次，该间隔是客户端建议，不是服务端固定协议。App只接收归属设备的定向通知，不能依赖全局事件广播更新道路事件列表。

实时通道没有历史消息补发。建议先连接并暂存通知，再拉取 `/my-device`、任务列表/详情与告警快照，合并暂存通知后恢复正常更新。任务合并时按 `revision` 保留新版本；位置根据 `position_recorded_at/recorded_at` 判断新旧，历史点通知不一定更新当前位置。

重连、流标识变化、发现序号缺口、用户重新绑定时，都重新读取 REST 快照。`sequence` 是当前用户连接内的消息顺序，不是持久任务ID。无法连接时可退回轮询任务详情和 `/my-device`，例如任务执行中每2～3秒读取，空闲时降低频率；轮询间隔也是客户端建议。

| 关闭码 | App 处理 |
| --- | --- |
| `4401` | 认证无效或过期，刷新令牌后重新连接；刷新失败则登录 |
| `4400` | 认证帧、URL查询参数或后续消息格式错误，修正协议 |
| `4403` | 浏览器 Origin 不在允许列表，检查部署配置；原生客户端不要伪造 Origin |
| `1013` | 服务繁忙、慢客户端或归属变化等，退避重连并读取快照 |

## 10. 告警与任务异常

使用 `TRIANGLE_BASE_URL`，App Bearer，只能访问归属设备告警。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/v1/alarms?limit=50&offset=0` | 告警数组，可按 `status/alarm_type/device_id/event_id/triangle_task_id/start_time/end_time` 过滤 |
| `GET /api/v1/alarms/{alarm_id}` | 单条告警 |
| `POST /api/v1/alarms/{alarm_id}/acknowledge` | operator/admin 知悉告警 |
| `POST /api/v1/alarms/{alarm_id}/resolve` | operator/admin 解除，必须有新鲜、有效的恢复证据 |
| `POST /api/v1/alarms/{alarm_id}/close` | operator/admin 关闭已解除告警 |

三个动作请求体相同，使用**该告警自己的 revision**：

```json
{"expected_revision":2,"description":"已核实现场情况"}
```

告警公开字段包括 `id/alarm_code/alarm_type/severity/device_id/event_id/triangle_task_id/status/revision/title/description/details/observed_at/created_at/updated_at/acknowledged_at/resolved_at/closed_at`，以及其他任务域的可空 `cone_operation_id`。

三角架常见类型为 `device_offline/low_battery/position_abnormal/communication_error/sensor_error/triangle_task_failed/triangle_out_of_area/triangle_return_failed`。界面按 `title`、`severity`、`description` 与状态展示，不把告警说明文字当成恢复证据。

生命周期为 `open → acknowledged → resolved → closed`；规则确认恢复也可能直接进入 `resolved`。“已知悉”不等于风险解除；解除告警不会启动设备、恢复暂停任务或把失败任务改成成功。完整规则见 [告警与历史](introduce.md#54-告警历史与审计)。

## 11. 固件必须配合的接口：不是普通 App 调用

以下全部经 `TRIANGLE_BASE_URL`，使用 `Authorization: Bearer rip_device_<设备凭证>`，**不能使用用户 App token**。设备凭证应由管理员签发后配置到固件。

| 方法与路径 | 作用 |
| --- | --- |
| `POST /api/v1/device-ingest/EIE-001/identify` | 登记设备身份及绑定码 |
| `POST /api/v1/device-ingest/EIE-001/status` | 状态、心跳与电量 |
| `POST /api/v1/device-ingest/EIE-001/position` | 实测位置与轨迹 |
| `GET /api/v1/device-ingest/EIE-001/triangle-tasks?active_only=true&limit=50&offset=0` | 查询本机活动任务，返回完整任务数组 |
| `POST /api/v1/device-ingest/EIE-001/triangle-tasks/301/confirm` | 确认任务阶段和结果 |

设备身份与状态示例，分别发往 identify 和 status：

```json
{"device_code":"EIE-001","device_type":"triangle","binding_code":"582731"}
```

```json
{"battery":85.0,"work_status":"idle","health_status":"normal","warning_state":"none"}
```

设备位置示例：

```json
{
  "longitude":116.401,
  "latitude":39.9,
  "heading":180.0,
  "speed":0.0,
  "position_accuracy":2.0,
  "recorded_at":"2026-11-09T02:00:00Z"
}
```

采集时间不能超出服务器当前时间5分钟。status/position 也可携带完整的 `device_code/device_type/binding_code` 身份字段；若提交绑定码，必须同时提交完整身份。在线状态和心跳时间由服务器生成，固件不传 `online_status/last_heartbeat_at`。

设备阶段确认示例：

```json
{"expected_revision":2,"state":"deploying"}
```

```json
{"expected_revision":3,"state":"deployed","actual_longitude":116.401,"actual_latitude":39.9}
```

正常版本顺序为：创建 `created/revision=1` → App启动 `checking/2` → 设备确认 `deploying/3` → `deployed/4` → App回收 `return_requested/5` → 设备确认 `returning/6` → `completed/7`。设备每次使用最近查询或确认响应中的版本，不硬编码上述数字。

设备只能按下列状态边确认，不能跳过阶段：

| 当前状态 | 设备允许确认的下一状态 |
| --- | --- |
| `checking` | `deploying`、`rejected`、`aborted`、`failed` |
| `deploying` | `deployed`、`paused`、`aborted`、`failed` |
| `deployed` | `paused`、`aborted`、`failed` |
| `return_requested` | `returning`、`aborted`、`failed` |
| `returning` | `completed`、`paused`、`aborted`、`failed` |
| `paused` | `aborted`、`failed`；或等待 App 申请回收 |

`deployed/completed` 必须带完整实际经纬度；`rejected/paused/aborted/failed` 必须带 `failure_reason`（1～1000字符），其他状态不能携带该异常原因字段。例如：

```json
{"expected_revision":3,"state":"paused","failure_reason":"前方障碍，设备已本地停车"}
```

`expected_revision` 当前可省略，但固件应始终填写，避免陈旧确认推进新状态。相同阶段、相同内容的丢包重试可幂等处理，旧版本或重复确认内容不一致会返回409；这不表示 App 的 start 等动作也支持幂等重试。

云端不从普通状态上报推断任务完成。固件应在查询到 `checking` 后本地自检，再确认布设阶段；查询到 `return_requested` 才执行回收流程。详细设备规则参见 [三角牌任务](docs/TRIANGLE_TASKS.md)。

## 12. 错误格式、重试与问题定位

统一错误格式示例：

```json
{
  "error": {
    "code": "DEVICE_OFFLINE",
    "message": "设备缺少最近两分钟内的在线心跳",
    "details": []
  }
}
```

按 HTTP 状态和 `error.code` 处理，不通过匹配中文提示判断业务。原生接口错误码多为大写，8082 App适配错误码多为小写，**大小写保持原样**。

| HTTP / 错误码 | 含义与处理 |
| --- | --- |
| 401 `bad_credentials` | 8082 登录用户名或密码错误 |
| 401 `INVALID_TOKEN/invalid_token/app_token_required` | 令牌过期、会话撤销或身份错误；尝试刷新或重新登录 |
| 403 `ACCOUNT_CLIENT_MISMATCH` | 账号用途不允许 App 登录，请管理员提供 App 账号 |
| 403 `FORBIDDEN` | 原生写接口角色不足，例如 viewer |
| 404 `BINDING_NOT_FOUND` | 尚未绑定，进入绑定页 |
| 400 `binding_code_not_configured/invalid_binding_code` | 8082绑定码未配置或不正确 |
| 409 `already_bound` | 用户或设备已有其他有效归属，需要先处理交接 |
| 403 `DEVICE_NOT_BOUND_TO_USER` | 任务或设备不属于当前绑定 |
| 409 `DEVICE_TYPE_MISMATCH/INVALID_TRIANGLE_DEVICE` | 非三角架设备或设备不可用于该任务 |
| 409 `DEVICE_OFFLINE/LOW_BATTERY/TASK_NOT_STARTABLE` | 启动前提不满足，核查状态、心跳、电量与事件 |
| 409 `INVALID_TASK_TRANSITION` | 当前状态不能执行该动作，刷新任务并更新按钮 |
| 409 `STALE_TASK_REVISION/CONFIRMATION_CONFLICT` | 设备确认版本过期或重复确认内容不一致 |
| 409 `DATABASE_CONFLICT` | 编号重复或活动任务等数据库约束冲突，先查询当前任务 |
| 409 `STALE_ALARM_REVISION/INVALID_ALARM_TRANSITION/ALARM_CONDITION_ACTIVE` | 告警版本或处理条件不满足，刷新版本或核查恢复证据 |
| 422 `VALIDATION_ERROR` | 字段缺失、类型/范围错误或多传字段；查看 details 中 field/type |
| 429 `BINDING_RATE_LIMITED` | 绑定尝试过频，稍后重试 |
| 503 | 服务或数据库暂不可用，保留当前页面数据，退避重试 |

写请求超时不代表服务端没有成功：

- 创建任务超时：用原 `task_code` 查阅分页任务列表，确认是否已创建；不要立刻生成新编号重复建任务。该创建接口没有 `Idempotency-Key` 合同。
- start/request-return/abort 超时：先 GET 任务详情，按新状态判断，再决定是否还能发起动作。连续点击也应合并为一次请求。
- 设备确认丢包：按相同目标阶段和确认内容重试；发生版本冲突后重新读取，不强行覆盖。

Web“联调中心 → 消息链路”使用真实业务记录查看请求和响应。**不要只筛选8082**：登录/绑定在8082，三角架原生任务及 Device Token 上报经8080代理后通常记录为后端8000；可先清除端口筛选，再按路径、用户、设备编号和任务ID查找。部分原生任务响应只有数值 `device_id`，设备编号筛选未命中时，改查 `/triangle-tasks/301`、`task_code` 或 `X-Trace-Id`。

## 13. 当前不应向 App 承诺的能力

| 能力 | 当前情况 |
| --- | --- |
| 三角架自动沿道路规划路线、避障、自动导航 | 任务接口只保存目标和流程，本地执行能力由三角架固件实现 |
| 三角架四向遥控、速度控制、远程急停 | 三角架任务接口未定义这些指令；不得把取消未执行任务作为物理急停 |
| 三角架暂停后继续原布设 | 没有对应 App 任务动作；现有 paused 可申请回收 |
| 主从桶、从桶编组、距离触发、多转弯协同 | 锥桶功能，三角架不使用 |
| 三角架视频 | 当前 SCU1 UDP 视频上行授权针对 `master_cone`，未形成三角架视频合同；不要因通用摘要含 videoUrl 就展示可用视频功能 |
| App 上传 `/tasks` 即下发三角架任务 | `/tasks` 是 App 业务记录，三角架执行使用 `/triangle-tasks`，不是同一张任务表或自动转换流程 |
| 任务完成自动关闭道路事件 | 分别管理，事件由 Web 复核处理 |
| 8082统一承载所有三角架接口 | 当前需要两个 Base URL；如以后要求统一入口，需另行调整云端路由后更新合同 |

## 14. App 开发与联合验收顺序

| 阶段 | 必须确认的结果 |
| --- | --- |
| 配置 | App能访问服务器8082和8080；设备能访问8080代理的任务接入口 |
| 身份 | App账号为operator；设备登记triangle，绑定码和固件Device Token已配置 |
| 登录 | 能获取、刷新和退出App会话；两个入口均接受同一App token |
| 绑定 | 绑定成功后my-device返回正确device_code和整数device_id；不能绑定或操作其他人的设备 |
| 状态 | 固件上报心跳、电量、定位，App能通过REST和WebSocket读取，未知位置不伪造 |
| 任务 | 创建关联事件的任务；启动进入checking；设备查询到任务并逐阶段确认到deployed |
| 回收 | App申请后为return_requested；设备依次确认returning、completed并提供实际回收点 |
| 异常 | 离线、低电量、暂停、失败、重复点击与请求超时均有明确显示，不伪装成执行成功 |
| 恢复 | 断网、token过期、重连、重新绑定后读取REST快照并恢复正确状态 |
| 闭环 | 任务历史、设备位置及告警可查；回收完成后道路事件仍由Web单独处理 |

首轮可按此顺序逐步接入；没有实机时可使用现有 `scripts/simulate_triangle.py` 和 `scripts/confirm_triangle_task.py` 验证云端状态流转，模拟确认不能当作实机运动验收。

## 15. 接口依据与维护位置

| 内容 | 当前代码 |
| --- | --- |
| 两个服务入口 | `backend/app/main.py`、`backend/app/business.py`、`frontend/vite.config.ts` |
| App登录、绑定与会话 | `backend/app/api/app_gateway.py`、`backend/app/services/app_gateway.py` |
| 当前绑定、原生设备、事件 | `backend/app/api/bindings.py`、`backend/app/api/routes.py` |
| App原生接口权限范围 | `backend/app/api/dependencies.py`、`backend/app/services/app_access.py` |
| 三角架字段、任务流程与状态机 | `backend/app/api/triangle.py`、`backend/app/schemas/triangle.py`、`backend/app/services/triangle.py`、`backend/app/services/triangle_rules.py` |
| 实时与告警 | `backend/app/api/realtime.py`、`backend/app/api/history.py`、`backend/app/schemas/history.py` |

相关说明：[系统数据链路图](docs/系统数据链路图.md)、[设备归属与旧接入接口](docs/WEB_DEVICE_BINDINGS.md)、[三角牌任务](docs/TRIANGLE_TASKS.md)、[告警与历史](introduce.md#54-告警历史与审计)。根目录 App JSON 与设备 r8 文档包含大量锥桶控制约定，三角架 App 不能直接整套复用其控制报文。

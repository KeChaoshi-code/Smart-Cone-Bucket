# App—云端—设备联调

> App最新字段和逐设备绑定码以[新版数据链路](系统数据链路图.md)为准；Web管理员可在设备资料编辑页逐台配置主/从桶绑定码。

> 2026-10-21新增主从协议与顺序接力，详见[新版主从锥桶接入与联调](BUSINESS_INTEGRATION.md#主从任务与停车取消)。事件ACK、从桶task_state兼容、任务版本及阶段核验以该说明为准。

App JSON 契约以根目录[《APP接口请求响应JSON文档.md》](../APP接口请求响应JSON文档.md)为准（2026-10-21字段统一）；设备执行能力以《设备端联调接口说明文档.md》为准，业务流程参考《整体方案设计.md》。本文说明正式云端实现与文档中 Mock 行为的区别。

## 入口与部署

| 入口 | 用途 |
| --- | --- |
| Web `http://47.108.26.28:8080/` | 其他电脑通过服务器IP访问；原SSH转发`http://127.0.0.1:8080/`仍可使用，提供管理员设备管理、联调控制台和实际链路调试 |
| 服务器 `http://<服务器IP>:8082/` | App与设备共同的实际业务入口，HTTP直接JSON |
| 后端 `127.0.0.1:8000` | 现有Web API、WebSocket和管理员控制台接口 |
| 设备UDP视频，8083/UDP | SCU1分片接收，原Web MJPEG读取完整帧；见[UDP视频接入](UDP_VIDEO.md) |
| App UDP视频，8082/UDP | SPV1分片，App token鉴权订阅，与业务HTTP同号；防火墙入站放行待确认 |
| 独立调试接收器 | HTTP/TCP默认8083；独立UDP另选空闲端口，不处理业务 |

原实验8081未修改。App `SERVER_BASE_URL` 和固件 `SERVER_URL` 均需改为服务器实际IP的8082，远程接入需允许8082/TCP。手机上的127.0.0.1表示手机本身；仅在已配置`adb reverse`或SSH转发时才使用该本机地址。

继续用 `bash scripts/dev_backend.sh` / `bash scripts/dev_frontend.sh` 启动，无Docker。后端单worker启动时附带8082业务接收服务，退出/热重载时一同关闭，端口占用会明确记录启动失败而不会抢占其他进程。可通过进程环境设置`BUSINESS_GATEWAY_ENABLED=false`、`BUSINESS_GATEWAY_HOST=127.0.0.1`、`BUSINESS_GATEWAY_PORT=8082`；默认启用、监听0.0.0.0:8082。不要对当前架构使用多个Uvicorn worker。

当前数据库迁移头为`0012_binding_secret`，共20张业务表。`0008_business_gateway`引入6张网关/App表和事件车道字段；`0009_account_types`增加用户用途，已有用户为both兼容账号，不改变设备、绑定或网关协议；`0010_app_warning_records`仅扩大 App 记录类型约束以保存预警上报，不新增表、不删除数据；`0011_cooperation`新增独立协同布设表，保留原作业与道路事件生命周期；`0012_binding_secret`增加绑定码密文字段，支持新版App在授权范围内回显与逐设备校验。

Web入口为“设备中心 → 设备资料 / 用户绑定”和“联调中心 → 设备控制 / 消息链路（端口调试）”。原页面URL与接口保留，联调两页切换时携带设备编号。

## 设备登记与第一次联调

1. 管理员在Web“设备联调”点击“登记新设备”，或在“设备管理”登记文档中的`CONE-M-001`，类型`master_cone`，编号与固件完全一致。联调页登记后自动选择新设备，仅显示启用的主锥桶和三角牌；从锥桶通过设备管理和作业编组管理。不要把业务编号改成数据库数值ID，后台不会因匿名上报自动注册任意设备。
2. 设备在`POST /device/exchange`根字段携带`binding_code`（1–128字符字符串）。当设备登记中尚无绑定码时，首次完整有效的状态交换会自动保存scrypt校验值；之后普通上报不会覆盖已配置的码。也可由管理员在“联调中心 → 设备控制”设置或更换绑定码，页面会显示是否已配置。需要App账号时由管理员在“用户管理 → 创建App用户”创建，或使用已有兼容账号；云平台专用账号不能从App登录或用于绑定，没有默认demo账号或任意密码自动建号。
3. 固件向8082 `/device/exchange` 发文档中的直接JSON。首次/重启会话先完成停车禁用握手，下一次状态确认前不允许下发普通操作。
4. 管理员可先ping，随后arm、遥控、stop/disarm，核对真实回执，再执行路线、灯带自检和视频/快照。
5. App通过8082登录，使用返回的Bearer Token调用绑定接口。后续每个设备操作均核对当前有效绑定；一个用户同时绑定一台主设备。

8082设备接口按本轮固件约定不使用HMAC/HTTPS或Device Token，编号不等于认证秘密。仅接入已登记且启用的设备。网页操作继续使用Bearer，但口令统一为现有平台登录得到的管理员JWT，无额外硬编码操作密码。

## 统一设备编号、自动绑定及设备确认

设备业务编号统一使用 **`device_code`**（下划线）。设备JSON成功/错误回包、状态、指令、图片分片回执和新媒体URL使用此字段；JPEG/MJPEG使用`X-Device-Code`。旧设备请求中的`device_id`及旧App请求中的`deviceId`作为输入别名兼容，多个字段同时出现时必须一致，否则拒绝。App响应保留已有`deviceId`解析字段，同时提供标准`device_code`。数据库和原Web任务/状态中的数值`device_id`用于内部表关联，含义与字符串业务编号分开。

App登录后，在连接设备页面提交`POST /api/v1/devices/bind`，携带Bearer、device_code和binding_code（username/password可省略或同时为null；传值时需与登录身份一致），即可自动创建绑定关系；设备此时离线也可绑定，无需管理员再手动分配。首次建立归属仍验证设备绑定码；设备未配置绑定码时返回`binding_code_not_configured`，错误码返回`invalid_binding_code`。已有同一用户的有效绑定，重复连接返回原绑定成功，不要求重新配置绑定码、不创建重复记录。其他用户不能据此接管设备。

设备成功上报状态和云端已保存绑定码分别核对：`exchange`的根字段`binding_code`用于首次登记绑定码，`status`保存运行状态，App的绑定请求只验证绑定码，不用App输入反向设置设备绑定码。未上报该字段的旧固件仍可正常通信，但需管理员预先配置绑定码。错误、乱序或重放的设备请求不初始化绑定码；已有配置只能通过管理员接口或原有已鉴权的设备登记接口更换。数据库和操作审计不保存绑定码明文，Web消息链路按当前设置显示`binding_code`明文。

每次成功的`POST /device/exchange`响应都包括：

```json
{"device_code":"CONE-M-001","device_type":"master_cone","binding":{"status":"bound","binding_id":418,"user_id":1}}
```

这只是响应中的身份与绑定片段，其余boot_id、request_seq、nonce、server_session、command等字段保持原协议。未绑定时`binding.status="unbound"`，binding_id和user_id均为null。设备持续按原协议轮询，在读取并处理binding后，将对应的整数binding_id放回下一次请求的`status.binding_id`；解除绑定后回传null。云端在联调中心区分“云端已绑定”和“设备已回报确认”。仅有HTTP200或服务器保存记录不标记设备已确认；当前请求未回传正确binding_id时继续显示等待确认。

本仓库不包含固件源码，设备端需实现`device_code`和`binding`的解析、状态更新及binding_id回传；未更新的固件仍可能只处理旧字段。服务器不能在设备未发起下一次HTTP请求时主动把响应送到设备。绑定状态不触发运动或任务执行。

## 设备协议与持久化

- `POST /device/exchange`：状态/定位/回执，返回未包装JSON、回显boot_id/request_seq/nonce、server_session、command、lighting_command、video以及根层字符串device_code/device_type及binding绑定状态。响应控制在4096字节内，输入总上限6144字节。
- 同一设备行锁串行处理exchange、image和video-chunk的共享请求序号；拒绝旧序号、乱序及已退休boot；更换boot或云端进程会话会取消旧控制和待执行计划，不恢复运动。固件扩展状态字段可以保留。
- 指令保存到`gateway_commands`，区分queued、accepted、completed、rejected、stopped、expired、cancelled；回执按(command_id,status)幂等，不因重复accepted重新执行，不把HTTP202当成硬件完成。回执必须属于该设备、当前boot及对应动作。
- 主车在线控制窗口8秒，按住控制1500ms租约仅由客户端start/renew刷新；exchange不续租，同一hold_id保持command_id而每次下发递增seq。松手/stop覆盖旧运动，旧renew不能恢复已结束的hold。固件本地3秒失联保护独立生效；现有业务告警120秒规则继续单独存在。
- 自定义路线使用1–12段steps，厘米/角度/等待范围与120秒总预算均按设备文档验证。完整路线由主车本地执行，进行中只允许stop/disarm打断。
- GPS只使用设备提供的WGS84有效采样；fix_age_ms>5000不作为当前有效定位，不使用手机锚点或默认经纬度。不把HDOP换算成米，不补造电量/速度/从桶状态。
- `POST /lighting/test`：独立lighting_command，不覆盖停车；自检需在线、禁用、停车且固件声明能力。结果来自设备lighting.test_status。

## App接口约定

基地址 `http://<服务器IP>:8082/api/v1`。正式服务不会像 Mock 一样接受匿名绑定、任意密码、虚构用户或占位摄像头画面。先登录，再携带 `Authorization: Bearer <token>`；当前账号类型需为 app 或 both。

| 接口 | 实际请求/响应 |
| --- | --- |
| POST `/auth/login` | username/password，可附client/appVersion；返回token、refreshToken、expiresIn=3600及user。user.id为`u-数字`字符串，name为真实用户名，无手机号来源时phone=null；保留旧snake_case令牌字段 |
| POST `/auth/refresh` | refreshToken（兼容refresh_token）；7天会话内轮换刷新凭证，旧刷新凭证失效 |
| GET `/auth/profile` | 与登录中的user字段一致，包含id/name/role/phone及兼容username/account_type |
| POST `/auth/logout` | 撤销当前App会话；无凭证时204；退出后旧访问令牌、视频查询令牌及已建立的视频流均失效 |
| GET `/app/version` | 公共接口，含字符串latestVersion、versionCode、url、forceUpdate和releaseNote；连接检测可用。不分发虚构安装包，configured=false |
| GET `/devices` | 对象`{devices:[...]}`；每项含device_code/name/bound/online/started/available/batteryPercent/deviceType/fw/lastSeenAt；无电量或固件版本来源时为null，未知时间为0 |
| POST `/devices/bind` | device_code/binding_code，device_type可选；Bearer确认身份，username/password允许省略或同时null。仍校验真实绑定码与当前归属；旧triangle默认值兼容登记的master_cone |
| POST `/devices/{code}/bind` | 兼容路径中提供设备码，路径与正文不得冲突 |
| GET `/devices/{code}` | 真实设备详情、绑定/在线毫秒时间及已上报的传感器能力；无来源不标为具备 |
| DELETE `/devices/{code}/bind` | 204软解绑，同时取消控制、未来路线和视频并排入disarm；原DELETE `/devices/{code}`仍保留 |
| GET `/device/status?device_code=...` | task为对象，含新state/targetM/traveledM/segments及兼容status/commandStatus等；odo含实际编码器计数。未知速度/里程/时间为0，未知传感器/灯效为null；不按轮询次数生成进度 |
| POST `/device/position` | App代报绑定主桶或其从桶的真实坐标；App Bearer鉴权，首次201、相同采样重试200；按采样时间更新位置及轨迹，不续期固件心跳。字段和Android修改见下节 |
| POST `/device/command` | HTTP200返回`{accepted:true,cmdId:...}`，表示云端受理；业务拒绝返回`{accepted:false,reason,message}`。缺少/冲突设备码400，鉴权401，归属错误403，不吞掉这些错误 |
| POST `/tasks` | 幂等上传，首次201、原样重试200；返回服务端id=`srv-数字`和receivedAt，clientId保存App原id。lane允许0/null/1–8，0按未标注返回null |
| GET `/tasks` | `{items,page,size,total}`，支持device_code/from/to/page/size；from/to为客户端startedAt毫秒范围，旧无客户端时间记录回退到上传时间。兼容limit/offset |
| GET `/tasks/{id}` | 只可查看本人的记录，未知或他人记录404；支持服务端id，兼容原客户端id |
| POST `/snapshots` | multipart或JSON；lane=0/null表示未标注，可不传image，从10秒内真实帧/快照截取；无图409。返回snap-id/url/placeholder=false/riskId，没有位置时riskId=null |
| GET `/snapshots` | 同任务列表的分页和设备/时间过滤，时间字段capturedAt；每项hasImage来自真实媒体记录 |
| GET `/risks` | `{risks:[...]}`；输入中心与输出点位均GCJ-02，服务端转WGS84做PostGIS距离查询；含type/occurredAt/hasPhoto/hasVideo/photoUrls/videoUrl，允许未知车道null |
| GET `/warnings` | 保留绑定设备的真实未解除告警列表 |
| POST `/warnings` | 预留接口已落库；关联快照必须属于本人，可显式提供GCJ-02位置。生成待审核事件，返回warn-id、riskId、status=pending、publishedAt=0、channels=[]；经Web审核发布后才属于nav_event，绝不返回虚构已发布结果 |
| POST `/feedback` | 已登录用户的content反馈落库，返回fb-id |
| GET `/device/video/snapshot.jpg` | device_code加Bearer或token查询参数，返回最近10秒真实JPEG；校验归属和会话，无真实帧409 |
| UDP `/device/video/stream` | 业务同号UDP8082，sub.target含device_code与App token；SPV1/JPEG，hb每2秒、6秒超时；旧HTTP GET返回404。见[UDP视频接入](UDP_VIDEO.md) |
| POST `/device/video/start`、`/stop` | Bearer及device_code查询参数，明确控制预览 |
| GET `/media/{image_id}.jpg` | 真正持久化JPEG；校验本人记录、当前设备绑定或已发布风险可见性；支持App媒体凭证 |

列表包装是新版App契约，Web原生API的数组格式不变。媒体URL按实际请求入口生成绝对地址，也可用PUBLIC_GATEWAY_URL指定固定公网地址。图片/MJPEG播放器若无法加Header，可在App媒体URL附上当前未过期访问令牌`token`；令牌不写入数据库媒体URL，消息链路中会脱敏。正式环境应使用HTTPS。

### App代报锥桶真实位置（2026-12-10）

面向Android开发交接的独立文档见[App主从锥桶位置代报联调与迭代说明](BUSINESS_INTEGRATION.md#app代报锥桶真实位置2026-12-10)，包含完整请求响应、Android模型、错误处理和联合验收清单。

App取得主桶或从桶的真实GNSS坐标后，调用 **8082** 的 `POST /api/v1/device/position`。这是新接口；`GET /api/v1/device/status`继续用于查询，不能用POST向它上传坐标。8080的`/api`代理到管理入口8000，不提供此App接口。

```http
POST http://47.108.26.28:8082/api/v1/device/position
Authorization: Bearer <App登录返回的token>
Content-Type: application/json
```

```json
{
  "sample_id": "CONE-S-001-gnss-20261210-000001",
  "device_code": "CONE-S-001",
  "device_type": "slave_cone",
  "coordinate_system": "WGS84",
  "latitude": 30.5728,
  "longitude": 104.0668,
  "recorded_at": "2026-12-10T15:30:00+08:00",
  "position_accuracy": 2.5,
  "speed": 0.0,
  "heading": 90.0
}
```

这是字段样例，设备编号、坐标、时间均替换为实际采样。每台设备每个采样单独一条请求，主桶使用自身编号及`master_cone`，从桶使用自身编号及`slave_cone`，不能给两台设备都填写主桶编号或主桶坐标。

| 字段 | 必填 | 约定 |
| --- | --- | --- |
| `sample_id` | 是 | 1～128字符；每次新采样生成新ID，超时或网络重试保留原ID和原始正文。服务端按用户、设备和采样ID去重 |
| `device_code` | 是 | 服务端已登记的字符串设备编号；不是数据库数值ID |
| `device_type` | 是 | `master_cone`或`slave_cone`，须与登记类型一致 |
| `coordinate_system` | 是 | `WGS84`或`GCJ-02`，明确声明输入坐标系；服务端将GCJ-02转换为WGS84入库，响应位置均为WGS84 |
| `latitude` / `longitude` | 是 | JSON数字，纬度范围[-90,90]、经度范围[-180,180]；不可用字符串、布尔值、NaN或Infinity |
| `recorded_at` | 是 | 实际定位采样时间，ISO 8601字符串，必须带`Z`或`+08:00`等时区；不是毫秒整数，也不是每次重试时的新上传时间。最多允许领先服务器5分钟；超过6位的小数秒按旧系统规则截断为微秒，用于幂等、时间比较及入库 |
| `position_accuracy` | 否 | 实际水平精度，单位米，非负；未知省略或null，不把HDOP直接当米 |
| `speed` | 否 | 实测速度，单位m/s，非负；未知省略或null |
| `heading` | 否 | 实测航向，单位度，[0,360)；未知省略或null |

App账号须为app或both并已绑定一台启用主桶。从桶须已登记且启用，并属于该主桶在当前服务器会话中上报的`status.slaves`，或该主桶的活动锥桶作业成员（created/grouping/ready/active/returning/paused）。其他主桶的活动作业或布设任务占用该从桶时拒绝。仅知道从桶编号或绑定码不赋予代报权限；解绑、换绑或成员移除后，即使重试旧采样也重新校验归属。当前没有从桶成员信息时，应先完成主桶成员上报或作业编组。

App代报允许保存离线设备的真实采样和历史补传；它不刷新`last_heartbeat_at`、网关`last_seen_at`、固件会话/序号或遥控许可，也不自动改变布设任务、驻车确认或道路事件状态。App必须使用实际锥桶定位，不能用手机当前位置、默认坐标、规划目标或路线示意位姿填充。服务器记录来源为`app_relay`，该标签表示上报渠道，不构成硬件定位真实性认证。

首次成功返回 **201**，以下省略了`position`和`current_status`中的部分测量、状态字段：

```json
{
  "device_code": "CONE-S-001",
  "device_type": "slave_cone",
  "sample_id": "CONE-S-001-gnss-20261210-000001",
  "coordinate_system": "WGS84",
  "source": "app_relay",
  "duplicate": false,
  "current_position_updated": true,
  "position": {
    "id": 123,
    "device_id": 8,
    "position": {"type":"Point","coordinates":[104.0668,30.5728]},
    "recorded_at": "2026-12-10T07:30:00Z"
  },
  "current_status": {
    "device_id": 8,
    "current_position": {"type":"Point","coordinates":[104.0668,30.5728]},
    "position_recorded_at": "2026-12-10T07:30:00Z"
  }
}
```

同一采样原样重试返回 **200**、`duplicate=true`、原位置记录ID，不重复保存轨迹或发送位置通知，`current_position_updated=false`。同一ID修改内容返回 **409 position_sample_conflict**。新采样即使迟到仍保存历史，但只有采样时间严格更新才覆盖当前点位；迟到或同时间数据返回`current_position_updated=false`。`current_status`始终表达当前点位，可能比本次`position`新。

查询与展示：Web现有设备详情、轨迹和地图直接读取更新后的数据，并收到`device_position_updated`；当前归属App也收到定向通知。App的`GET /api/v1/devices`、`GET /api/v1/devices/{code}`和`GET /api/v1/device-sets?master_code=...`在原有可见设备上新增`position`字段，包含`longitude/latitude/coordinate_system/recorded_at/position_accuracy/speed/heading`，没有定位时为null。主桶的`GET /api/v1/device/status?device_code=...`也返回该字段，最近5秒且比固件缓存更新的位置会反映到`gps`；主桶已上报的从桶读取设备详情/套装中的`position`。仅通过旧作业编组授权、尚未由主桶上报为套装成员的从桶，使用上传响应的`current_status`及原有作业接口查看，本次不扩大套装列表的可见范围。这些新增位置字段保持WGS84，在高德地图绘制前转为GCJ-02，不能因相邻风险接口使用GCJ-02而重复转换。

Android侧修改步骤：

1. 保持现有8082登录、刷新及主桶绑定流程；请求头使用App访问token，不需要Device Token，也不发送绑定码、`boot_id/request_seq/nonce`。
2. 在主／从锥桶真实定位回调中创建上述请求。保留每台设备自己的编号、坐标系、采样时间及测量值，建议按新采样约1秒一次发送，避免在状态查询轮询中重复生成采样。
3. 独立调用POST位置接口；原GET状态查询继续使用。首次201及去重200都视为成功；仅根据`current_position_updated`判断是否更新当前地图点，或直接采用响应`current_status`。
4. 超时、网络失败或5xx可有限重试原请求，使用指数退避；队列按设备保留有限采样，不无限堆积。收到401先刷新token后重试原请求；403检查绑定/成员关系，400/422修正字段或设备时钟，409采样冲突不得只换ID盲目重试。
5. 回读设备详情或套装确认位置，Web核对轨迹与消息链路中的设备编号、`sample_id`和`trace_id`。没有新定位时显示最后采样时间，不随意复用手机坐标。

Retrofit风格示例（复用App已有的JSON转换器和Bearer拦截器，不额外安装依赖）：

```kotlin
// BASE_URL = "http://47.108.26.28:8082/"
// 属性名直接对应JSON；若项目强制camelCase，请用现有序列化注解映射为snake_case。
data class ConePositionRequest(
    val sample_id: String,
    val device_code: String,
    val device_type: String,
    val coordinate_system: String,
    val latitude: Double,
    val longitude: Double,
    val recorded_at: String,
    val position_accuracy: Double? = null,
    val speed: Double? = null,
    val heading: Double? = null
)

interface ConeApi {
    @POST("api/v1/device/position")
    suspend fun reportPosition(@Body value: ConePositionRequest): Response<ConePositionResponse>
}
// ConePositionResponse按上方响应定义，至少解析duplicate/current_position_updated/current_status。
// 若现有BASE_URL已含 /api/v1/，注解改为 @POST("device/position")，避免重复拼接。
```

服务端沿用现有表，本次无需数据库迁移。自动化验证采用真实PostGIS回滚夹具，覆盖主／从归属、GCJ-02转换、历史顺序、幂等、未授权/无效请求、事务失败和实时消息，不向既有实车发送上报或控制。

### 状态、坐标与任务完成

状态中的设备GPS保持WGS84，GPS采样时间转为Unix毫秒；可选手机lat/lng锚点不会替代设备GPS。App代报锥桶位置使用上节独立接口及显式坐标系；App快照/预警显式传入的位置仍按GCJ-02转成WGS84存储，风险列表再转换回GCJ-02。没有真实定位就不制造地图风险点。车道不是定位条件，真实位置存在但lane=0/null仍能登记未标注车道事件。

`task.state`为idle/running/done/failed/canceled；无任务仍返回task对象。兼容字段`task.status`保留pending/running/awaiting_confirm/done/failed/cancelled。分段模式等待期间state=running，相应segment.state=waiting_confirm；设备确认整段完成后才标done。固件只报告步骤号时，段内progress不插值，不把原始编码器计数当成厘米或捏造瞬时速度。

### App命令与设备能力

| type | 云端与设备行为 |
| --- | --- |
| move | dir=fwd/back/left/right；兼容direction=forward/backward/left/right。转换为默认500ms有限运动，未启用时先arm，收到匹配回执再下发运动；300ms保持包更新待执行方向，但不会续长启用命令超时。松手取消未执行动作，旧回执不能恢复运动。自动路线执行中或等待分段确认时不允许微调覆盖运动 |
| manual_stop | 手动控制时stop，保留手动作业生命周期；自动任务运行、待执行或等待分段确认时拒绝unsupported_manual_pause，保留任务 |
| stop / task_cancel | stop并取消当前及剩余任务；没有任务时task_cancel返回no_task |
| task_complete | 下发stop；收到对应停车completed回执后，App任务state=done、resultNote=user_confirmed。原路线设备回执不会被伪造为completed |
| estop | 下发disarm并持久保存云端安全锁；即使下发超时或设备上报扩展字段也不自动解锁 |
| resume | 只在锁定时受理arm；设备回执确认启用后解锁，不恢复旧任务。未锁定时not_locked |
| light | 新mode=off/on/blink明确拒绝unsupported_light_mode：当前固件只有自动状态灯效与自检。旧不带mode的自检请求仍兼容 |
| odo_reset | 静止、无自动任务、无按住遥控时reset_encoders；否则busy |
| task_start | fixed_distance支持空segments+targetM或最多10项平面fwd/turn路线；kind=manual建立手动作业并按需启用，方向键松手不结束任务，task_complete/task_cancel才结束；kind=recover转回收处理。one_touch倒计时尚无固件对应能力，返回unsupported_task_plan，不用Mock定时器伪造执行 |
| segment_confirm | 仅等待确认的下一段可执行；旧taskId可用于核对，取消/重复确认返回not_waiting_confirm |
| recover | 按已完成直线路线反向回收；不使用手机锚点冒充GNSS导航。完成回收后重复请求返回already_home；布设后有手动位移或路线含枢轴转向时，须给经现场确认的回收steps |

单段示例（不向实车自动执行）：

```json
{"device_code":"CONE-M-001","type":"task_start","kind":"fixed_distance","targetM":5,"mode":"auto","light":null,"lane":null,"segments":[]}
```

空segments使用targetM；非空segments的fwd.value单位米，turn.value是有符号角度（负左、正右，当前固件分辨率1度）。同时提供targetM时，只与所有前进段米数之和校验，不叠加、不计转角。旧forward别名和短距离标定请求仍兼容。米制segments不能与固件steps混用；固件steps仍用厘米/度/毫秒。

`mode=auto`整条路线必须满足固件12步、120秒预算；`mode=segment_confirm`每个App源segment单独验证固件预算，每段完成后等待明确确认。旧kind=segmented嵌套steps数组协议仍保留。不会擅自把一个超长源segment拆成无人确认的多条执行命令。

例如5米转换成一次forward=500厘米。20米会被正确解析成4步各500厘米，但固件预算为240.4秒，超出120秒，所以返回HTTP200的accepted=false、reason=route_exceeds_firmware_budget，且不创建arm或运动指令。需要长距离时由App拆成合规段并逐段确认，或由设备端正式更新并验证固件执行协议。转角小数也不静默四舍五入。

20米可改为4段各5米的明确确认任务（每段仍需现场检查后发送`segment_confirm`）：

```json
{"device_code":"CONE-M-001","type":"task_start","kind":"fixed_distance","targetM":20,"mode":"segment_confirm","light":null,"lane":null,"segments":[{"action":"fwd","value":5},{"action":"fwd","value":5},{"action":"fwd","value":5},{"action":"fwd","value":5}]}
```

后续确认请求为`{"device_code":"CONE-M-001","type":"segment_confirm"}`；只有设备回执确认上一段完成、状态确实为等待确认时才会受理，重复/已取消的确认不能恢复任务。

任务light偏好仅保存用于追踪，实际灯效由固件状态机决定；不是独立灯光控制成功的承诺。没有固件源码/实车回执时，云端不会宣称完成新硬件能力。

## 图像、风险与确认发布

设备快照按文档Base64/1024字节分片，保留原有HTTP组装及SHA256校验。实时视频上行使用SCU1/UDP8083，按当前HTTP boot校验后乱序组帧，验证CRC32及JPEG首尾，2秒预算内只保留最新完整帧；App下行使用SPV1/UDP8082，Web继续使用原鉴权MJPEG，详见[UDP视频接入](UDP_VIDEO.md)。旧SCV0 HTTP视频仅保留兼容，不实现旧SCV1/HMAC；旧HTTP图片/视频兼容组装规则仍按设备和kind隔离120秒缓冲。

快照JPEG和元数据持久化在PostgreSQL `gateway_media`，避免仅保存在开发进程内；视频只保存每设备最近完整帧与FPS窗口，重启后不保留历史视频。快照本次采用数据库二进制存储而非独立文件目录，将来可替换为对象存储。

App multipart上限1 MiB，单张JPEG≤512 KiB；JSON元数据方式不接受虚构图片URL。仅有元数据且没有真实帧返回camera_frame_unavailable；缺少真实定位时仅存图，不按手机位置/查询点生成风险。带有效坐标时创建worker来源候选事件，车道允许未标注，在Web事件管理确认发布后才进入其他用户的活动风险列表。关闭/失效后撤回；设备下线不自动消除道路风险。

根路径`/video/session`由管理员Bearer换取HttpOnly、SameSite=Strict、Path=/video、3600秒Cookie；`/video/stream`输出cone-video边界，仅发新的完整JPEG帧，带Content-Length/X-Frame-Sequence/X-Device-Code/X-Device-Type（X-Device-Id为旧客户端兼容头）。停止、换会话、权限失效会结束流。`/snapshot/{id}.jpg`需Bearer。

## Web查看整个链路

“端口调试”默认选择真实业务链路8082，可切换查看8000或全部业务端口，按设备编号、指令ID、图片ID或消息内容筛选。

普通页签切换保留设备上下文，但默认查看当前端口全部消息；登录、获取设备列表等请求不含设备编号，也会显示。只有勾选“仅看此设备”或点击“查看此设备消息链路”才启用设备筛选。列表区分当前端口消息数与筛选后显示数，全部被隐藏时提示清除筛选。

每条记录有：接收来源、HTTP方法和路径、请求体、处理状态、响应体、毫秒耗时、trace_id及可识别的设备/指令ID；响应头也带X-Trace-Id。可顺序核对App入队HTTP200 accepted=true → exchange响应中的command → 下一次exchange的event → App查询的task/history。SCV0记录元数据与分片字节数，不把整幅JPEG塞进日志。消息预览及查询参数中的`binding_code`向管理员明文展示；密码、令牌及绑定码哈希继续脱敏，Authorization/Cookie不记录。此调整不改变数据库绑定码哈希存储及操作审计过滤规则。

来源列区分设备、App与Web，显示上报/关联设备编号；App经过鉴权后显示账号、用户ID和登录会话标识，可区分同一账号的不同登录实例。会话标识为非凭证摘要，不等同于手机编号。可按来源类别筛选，再搜索设备、账号、会话或指令。点击“查看详情”打开固定快照弹窗，左右对照请求与响应；GET参数、SCV0元数据和multipart表单均可查看，自动刷新不打断预览。详细操作见 [Web端口调试工具](BUSINESS_INTEGRATION.md#web查看整个链路)。

调试消息只保留最近500条，每条请求与响应各预览8 KiB，不作持久审计；业务状态、指令、回执、快照和App记录另行保存在数据库。视频UDP完整帧摘要可选择8083业务端口查看，每设备每秒最多一条；实时计数在设备控制的视频区域。原始收包模式仍可选HTTP/TCP/UDP，HTTP/TCP默认8083，独立UDP另选空闲端口，不处理业务。

“设备联调”提供主车状态、命令、按住控制、路线编辑、灯带自检、视频和快照、App绑定码、指令回执及App上传记录。状态读取失败或同步超过3秒暂停普通控制，并请求结束已有遥控；App记录和图片读取错误单独显示。设备详情可直接进入该设备联调，App记录可跳转候选事件。

设备控制页顶部先选择设备并查看通信与控制状态，主区域左侧为“视频与快照”，右侧为方向遥控及停车操作。画面支持实时视频/最近快照切换、“放大画面”和右上角全屏查看；画面按容器比例显示，不裁切现场内容，切换或放大不会额外建立视频连接。手机页面自动排列为单列。路线编排、App归属与绑定码设置位于下方，设备指令和App记录在“执行与上报记录”中切换查看。放大或切换画面会结束当前按住遥控；停预览、松开停车、状态过期保护和设备回执规则继续生效。

“停车 / 取消路线”会终止当前未完成接力或距离协同并释放任务占用，设备离线时也可取消。页面分别显示任务取消结果和停车指令入队结果；取消不会伪造实际停车或任务完成。接口返回及失联处理见[停车与取消未完成任务](BUSINESS_INTEGRATION.md#主从任务与停车取消)。

管理员首页展示接入设备、绑定、近30天路线回执、App记录和图片候选事件；事件详情支持带权限查看原图、来源、接收时间和校验值，确认激活后发布道路风险。统计区分指令回执、App声明和事件关闭；验证摘要见 [测试与验证](TESTING.md)。Web原有设备位置、事件、告警和实时通知继续使用原有共享数据。

## 验证与能力边界

测试入口、最近一次验证摘要和真实设备待验项统一维护在 [测试与验证](TESTING.md)。历史阶段报告和临时日志已清理，不作为当前运行状态。

所提供主车协议覆盖相对路线与遥控；三角牌和从桶可继续使用既有Device Token任务/作业接口。当前文档未约定新的三角牌固件、主从组网、GNSS目标导航或感知模型协议，不把主车相对路线视为这些能力已经完成。实际App解析、4G网络、实车误差和相机性能需实机验收。

## Java 后端兼容说明

2026-12-11 后端迁移到 Java 21 / Spring Boot。Web 8000、App/设备 HTTP 与 App UDP 8082、设备 UDP 8083 保持不变；既有账号、密码、绑定与 App 会话沿用原数据和密钥。App 不需要因服务端语言切换修改 URL 或字段。新增安装包仍按本文的真实位置、幂等采样和鉴权要求实现。

两个入口分别提供 `/docs`、`/redoc`、`/openapi.json`，受 `API_DOCS_ENABLED` 控制。Web 与 App 的同名路径不能混用；完整 Java 架构及迁移/回退命令见 [后端说明](../backend-java/README.md)。

相对原 Python 系统，原 154 项运行时路由均保留，增加的 `GET /ready` 用于运维就绪检查，App 无需轮询它。App 请求体校验继续返回 400 / `bad_request`，Web 请求体校验返回 422 / `VALIDATION_ERROR`；时间超前、权限和业务冲突等使用各自错误码。401 响应带 `WWW-Authenticate: Bearer`。中文错误文案和 `error.details` 不逐字复制 Pydantic 输出，请按 HTTP 状态及业务错误码处理。

## 主从任务与停车取消

目前一组支持一主一从。Web 管理员使用 `POST /cooperation/start?device_code=主桶编号` 创建顺序接力或距离协同；节点明确指定 `target_device_code`、`steps`、`pwm` 和 `planned_spacing_cm`。顺序模式等待上一节点真实完成回执和停车状态，再启动下一节点；距离模式还要求主从固件同时上报对应能力与任务版本。路径、距离和进度估算不等同于 GNSS 实测。

App 使用 `POST /api/v1/deployments` 创建计划，字段包括 `clientRequestId`、`master`、有序 `slaves`、`L`、`d`，以及可选 `executionMode`、`turns`。主从条目提供登记编号、类型和各自绑定码；服务端逐设备校验，创建计划本身不驱动电机。启动调用 `POST /api/v1/deployments/{id}/start`，提交唯一 `commandId`、`confirmed=true`，以及 `precheck` 中的 `startLineConfirmed`、`orderConfirmed`、`safetyConfirmed`。重复请求须使用原幂等标识。

多转弯格式为 `turns:[{"dir":"left","atM":1.0,"deg":90}]`：`atM` 为累计路径距离，按0.1米精度严格递增，位于0与L之间；只支持90度。服务端校验完整路线的12步/120秒限制，不截断超出预算的路线。`pos`、`headingDeg` 是明确标注的路线示意估算，不能代替真实坐标，人工调整后位姿未知。

支持人工干预的距离协同任务，通过布设接口暂停整组，等待主从实际停车后再点动。App 的 `/api/v1/deployments/{id}/manual/move` 与 `/manual/stop` 使用 `commandId`、`sessionId`、单调递增 `seq` 和目标设备；800 ms 权限过期后旧会话不能因迟到续期重新运动。恢复前必须明确确认现场位置与朝向；未上报能力的旧固件不开放人工点动。

Web 的“停车/取消路线”通过 `POST /command?device_code=主桶编号` 提交正常递增序号的 `stop`，可终止未完成接力计划；也可通过 `POST /cooperation/control?device_code=主桶编号` 提交 `{"action":"stop"}`。即使设备离线，仍可取消服务器任务、释放占用并阻止后续路线续跑。响应中的 `stop_request` 单独表示停车指令是否入队、部分入队或不可下发，不能把任务已取消理解为实车已确认停车。App 布设计划使用 `/api/v1/deployments/{id}/abort` 取消。

重启、换绑或取消后，旧任务回执不能复活任务；原 Device Token 锥桶作业仍是实测与现场确认的业务记录，不自动驱动主从运动。业务概述见 [平台介绍](../introduce.md)，接口字段以各入口 OpenAPI 和实际契约为准。

# 智警领航 · 道路风险事件平台

智能移动式道路警示设施与云端事件管理系统，包含 Java 21 / Spring Boot 后端、Vue Web管理端和PostgreSQL/PostGIS数据库。支持用户与设备管理、App绑定、主车指令与回执、图像与视频、道路事件、三角牌任务、锥桶作业、告警、历史及链路调试。

当前使用宿主机原生部署，不使用Docker。后端默认 Java，前端与数据库沿用现有 Conda 工具环境；原 Python 后端保留用于回退和兼容基准。本仓库不包含Android App工程或设备固件，两端按各自接口文档配置后接入云平台。Java 架构、迁移和运维见 [Java 后端说明](backend-java/README.md)。

获取源码：

```bash
git clone https://github.com/KeChaoshi-code/Smart-Cone-Bucket.git
cd Smart-Cone-Bucket
```

**首次拉取使用请先阅读 [快速开始](docs/QUICKSTART.md)**：准备运行环境和自己的空数据库，生成私有配置、构建并设置管理员，即可启动 Web 与 Java 后端；不依赖原服务器的 Conda/systemd。

下文的 `/root/workspace/Risk_incident_platform` 是现有服务器的示例部署目录，新机器请替换为实际检出位置。仓库只提供 `.env.example` 配置模板；真实密钥、地图配置、数据库记录、备份和本机运行文件不随源码发布。需要原服务器相同的 Conda/systemd 部署时参考第10节。

## 操作路线

| 使用情况 | 从哪里开始 |
| --- | --- |
| Java 后端开发、迁移或回退 | [Java 后端说明](backend-java/README.md) |
| 在当前服务器继续开发或使用 | 第2节启动 → 第3节打开Web → 第4节账号 → 第6节设备/App接入 |
| 在新机器首次安装 | [从 GitHub 拉取后运行](docs/QUICKSTART.md)；原生 Conda/systemd 安装参考第10节 |
| 联调设备与App | [单设备与App接入指南](README.md#6-设备与app接入8082)，或第6节接入 → 第7节业务闭环 → 第8节调试与验证 |
| 开发三角架App | [三角架App开发接口说明](三角架APP开发接口说明.md)：双入口、用户绑定、状态、任务、回收、实时通知与固件配合 |
| 修改代码、升级或备份 | 第9节日常维护 → 第11节备份与恢复演练 |
| 遇到错误 | 第12节常见问题 |

操作流程：**数据库就绪 → 启动后端和前端 → SSH转发Web → 管理员登录 → 创建App账号 → 登记设备并设置绑定码 → 配置8082接入 → 核对指令与回执 → 核验事件并闭环。**

Web导航按工作对象组织：“设备中心 → 设备资料 / 用户绑定”，“联调中心 → 设备控制 / 消息链路（端口调试）”。用户管理分别提供“创建App用户”和“创建云平台用户”。原有设备、绑定、联调及端口调试链接继续可访问对应子页面。

## 1. 目录、环境和端口

服务器项目目录：`/root/workspace/Risk_incident_platform`。除特别标注外，命令在**服务器终端、项目根目录**执行；`npm`命令在`frontend/`执行。SSH转发和`adb`命令在**个人电脑**执行。

| 环境 / 服务 | 路径或监听地址 | 用途 |
| --- | --- | --- |
| Java 后端工具 | `.tools/jdk-21`、`.tools/maven` | Java 21 / Maven，构建产物在 `backend-java/target/` |
| Conda riskplatform | `/opt/miniforge3/envs/riskplatform`，Python 3.11 | 兼容基准、旧工具和 Python 后端回退 |
| Web后端 | `127.0.0.1:8000` | Web API、WebSocket与管理员接口 |
| App/设备业务入口 | `0.0.0.0:8082` | App接口、固件状态/控制及HTTP快照 |
| 设备UDP视频 | `0.0.0.0:8083/UDP` | SCU1分片接收，完整JPEG供Web及App读取 |
| App UDP视频 | `0.0.0.0:8082/UDP` | sub/hb/unsub订阅，SPV1分片转发；公网防火墙放行待确认 |
| Conda riskweb | `/opt/miniforge3/envs/riskweb`，Node.js 24 | Vue/Vite前端开发与构建 |
| Web前端 | `0.0.0.0:8080` | 浏览器管理入口，可通过服务器IP访问，代理API和实时连接 |
| Conda riskdb | `/opt/miniforge3/envs/riskdb` | PostgreSQL 18、PostGIS 3.6 |
| 数据库 | `127.0.0.1:5433` | 数据库risk_incident，业务账号risk_user |
| 独立原始调试接收器 | HTTP/TCP默认8083，UDP另选空闲端口 | 仅原始测试消息，不占用正式UDP视频端口 |

`0.0.0.0`表示监听所有IPv4网卡，不是客户端应填写的目标地址。App/设备使用服务器实际IP的8082。服务器8081属于其他实验程序，不修改或占用。

## 2. 当前服务器的日常启动

已配置好的当前服务器可直接一键启动，无需手动激活Conda或打开多个终端：

```bash
cd /root/workspace/Risk_incident_platform
./start.sh
```

脚本启动数据库、后台后端（8000/8082）和Web（8080），待健康检查通过后尝试打开网页；已有正常项目服务会直接复用。关闭终端后服务继续运行。新启动服务的日志保存在私有`.runtime/backend.log`、`.runtime/frontend.log`，手动启动的已有服务仍使用原日志位置。

后端默认 Java；最近成功的显式选择会被记住。可用 `./start.sh --backend java --no-browser` 明确指定。已有不同后端运行时，使用 `./start.sh switch-backend --to java` 或 `--to python`；脚本先检查目标环境和数据库，启动失败自动恢复原后端，不重启 Web 或清空数据库。`./start.sh status` 只读显示项目进程。

在VS Code Remote-SSH终端或有桌面的Linux环境中，脚本通过浏览器助手打开网页；普通无桌面SSH会打印访问链接，需先按第3节设置本机端口转发。若电脑使用8081转发到服务器8080，可指定浏览器地址：

```bash
./start.sh --url http://127.0.0.1:8081
# 仅启动服务，不请求打开浏览器：
./start.sh --no-browser
```

默认浏览器地址为`http://127.0.0.1:8080/`，也可设置`RISK_WEB_URL`。该地址只影响浏览器打开位置，服务器仍使用8080和8082。脚本不自动建立SSH隧道。

关闭整个项目：

```bash
./stop.sh
# 仅关闭前后端，保留数据库运行：
./stop.sh --keep-db
```

关闭脚本依次停止本项目Web、后端及其8082入口，再停止`risk-platform-db.service`；不删除数据，也不修改数据库开机启动设置。重复关闭可安全执行。只按项目目录、进程命令和父子关系识别服务，不按端口批量杀进程，服务器8081实验程序不受影响。数据库启停需要root权限或预先配置的免密sudo权限。

以下保留按终端分别启动的开发方式，便于直接查看日志。

### 2.1 确认数据库

```bash
cd /root/workspace/Risk_incident_platform
systemctl status risk-platform-db --no-pager
```

预期为`active (running)`。若未运行，在有root权限的终端执行：

```bash
systemctl start risk-platform-db
```

数据库已配置开机启动。当前服务器已有数据库和私有配置，**跳过第10节的首次初始化**。

### 2.2 启动后端：终端一

```bash
cd /root/workspace/Risk_incident_platform
bash scripts/dev_backend.sh
```

脚本启动 Java 后端，在同一个 JVM 内提供8000、8082 HTTP/WebSocket、8083设备UDP与8082 App UDP。首次先执行 `bash scripts/setup_java.sh` 和 `bash scripts/java_backend.sh build`。修改 `backend-java/src` 后需重新构建和重启；实时通知、视频帧和调试缓冲保持单进程共享。原 Python 开发入口使用 `RISK_BACKEND=python bash scripts/dev_backend.sh`。

### 2.3 启动前端：终端二

```bash
cd /root/workspace/Risk_incident_platform
bash scripts/dev_frontend.sh
```

脚本自动激活riskweb，在8080启动Vite。前端修改会热更新；端口被占用时会报错，不会自动跳到8081。已有正常服务时直接使用，不重复启动。

### 2.4 检查入口：另一个服务器终端

```bash
curl --fail --silent --show-error http://127.0.0.1:8000/health
curl --fail --silent --show-error http://127.0.0.1:8080/health
curl --fail --silent --show-error http://127.0.0.1:8082/health
```

前两个响应的`service`应为`risk-incident-platform`；8082应为`risk-incident-business-gateway`。8000正常但8082失败时，查看后端终端是否提示业务入口启动失败、端口占用或配置停用。健康接口仅核对入口，数据库和完整业务另按第8节验证。

## 3. 在个人电脑打开Web

其他电脑可直接访问当前服务器：

**http://47.108.26.28:8080/**

Web监听`0.0.0.0:8080`，后端实时连接白名单包含上述公网地址、同VPC内网`http://172.26.220.59:8080`和原有本机转发地址。服务器UFW已放行8080/TCP；跨网络访问还需云安全组允许该端口。仅开放Web入口即可使用Web功能，8000和数据库5433继续只监听本机。

也可在VS Code Remote-SSH的“端口”面板，将**服务器8080转发到电脑8080**，访问：

**http://127.0.0.1:8080/**

也可在个人电脑终端执行并保持窗口开启：

```bash
ssh -o ExitOnForwardFailure=yes -N -L 127.0.0.1:8080:127.0.0.1:8080 root@47.108.26.28
```

换服务器时替换SSH账号和地址。Vite已经代理`/api`、`/health`、`/ws`、`/video`到8000，日常Web访问无需转发8000或数据库5433。

未登录跳转到`/login`属于正常流程。若浏览器变成`127.0.0.1:8081/login`，检查VS Code实际分配的本地转发端口，将其改为8080，并关闭旧地址标签页后重新访问。

也可保留“电脑8081 → 服务器8080”的转发，本地`http://127.0.0.1:8081`和`http://localhost:8081`已加入开发环境WebSocket来源白名单。这里的8081是电脑端口，服务器8081仍属于其他实验程序。若自定义`WS_ALLOWED_ORIGINS`，需包含实际浏览器来源；更新启动配置后要重新运行后端启动脚本，单纯热重载不会更新进程环境。

更换服务器IP、域名或端口时，要同步更新`scripts/dev_backend.sh`的Origin配置，或通过启动进程环境设置`WS_ALLOWED_ORIGINS`；当前该项仅写入根`.env`不会自动生效。更改后执行`./stop.sh --keep-db`及`./start.sh --no-browser`。当前为Conda开发访问方式，长期对外使用建议采用Nginx及HTTPS。

## 4. 管理员登录与创建账号

### 4.1 已有账号的服务器

登录后首次显示“使用流程”弹窗，点击“已知晓”后在当前浏览器按账号记住选择，不再自动弹出。需要重看时点击顶部“使用流程”；首页侧栏用于业务数据与告警。

使用现有管理员账号登录，不重复初始化。平台没有默认`demo/123456`账号，也不会因任意用户名登录而自动建号。

### 4.2 空数据库首次配置

数据库迁移完成、前后端运行后，通过第3节的**本机SSH转发地址**打开Web，在首次配置页创建管理员。密码至少5字符。

若提示“请通过本机地址或SSH端口转发完成首次配置”，回到`http://127.0.0.1:8080/`操作，不使用公网Web地址完成首次配置。刷新页面后重试。

也可在服务器交互终端初始化，和Web首次配置**二选一**：

```bash
cd /root/workspace/Risk_incident_platform
source /opt/miniforge3/etc/profile.d/conda.sh
conda activate riskplatform
unset DATABASE_URL SECRET_KEY TEST_DATABASE_URL
python scripts/init_admin.py --username admin
```

按隐藏提示输入并确认密码。数据库已有账号时，脚本会拒绝再次初始化，不会重置已有管理员。

### 4.3 创建日常账号与App账号

管理员进入“用户管理”，先按使用端创建账号：

| 账号用途 | 登录与权限 |
| --- | --- |
| App用户 `app` | 点击“创建App用户”；从App登录，通过绑定操作自己的设备，不登录Web工作台 |
| 云平台用户 `web` | 点击“创建云平台用户”；从Web登录，再选择下方平台角色，不用于App绑定 |
| 兼容账号 `both` | 升级前已有账号保留原双端能力及绑定；旧API未传account_type也维持兼容，新建界面不提供此选项 |

云平台用户的平台角色：

| 角色 | Web权限 |
| --- | --- |
| admin | 用户、设备、绑定、联调、端口调试及全部业务管理 |
| operator | 道路事件、任务、作业和告警处置 |
| viewer | Web只读，查看允许范围内的信息 |

App用户在数据库中使用viewer基础角色，操作范围由App会话和设备绑定决定，可以控制自己的设备并上报记录。账号用途与平台角色分别保存，App账号不能设置为管理员或操作员；普通兼容账号首次绑定后的权限限制继续生效。

需要从终端创建operator/viewer时，可运行：

```bash
python scripts/create_web_user.py --username app_user01 --role viewer --account-type app
# 创建云平台操作员时使用：
python scripts/create_web_user.py --username operator01 --role operator --account-type web
```

该命令在已激活riskplatform的服务器交互终端执行，按提示输入现有管理员账号、管理员密码和新用户密码；密码不作为命令行参数传入。

## 5. 配置地图

已有有效配置可直接使用。需要配置或更换高德凭证时，在服务器执行：

```bash
cd /root/workspace/Risk_incident_platform
source /opt/miniforge3/etc/profile.d/conda.sh
conda activate riskplatform
python scripts/configure_amap.py
```

隐藏输入高德Web端(JS API) Key和对应`securityJsCode`。脚本更新`frontend/.env.local`并设为0600，不改根数据库配置。然后停止原前端终端并重新运行`bash scripts/dev_frontend.sh`，刷新浏览器。

`VITE_AMAP_KEY`供浏览器加载地图；`AMAP_SECURITY_JSCODE`只由Vite服务端使用，不添加`VITE_`前缀。地图域名白名单应匹配实际浏览器来源。未配置或加载失败时使用备用地图；设备、事件和数据库坐标仍统一为WGS84，不能手工改成GCJ-02入库。

详细说明见[地图配置](docs/WEB_MAP_AMAP.md)。

## 6. 设备与App接入8082

### 6.1 先确认外部网络

从**个人电脑或手机网络**访问：

```text
http://47.108.26.28:8082/health
```

应得到HTTP200，`service=risk-incident-business-gateway`。从服务器本机访问127.0.0.1成功不能代替外网检查；外网超时需核对云安全组、主机防火墙、IP及端口规则。

最近一次检查中，本机和内网正常、UFW已允许8082，但服务器访问自身公网地址超时，尚未确认外部可达性；实际接入前重新核验，不把历史软件测试视为4G已接通。

### 6.2 在Web登记设备与设置绑定码

1. 管理员在“联调中心 → 设备控制”点击“登记新设备”，或进入“设备中心 → 设备资料”登记与固件一致的编号和类型。联调页登记成功后自动选择新设备。主车示例为`CONE-M-001`、`master_cone`；已存在时使用原记录，不重复登记。联调列表仅显示已启用的主锥桶和三角牌，从锥桶在设备资料登记后通过作业编组管理。
2. 打开该设备详情，点击“查看此设备联调与回执”，或进入“设备联调”选择设备。
3. 在“App绑定码”设置一个绑定码并保存。服务器只保存哈希，不会显示原绑定码。
4. 确保设备、App账号均启用。旧版`device-ingest`设备需要独立Device Token；本轮8082主车按文档直接JSON接入，不把Device Token填成App绑定码。

管理员也可在“设备中心 → 用户绑定”直接分配App账号或兼容账号与设备；云平台专用账号不参与绑定。调整绑定会取消8082待执行指令和未来路线、结束遥控、停止视频并请求禁用控制；原有任务历史仍关联原设备，现场交接时核对回执。

### 6.3 配置设备固件

在设备工程中设置并按设备端流程编译、烧录：

```text
SERVER_URL = http://47.108.26.28:8082
DEVICE_CODE = CONE-M-001
device_type = master_cone
```

设备主动请求`POST /device/exchange`，云端通过响应返回指令，不主动连接设备IP。固件的设备编号必须与Web登记一致。

首个`server_session`响应用于会话确认，设备先停车并禁用控制；等待下一次状态后再下发操作。`boot_id`、`request_seq`、`nonce`及图片/视频分片格式按[设备接口文档](设备端联调接口说明文档.md)实现；HTTP状态与快照共用严格递增请求序号；UDP视频使用本次boot内独立递增的frame_seq，不更新HTTP心跳或运动许可。

当前设备状态/控制使用8082的HTTP直接JSON，实时视频使用8083/UDP的SCU1；旧SCV0 HTTP视频仅保留兼容。Web原有MJPEG预览与鉴权不变，云端到App按SPV1协议通过业务同号UDP8082转发；App旧HTTP实时流返回404，图片/快照/回放保持HTTP。配置与排查见[设备UDP视频接入](docs/UDP_VIDEO.md)。不启用旧HMAC外层信封。

### 6.4 配置App并绑定

App取得主／从锥桶真实坐标后，可使用App登录token调用8082的`POST /api/v1/device/position`代报；交付App开发同学的字段、权限、重试、位置回读、Android模型与验收清单见[App主从锥桶位置代报联调与迭代说明](docs/BUSINESS_INTEGRATION.md#app代报锥桶真实位置2026-12-10)。`GET /api/v1/device/status`继续用于查询，不能作为位置上传接口。

App 多转弯布设的字段、完整路线转换与 r8 执行边界见[多转弯云端对接说明](docs/BUSINESS_INTEGRATION.md#主从任务与停车取消)。

App请求/响应以[新版JSON接口文档](APP接口请求响应JSON文档.md)为准；正式云端的字段、分页、视频鉴权及固件能力差异见[联调说明](docs/BUSINESS_INTEGRATION.md#app接口约定)。新版主从锥桶支持顺序接力、距离触发协同，以及 r8 整组暂停、单桶点动和恢复剩余路线；当前操作、App 适配及旧固件兼容约定统一见[R8 人工干预联调说明](docs/BUSINESS_INTEGRATION.md#主从任务与停车取消)。顺序接力的具体API、事件ACK、设备类别与Web操作见[主从锥桶接入与联调](docs/BUSINESS_INTEGRATION.md#主从任务与停车取消)。更新后先在riskplatform环境执行`alembic -c backend/alembic.ini upgrade head`；当前新增设备绑定码密文字段，保留原有数据。新版device_type、master对象及逐设备绑定码校验见[App—云端—设备数据链路](docs/系统数据链路图.md)。

在App工程中切换到SERVER模式，业务地址设置为服务器8082，再重新构建安装：

```kotlin
val TRANSPORT: DeviceTransport = DeviceTransport.SERVER
// ServiceLocator.SERVER_BASE_URL = "http://47.108.26.28:8082"
```

具体常量位置以App工程为准。按App的网络安全配置允许实际服务器HTTP地址。

在App中依次完成：**使用平台真实账号登录 → 输入设备编号和真实绑定码 → 设备类型选master_cone → 连接设备 → 查询状态**。

设备可在`POST /device/exchange`根字段上报`binding_code`，首次有效请求会自动把绑定码哈希存入设备登记信息，供App绑定时校验。后续状态上报不会覆盖已配置的绑定码；未上报绑定码的固件需先在“联调中心 → 设备控制 → App绑定码”设置。该处显示配置状态，更换绑定码也在这里操作。

App原文中的默认`triangle`用于Mock示例，绑定本轮主锥桶时必须传`master_cone`；错误绑定码会被拒绝。每个用户同时绑定一台主设备，已归属其他用户时由管理员完成交接。后续业务请求携带登录返回的Bearer凭证；App图片/MJPEG播放器也可在媒体URL通过token查询参数携带有效App访问令牌。

若暂时只用USB手机调试，在**个人电脑**另开SSH隧道：

```bash
ssh -o ExitOnForwardFailure=yes -N -L 127.0.0.1:8082:127.0.0.1:8082 root@47.108.26.28
```

个人电脑需已安装adb，且`adb devices`能识别已授权的Android设备，然后执行：

```bash
adb reverse tcp:8082 tcp:8082
```

此时App可用`http://127.0.0.1:8082`。手机的127.0.0.1通常指手机自身，只有完成上述转发才指向服务器；此方式不替代4G设备的公网接入。

完整请求字段、错误码与媒体约定见[业务联调](docs/BUSINESS_INTEGRATION.md)。

## 7. 从设备联调到道路事件闭环

### 7.1 核对设备通信和指令

在受控现场打开管理员“设备联调”：

1. 确认选中了正确设备，最近通信持续更新，控制在线窗口为8秒。
2. 执行“链路测试”，核对该指令ID和设备回执。
3. 点击“启用控制”，等待设备确认已启用，再测试短时按住遥控或短距离路线。
4. 松开、停车或禁用控制后，核对设备停止状态与回执。按住许可为1500ms；页面失焦会请求停车，固件本地保护独立执行。
5. 使用路线编辑器时遵守1～12段及120秒总预算。执行中以停车/禁用打断，不能插入普通动作。
6. 先停车并禁用控制，再进行灯带自检或拍照；相机上报在线后开启预览，核对真实画面、帧龄和上传状态。

页面状态读取失败或超过3秒未同步会暂停普通控制。**HTTP202表示入队；accepted表示设备受理；completed才表示设备上报完成。** App自报“done”与设备完成回执分别保存，不能互相代替。

### 7.2 通过App完成作业与上报

App绑定后发布任务并填写作业车道1～8；未启用时云端先请求arm，设备确认后才下发路线。分段任务完成一段后等待人工确认下一段，取消后不会自动续跑。

核验结果后上传任务记录或快照。快照必须有真实JPEG/设备帧；携带有效WGS84坐标和车道时形成候选道路事件。缺少坐标时只保存图片，不补造风险点。直线路线可以按协议申请反向回收；带转向的路线需要明确且经现场确认的回收steps。

### 7.3 在Web核验并关闭道路事件

1. 从“设备联调”的App记录点击候选事件，或在“道路事件”中打开待确认记录。也可在事件页自行选择现场位置创建事件。
2. 核对位置、车道、说明、图片来源和原图。确认现场信息后“激活”，事件从pending变为active；其他App才能看到该已发布风险。
3. 跟踪任务、设备回执和告警。告警“知悉”不表示风险已解除，解除需要有效恢复证据。
4. 设施已回收、道路风险解除后“申请关闭”，复核后“关闭”，流程为`pending → active → closing → closed`。
5. 风险查询展示活动中事件；进入closing/closed后不再作为活动风险返回。任务完成不会自动关闭道路事件，设备离线也不会自动消除道路风险。

原有三角牌任务和锥桶作业有独立业务页面及Device Token确认流程。它们与8082相对路线分别记录；创建锥桶作业不会自动让当前主车固件执行从桶编队。使用细节见[三角牌任务](docs/TRIANGLE_TASKS.md)、[锥桶作业](introduce.md#53-三角牌任务与锥桶作业)和[告警与历史](introduce.md#54-告警历史与审计)。

## 8. 查看数据链路与运行验证

系统结构、账号绑定、主从控制、UDP视频和事件闭环见[系统数据链路图](docs/系统数据链路图.md)。

### 8.1 Web查看实际业务

管理员打开“联调中心 → 消息链路 / 端口调试”，选择**真实业务链路**及8082。从设备控制切换时会带入所选设备编号，便于查看同一设备的请求和回执。业务入口随后端运行，无需点击“开始监听”。

按设备编号、指令ID或消息内容筛选，依次核对：

```text
App POST /api/v1/device/command → HTTP200 accepted=true及cmdId（保留command_id）
设备 POST /device/exchange → 响应中的command
下一次exchange中的event → accepted/completed或失败原因
App device/status及Web指令历史 → 对应状态
快照/任务上传 → Web记录与候选事件 → 人工核验
```

每条记录显示HTTP路径、请求与响应预览、状态码、耗时和trace_id；`binding_code`向管理员明文展示，密码、令牌等其他凭证仍脱敏。调试缓冲只保留最近500条，重启或清空会丢失；正式业务、回执及图片另存数据库。

查看设备视频时，选择真实业务链路的“8083 · 设备视频 UDP”或全部端口，可查看每设备每秒最多一条完整帧摘要；丢帧、无效包和过期包统计见设备控制的视频区域。只有测试独立HTTP/TCP/UDP收包时，才切换“独立原始消息接收器”。独立UDP测试另选空闲端口（如18083），不要占用业务TCP8082或正式视频UDP8083。详见[端口调试](docs/BUSINESS_INTEGRATION.md#web查看整个链路)。

### 8.2 后端和实际端口验证

Java 后端首先运行：

```bash
bash scripts/java_backend.sh check
bash backend-java/mvnw -B package
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/verify_java_core.py
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/verify_java_foundation.py
```

foundation 使用随机 schema 和端口，结束清理，不控制已有实车。以下 Python 检查保留为旧实现兼容基准；它们不能代替 Java 集成验证：

```bash
cd /root/workspace/Risk_incident_platform
source /opt/miniforge3/etc/profile.d/conda.sh
conda activate riskplatform
unset DATABASE_URL SECRET_KEY TEST_DATABASE_URL
export PYTHONDONTWRITEBYTECODE=1
python scripts/verify_database.py
python scripts/verify_runtime.py
python scripts/revalidate_phases.py
```

分别检查数据库结构、已运行的Web入口、原 Python 后端完整回归。若只复验原实现的App/设备接口链路，运行专项：

```bash
python scripts/verify_business_chain.py
```

需要经过当前运行中的8080/8082、HTTP/WebSocket及数据库核对时运行：

```bash
python scripts/verify_live_business_chain.py
```

真实端口脚本会创建唯一编号的临时账号、设备和事件，结束后按精确ID清理，不操作已有实车。结果写入私有`.runtime/live-chain-<run_id>.json`；失败时检查报告中的阶段与cleanup状态。它使用协议程序和合成图片，不等同于真实App包、设备固件或4G验收。

### 8.3 前端验证

```bash
cd /root/workspace/Risk_incident_platform/frontend
source /opt/miniforge3/etc/profile.d/conda.sh
conda activate riskweb
npm test
npx vue-tsc --noEmit
```

只有需要构建产物时执行`npm run build`，输出`frontend/dist/`。当前开发入口仍由Vite提供；构建成功不等同于完成正式部署或浏览器业务验收。各验证工具与数据保留规则见[测试说明](docs/TESTING.md)。

## 9. 日常开发、升级与停止

- **改后端代码**：修改 `backend-java/src`，运行 `bash scripts/java_backend.sh build` 并验证，再用 `./start.sh restart-backend` 发布。服务从私有独立 JAR 运行，构建不会覆盖运行文件；发布失败恢复原 JAR。重启后设备重新确认会话，旧运动不自动续跑。接口和功能对比见 [Java 后端兼容说明](backend-java/README.md#与原-python-后端的接口功能对比)。
- **改前端代码**：Vite热更新；修改`.env.local`或启动参数后重新启动前端。
- **更新后端依赖**：维护 `backend-java/pom.xml`，执行 `bash scripts/java_backend.sh build`；原 Python 回退环境才使用 `backend/requirements-dev.txt`。
- **更新前端依赖**：在riskweb、`frontend/`执行`npm ci --include=optional`，依赖按该目录的package-lock安装。
- **数据库升级**：先停止业务写入并备份，执行 `bash scripts/java_backend.sh migrate` 和 `bash scripts/java_backend.sh check` 后重启。迁移保留原 Alembic 历史及全部业务数据，运行时不自动执行 DDL。
- **停止项目**：先完成现场交接/停车，再运行`./stop.sh`关闭前后端及数据库；只停应用时用`./stop.sh --keep-db`。分别启动的前台服务也可按Ctrl+C停止，后端退出时8082、8083/UDP视频及独立接收器一并停止。
- **源码转移**：可在riskplatform运行`python scripts/package_migration_source.py`生成源码包及校验文件；私有`.env`、地图配置和数据库备份单独安全转移。复制源码不等于迁移数据库。

Python缓存、覆盖率报告及`frontend/dist/`可重新生成；`.runtime/`中的日志和已结束测试报告可按需清理。`.runtime/java-releases/`及版本选择文件用于运行和失败恢复，不可当作临时文件删除；保留正在运行及回退需要的版本。测试源码、夹具、数据库迁移、私有配置和`backups/`不属于测试残余。`seed_phase4.py`及场景模拟器会保留演示业务数据，日常复验优先使用回滚测试或自动清理的链路脚本。

## 10. 仅限新空白机器：首次安装

本节用于Ubuntu 22.04、Linux x86_64、具备root权限的新宿主机。先将源码放到`/root/workspace/Risk_incident_platform`。已有环境或数据库的当前服务器不要重复执行。

### 10.1 准备Miniforge与基础工具

准备`curl`、CA证书和`rsync`，按[Miniforge官方安装说明](https://github.com/conda-forge/miniforge#install)获取Linux x86_64安装包：

```bash
apt-get update
apt-get install -y curl ca-certificates rsync
curl --fail --location --output /tmp/Miniforge3-Linux-x86_64.sh \
  https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-x86_64.sh
sha256sum /tmp/Miniforge3-Linux-x86_64.sh
```

将输出与[对应发行版本](https://github.com/conda-forge/miniforge/releases)的SHA256核对一致，再安装：

```bash
bash /tmp/Miniforge3-Linux-x86_64.sh -b -p /opt/miniforge3
source /opt/miniforge3/etc/profile.d/conda.sh
```

若`/opt/miniforge3`已存在，先确认已有安装，不覆盖安装目录。

### 10.2 创建三个Conda环境

```bash
cd /root/workspace/Risk_incident_platform
bash scripts/setup_conda.sh
```

该脚本创建riskplatform/riskweb/riskdb，安装Python依赖、前端锁定依赖和CSS原生编译器；**不启动服务，不迁移数据库**。已有同名环境时不要重复创建，使用第9节的依赖更新流程。

### 10.3 创建原生数据库与私有配置

```bash
source /opt/miniforge3/etc/profile.d/conda.sh
conda activate riskplatform
unset DATABASE_URL SECRET_KEY TEST_DATABASE_URL
python scripts/setup_native_database.py
```

脚本需要root：创建riskdb系统用户、PostgreSQL数据目录及systemd服务，建立risk_incident数据库和PostGIS，并生成随机数据库密码与JWT密钥到根`.env`。

**不要提前复制`.env.example`为`.env`，也不要先运行`init_local_env.py`。** 数据库初始化脚本会自行生成配置；遇到已有`.env`、数据目录或服务配置会拒绝覆盖，应先核对已有安装，而不是删除这些文件强行重试。

### 10.4 迁移并设置管理员

```bash
bash scripts/setup_java.sh
bash scripts/java_backend.sh build
bash scripts/java_backend.sh migrate
bash scripts/java_backend.sh check
```

当前兼容迁移头为`0012_binding_secret`，20张业务表，另有 Java 校验历史表。随后按第2～3节启动服务和SSH转发，再按第4.2节在Web创建首位管理员；也可在启动前执行 `bash scripts/java_backend.sh init-admin`。继续第5～8节配置地图、接入设备/App并验证业务。

根`.env`和`frontend/.env.local`为私有配置，使用0600权限；应用读取文件，不需要在Shell中`source .env`。数据库文件位于`/var/lib/risk-incident-platform/pgdata`，备份位于`backups/`。

## 11. 数据库备份与恢复演练

以下命令针对本项目原生数据库，在**服务器root终端**执行，使用riskdb系统账号通过本机Unix socket认证，无需把数据库密码写入命令行。数据库服务保持运行。

### 11.1 生成备份和校验文件

需要获得应用一致的维护快照时，先停止前后端和外部写入，再运行：

```bash
cd /root/workspace/Risk_incident_platform
(
  set -euo pipefail
  umask 077
  mkdir -p backups
  chmod 700 backups
  backup_stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  backup_file="backups/risk-incident-${backup_stamp}.dump"
  runuser -u riskdb -- /opt/miniforge3/envs/riskdb/bin/pg_dump \
    --host=/var/lib/risk-incident-platform --port=5433 --username=riskdb \
    --format=custom --dbname=risk_incident > "$backup_file"
  test -s "$backup_file"
  sha256sum "$backup_file" > "${backup_file}.sha256"
  sha256sum --check "${backup_file}.sha256"
  printf '备份完成：%s\n' "$backup_file"
)
```

备份包含业务数据及密码哈希等私有记录，保持私有保存。根`.env`、地图配置、源码及版本信息另行备份；dump文件不会备份这些配置文件。

### 11.2 在独立空库验证恢复

先将下方`restore_file`替换为第11.1节生成的实际备份路径；使用同目录原校验文件。命令新建独立演练库，恢复并查询迁移/表结构，成功后删除该演练库，**不覆盖现有risk_incident库**。

```bash
cd /root/workspace/Risk_incident_platform
(
  set -euo pipefail
  restore_file="backups/替换为实际备份文件名.dump"
  restore_db="risk_incident_restore_check_$(date -u +%Y%m%dT%H%M%SZ)"
  test -f "$restore_file"
  sha256sum --check "${restore_file}.sha256"
  printf '本次独立恢复演练库：%s\n' "$restore_db"
  runuser -u riskdb -- /opt/miniforge3/envs/riskdb/bin/createdb \
    --host=/var/lib/risk-incident-platform --port=5433 --username=riskdb \
    --owner=risk_user --template=template0 "$restore_db"
  runuser -u riskdb -- /opt/miniforge3/envs/riskdb/bin/pg_restore \
    --host=/var/lib/risk-incident-platform --port=5433 --username=riskdb \
    --dbname="$restore_db" --clean --if-exists --exit-on-error --single-transaction \
    < "$restore_file"
  runuser -u riskdb -- /opt/miniforge3/envs/riskdb/bin/psql \
    --host=/var/lib/risk-incident-platform --port=5433 --username=riskdb \
    --dbname="$restore_db" --no-psqlrc --set=ON_ERROR_STOP=1 \
    --command="SELECT version_num FROM alembic_version;" \
    --command="SELECT count(*) AS public_tables FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE';"
  runuser -u riskdb -- /opt/miniforge3/envs/riskdb/bin/dropdb \
    --host=/var/lib/risk-incident-platform --port=5433 --username=riskdb "$restore_db"
)
```

若中途失败，脚本停止并保留已打印名称的演练库用于排查；确认后仅按该精确库名清理。正式替换运行库属于单独的数据恢复操作：先停止全部写入、保留当前备份，在隔离库核对业务数量及关键记录后，再安排切换，不能直接对现有库照抄覆盖。

## 12. 常见问题与排查顺序

| 现象 | 检查与处理 |
| --- | --- |
| 8080网页打不开 | 确认前端终端仍运行、服务器8080到电脑8080的转发有效，再检查8000/8080 health |
| 打开8080却进入8081 | 检查本地转发端口和旧标签页，项目Vite使用strictPort，不会自行换端口 |
| Web打开但接口502或连接失败 | 查看后端终端和数据库服务，分别检查8000 health及数据库验证 |
| 首次配置提示需要本机地址 | 通过SSH转发后的127.0.0.1:8080访问；刷新页面；已有账号改为登录 |
| 8000正常、8082不通 | 查看8082端口占用及后端业务启动错误；核对是否禁用BUSINESS_GATEWAY_ENABLED |
| 本机8082通，手机/4G不通 | 从外部网络检查公网health，再核对服务器IP、安全组和8082/TCP规则；手机127.0.0.1需相应转发 |
| 设备始终离线 | 检查固件SERVER_URL、编号/类型、启用状态和exchange响应；等待首次会话确认及下一次状态 |
| 绑定400或409 | 核对真实绑定码、master_cone类型、账号密码和当前归属；管理员交接后重试 |
| 指令202但设备没有完成 | 按command_id查看exchange是否下发、设备event回执和过期/拒绝原因，不把queued当完成 |
| 拍照/灯光按钮不可用 | 先停车并禁用控制，等待上传结束，确认相机或灯光能力已上报 |
| 视频无画面或图片401 | 确认视频已启用、相机在线且有完整JPEG；App图片/视频请求携带Bearer |
| 地图或搜索不可用 | 核对Web端Key、安全密钥、白名单和网络；修改配置后重启Vite，详见地图文档 |
| 快照未成为公开风险 | 核对真实图片、有效坐标及车道；本人pending候选须经Web激活，查询还受实际半径过滤 |
| 解绑后不能再操作原设备 | 属于归属权限生效，需按实际交接重新绑定；解绑不会恢复普通账号全局权限 |
| 调试记录重启后消失 | 调试缓冲在内存中；需要留存时保存脱敏证据，业务记录和持久化照片另在数据库 |

查看占用端口时，在服务器执行：

```bash
ss -lntp '( sport = :8000 or sport = :8080 or sport = :8082 )'
ss -lunp '( sport = :8083 )'
```

先确认进程身份和所属项目，不直接结束未知程序。数据库服务状态用`systemctl status risk-platform-db --no-pager`，前后端错误优先查看各自运行终端。

## 项目结构与详细文档

| 目录 | 内容 |
| --- | --- |
| backend-java | Java / Spring Boot 业务实现、版本化 SQL、协议契约和测试 |
| backend/app | 原 Python 实现，供兼容基准与回退 |
| backend/alembic | 原数据库迁移历史，保留用于核对和回退 |
| frontend/src | Vue页面、组件、地图和数据服务 |
| scripts | 环境准备、启动、账号、数据库及联调工具 |
| tests / frontend/tests | 自动化回归与必要夹具 |
| deploy | 原生数据库systemd服务、源码同步规则、HTTPS示例 |
| docs | 当前开发、业务和验证说明 |
| backups / .runtime | 私有数据库/源码备份，以及可按需清理的本地运行输出 |

- [文档索引](docs/README.md)：全部当前说明。
- [Java 后端](backend-java/README.md)、[业务联调](docs/BUSINESS_INTEGRATION.md)、[端口调试](docs/BUSINESS_INTEGRATION.md#web查看整个链路)、[测试与验证](docs/TESTING.md)。
- [Web绑定管理](docs/WEB_DEVICE_BINDINGS.md)、[原有Device Token接入](docs/WEB_DEVICE_BINDINGS.md)、[地图配置](docs/WEB_MAP_AMAP.md)。
- [平台结构与能力说明](introduce.md)、[系统数据链路图](docs/系统数据链路图.md)。
- 原始设计与对端依据：[整体方案](整体方案设计.md)、[设备接口](设备端联调接口说明文档.md)、[新版App JSON接口](APP接口请求响应JSON文档.md)。

原始接口文档保留对端示例；实际使用8082、真实鉴权、master_cone类型及当前云端处理约定，不沿用Mock的默认账号、任意绑定码或虚构设备/视频。正式HTTPS、多组织隔离、多副本及长期稳定性属于后续部署验收范围。

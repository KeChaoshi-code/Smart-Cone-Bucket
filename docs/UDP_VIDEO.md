# 设备—云平台—App UDP 视频接入

设备→云平台使用SCU1/UDP，云平台→App使用SPV1/UDP，当前接入、鉴权和报文约定统一维护在本文。云端只转封装已校验的真实JPEG，不生成替代画面。控制、状态、绑定、任务、灯光、HTTP单帧抓拍、快照上传和媒体回放保持原接口；Web继续使用原有鉴权MJPEG。App旧HTTP实时流入口返回404。

## 入口与启动

| 链路 | 入口 | 说明 |
| --- | --- | --- |
| 设备控制、状态与快照 | TCP 8082 | `/device/exchange`、`/device/image` 保持原格式 |
| 设备实时视频上传 | UDP 8083 | 72 字节 SCU1 头＋最多 1000 字节 JPEG 分片 |
| 云平台向App发送视频 | UDP 8082 | 与业务HTTP同号，sub/hb/unsub及24字节SPV1帧头 |
| Web 管理及视频预览 | TCP 8080 | 浏览器保持原入口，后端将完整 JPEG 输出为原有鉴权 MJPEG |

运行项目根目录 `./start.sh`，现有单 worker 后端会同时启动业务HTTP、设备UDP8083和App UDP8082视频监听，不需要独立视频服务、Docker、新数据库表或额外依赖。`./stop.sh` 或后端退出会释放 UDP 监听。开发热重载会清空视频缓存，设备仍按原规则重新确认云端会话，旧运动不会自动恢复。

默认 `VIDEO_UDP_HOST=0.0.0.0`、`VIDEO_UDP_PORT=8083`；可在根目录私有 `.env` 配置，修改后重启后端。`BUSINESS_GATEWAY_ENABLED=false` 会一并停用业务 HTTP 与 UDP 视频。端口占用时保留 HTTP 控制服务，Web 视频统计的 `receiver.error`或`app_udp.error`显示原因，不抢占其他进程。

设备将 SCU1 数据报发往服务器实际 IP 的 UDP 8083，不能发往 `0.0.0.0`，也不能把旧 SCV0 HTTP 包发送到 UDP 端口。当前服务器示例为 `47.108.26.28:8083`。服务器防火墙和云安全组均须允许 **UDP** 8083；TCP 放行和普通 SSH `-L` 不能替代 UDP 网络通路。

## 现场操作

1. 管理员按原流程登记真实 `master_cone` 设备，设备通过 TCP 8082 连续完成 HTTP 会话确认。平台支持已登记且启用、编号符合 SCU1 长度要求的主桶；未知设备及从桶视频不接入。
2. 设备状态应上报 `video_transport="udp"`、`video_capable=true`、`camera_online=true`，并可上报 `video_udp_port`、`video_udp_ready`、`video_sent_frames` 等诊断字段。
3. Web 打开“联调中心 → 设备控制 → 视频与快照”，点击“开启预览”。原 `/device/exchange` 响应继续用 `video.enabled` 控制启停；声明 UDP 的固件收到 `frame_interval_ms=100`，旧 HTTP 固件保持 1000。实际帧率取决于相机、4G 及设备调度，100ms 不保证 10fps。
4. 查看画面下方的 UDP 监听、收包、完整帧、丢帧、无效包和过期包统计。只有收到新鲜完整帧才显示绿色实时指示，相机在线或视频 HTTP 200 均不代表云端收到了画面。
5. “消息链路”选择 **8083 · 设备视频 UDP** 或“全部业务端口”，可按设备编号查看已通过校验的完整帧摘要，包含设备编号、启动会话、设备帧号、字节数、估计年龄和累计收帧统计。每设备每秒最多一条摘要，不记录 JPEG 负载，不为每片发送 ACK。完整统计以设备控制页为准。
6. 点击“停止预览”会丢弃未完成帧并清空画面缓存。更换设备启动会话、平台重启、解绑或停用后，旧视频包不能恢复旧画面。UDP 包不会刷新 HTTP 在线时间、请求序号或运动许可；超过 8 秒未有有效 HTTP 状态时不再接收该会话的视频。

浏览器不能直接接收原始 UDP 数据报，因此 Web 保持原 MJPEG 预览及视频 Cookie/Bearer 鉴权。快照`/device/image`、App HTTP图片接口保持原鉴权方式；App实时流改为UDP，使用订阅target中的token鉴权。

## App订阅与收包

App的业务HTTP地址保持`http://47.108.26.28:8082`，实时视频地址为：

```text
udp://47.108.26.28:8082/api/v1/device/video/stream?device_code=CONE-M-001
```

8080是当前Web入口；App文档中的默认8080是Mock示例，本项目按现有业务地址使用8082/TCP与8082/UDP，不要求迁移HTTP端口。UDP地址是App自己的订阅描述，不能在浏览器或curl里直接打开。

1. App正常登录，取HTTP登录响应中的`token`/`access_token`，在UDP `sub.target`的query里加入`token`。正式云端要求该参数，不接受免登录订阅、云平台Web令牌或其他用户设备；可使用现有App access token，过期时刷新后重新订阅。当前不新增文档未定义的短期流token签发接口。
2. 从同一UDP套接字发送`sub`，`target`仅使用`/api/v1/device/video/stream?...`，不包含`udp://host:port`。`cid`为随机字符串。有效订阅会在设备在线、相机可用且归属验证成功后开启原有视频开关，不下发运动指令。
3. 收到`ack`后再处理二进制帧。`format=image/jpeg`，`sid`为随机u32，`fps`为云端发送上限（1–10），不是对4G收帧率的保证。JPEG保持原尺寸，不做每观看端重复解码；`w`请求接受但不缩放，ack.w读取已有JPEG真实宽度，第一帧尚未到达时为0。
4. SPV1按大端`!4sBBIIIHHH`编码：24字节头，payload最多1176，每包最多1200。`frameId`来自每设备完整帧计数并按u32取模，不使用时间戳；每个观看端各自sid，帧内容共享。只发送新鲜真实帧，不重复用旧帧维持假帧率。
5. 每2秒发送`hb`，离开页面发送`unsub`；6秒无心跳清理。同一来源IP、端口及cid重试保持sid；换cid替换旧会话，同cid不能换设备或身份。心跳和退订必须来自原套接字，知道sid不能替其他来源续订或取消。
6. 总会话最多64、同来源IP最多8，鉴权并发和控制报文也有上限。每秒复核用户、App登录会话、设备归属、设备/相机在线及视频开关；凭证到期立即停止，解绑/停止的缓存代次变化在下一发送轮次生效。数据库检查的授权缓存最多1.5秒，检查超时不继续发送；UDP心跳不能延长JWT或设备HTTP在线期。
7. 取消最后一个App会话会停止该设备的App扇出并释放分片缓存。它不关闭可能仍供Web使用的设备全局预览开关；需停止设备采集时沿用原HTTP `video/stop`或Web“停止预览”。

```json
{"v":1,"t":"sub","cid":"replace_random_cid","target":"/api/v1/device/video/stream?device_code=CONE-M-001&token=YOUR_APP_ACCESS_TOKEN&fps=10"}
```

成功后发送`{"v":1,"t":"hb","sid":收到的sid}`，退订发送`{"v":1,"t":"unsub","sid":收到的sid}`。示例token是占位符，不要把真实token写入文档、日志或命令行参数。错误按App文档返回JSON `err/status/error`，无权限403、过期401、不存在/无相机404、设备/相机离线503；不会返回黑帧充当成功。

设备列表、详情、状态以及有授权实时画面的风险`videoUrl`均使用`udp://`。风险照片和已录制录像继续HTTP(S)；没有真实可用视频或当前用户无设备权限时，风险`hasVideo=false/videoUrl=null`。

## App联调与网络

在“联调中心→消息链路”选8082，可查看App UDP订阅、退出、超时、错误与完整帧摘要，身份来自已验证用户。8083查看设备上行。两者均不会记录完整target、token或JPEG内容。设备控制页另显示`video.app_udp.running/port/sessions/error`；`frames_sent/datagrams_sent`是进程级累计转发量，重启后重置。

可用项目自带探针验证收到一帧，token会隐藏输入，不出现在命令行：

```bash
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/probe_app_udp.py \
  --host 47.108.26.28 --port 8082 --device-code CONE-M-001 \
  --output /tmp/cone-app-frame.jpg
```

探针按App协议重试订阅、校验SPV1并重组一帧，成功输出`Frame OK`后退订。`--output`可省略；指定时仅创建权限0600的新文件，已有文件不会覆盖。可用环境变量`RISK_APP_ACCESS_TOKEN`向自动化传递token，禁止把真实值提交到仓库。运行探针需要设备正在实际发送JPEG；没有上行帧时会明确超时，不使用模拟图补齐。

截至本次实施，业务进程已监听UDP8082，但系统UFW尚未添加8082/udp入站规则：自动审批拒绝了向全部公网来源放行的变更，需用户确认访问范围后再执行。外网App还需要云安全组允许对应来源的UDP8082，不能用TCP规则替代。待确认的规则可按以下二选一审核：

```bash
# 限定App实际公网出口IP或CIDR（替换占位符）
sudo ufw allow from <APP_PUBLIC_IP_OR_CIDR> to any port 8082 proto udp

# 只有明确确认允许公网App访问时，才采用全部来源规则
sudo ufw allow 8082/udp comment 'Risk platform App UDP video'
```

普通SSH `-L`和`adb reverse`仅转发TCP，不转发UDP。手机使用可直接到达服务器的真实IP；模拟器访问开发电脑使用其网络约定的地址。若`PUBLIC_GATEWAY_URL`配置反向代理地址，需要该地址的同号UDP端口也实际转发到业务UDP8082；HTTP代理本身不会转发UDP。

## 收帧规则与统计

二进制布局以[设备文档](../设备端联调接口说明文档.md)的 SCU1 表为准，Python 头格式为 `!4sBBH24s16sIIIIHHHH`，大端。设备编号最多 23 个 ASCII 字符并补零，`boot_id` 必须与最新成功 HTTP 会话一致，帧号在本次启动中递增，整帧 4–12288 字节，最多 13 片。

每台设备最多缓存一个未完成帧，允许乱序和相同重复片。更新帧到达会丢弃未完成旧帧；冲突重复片、元数据冲突、CRC32 错误或 JPEG 首尾错误均不发布。缺片超时不重传，只等待更新的帧。收齐且校验成功才更新现有共享 `FrameStore`，供 Web 和兼容 HTTP 媒体接口读取；不把视频写入数据库。

首片年龄加服务器等待最多 2000ms，后续分片可收紧剩余预算。`frame_age_ms` 包含发送端报告年龄与云端等待估计，不包含未知的 4G 单程时延，不表示真实曝光到屏幕的延迟。2 秒没有新完整 UDP 帧时 FPS 归零。

Web将该指标显示为“画面延迟（估算）”，表示最新画面的新鲜程度，断流时也会增加。另显示“通信延迟（RTT）”，使用设备上报的`http_rtt_ms`，包含HTTP网络往返和云端处理耗时。两者均不等于实测端到端视频延迟；无数据、设备离线或状态过期时不展示旧值充当实时测量。灯光运行状态、灯效及自检状态在Web中使用中文，原协议字段保持不变。

设备和App成功保存的JPEG快照均存储在PostgreSQL `gateway_media.content`（二进制）中，元数据在同表`image_metadata`，App快照记录通过`app_records.media_id`关联。当前数据库数据目录为`/var/lib/risk-incident-platform/pgdata`，不是独立JPG目录；实时视频最新帧仅在进程内存中缓存，不会自动存为快照或录像。

设备状态接口的 `video` 保留 `enabled/frames/fps/frame_age_ms`，增加 `transport`、`udp` 和 `receiver`：

| 字段 | 含义 |
| --- | --- |
| `udp.packets` | 可以识别到该设备的接收数据报数；不是完整帧数 |
| `udp.frames` | 通过整帧校验的 UDP 帧数 |
| `udp.dropped_frames` | 被新帧替代、冲突、校验失败、超时或失效的未完成帧数 |
| `udp.invalid_packets` | 可识别设备的格式、长度、元数据或校验错误数 |
| `udp.stale_packets` | 旧帧、已关闭帧、错误启动会话、预览未启用或 HTTP 会话过期的包数 |
| `receiver.running/port/error` | 云端实际 UDP 监听状态、端口和错误 |

统计在内存维护，服务重启或接收会话淘汰后重置，设备更换启动会话也重新统计。旧 `video_uploaded_frames` 是 HTTP 上传计数，`video_sent_frames` 只是设备完成本地发送的计数，均不能替代 `udp.frames`。没有合法设备编号的坏包不归属于任何设备，不会增加该设备计数。

## 排查

```bash
ss -lntp '( sport = :8082 )'
ss -lunp '( sport = :8082 or sport = :8083 )'
curl --fail http://127.0.0.1:8082/health
```

| 现象 | 排查方向 |
| --- | --- |
| `receiver.running=false` | 后端启动日志、UDP 端口占用、环境变量；不要启动第二套视频监听 |
| 设备已发送，云端该设备 `packets=0` | 目标 IP、UDP 8083、云安全组、设备编号/头格式是否正确；必要时在服务器抓包确认网络到达 |
| `packets` 增长但没有完整帧 | 丢片、整帧 CRC、JPEG 首尾、长度、年龄、当前 boot 与预览开关 |
| `stale_packets` 增长 | 旧 boot、已完成帧重发、HTTP 超时或预览已停止 |
| 完整帧增长但 Web 无画面 | 视频 Cookie/Bearer、预览连接和代理；刷新并重新开启预览 |

UDP8082和8083均已属于正式视频入口，不要用独立原始调试接收器占用它们。独立 UDP 测试应选择其他空闲端口，例如 18083；TCP/HTTP 的 8083 与 UDP 8083 是不同监听。

协议与本机 UDP 回归测试不能替代实车 4G 验收。需设备实际在线并开启预览后，确认云端 `udp.frames` 连续增长、Web 出现真实画面，再验收现场链路。

2026-10-21 18:10（Asia/Shanghai）现场只读状态与临时预览检查：主桶在线且相机在线，云端实际返回 `enabled=true`、`frame_interval_ms=100`，但设备连续18秒上报 `video_udp_ready=false`、`video_sent_frames=0`，云端收包0。检查后已恢复预览关闭。当前需设备端排查UDP套接字初始化与网络发送，不能据此宣称实车画面已打通；完整验证记录见[测试与验证](TESTING.md)。

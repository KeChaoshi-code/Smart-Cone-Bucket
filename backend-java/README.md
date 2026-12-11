# Java 后端

Java 21 / Spring Boot 4.2 模块化单体，直接实现业务。保留 Web、App、固件 HTTP / WebSocket / UDP 契约和 PostgreSQL / PostGIS 数据；原 Python 目录用于兼容基准、迁移来源与回退。

首次从 GitHub 拉取、使用自己的 PostgreSQL 和普通 Java/Node 环境时，请按 [快速开始](../docs/QUICKSTART.md) 生成私有配置、迁移数据库及创建管理员。下述 `start.sh` 运维入口对应原生 Conda/systemd 部署。

## 构建、启动与运维

在项目根目录执行：

```bash
bash scripts/setup_java.sh
bash scripts/java_backend.sh build
bash scripts/java_backend.sh check
./start.sh --backend java --no-browser
./start.sh status
```

工具和 Maven 缓存位于 `.tools/`，候选 JAR 位于 `backend-java/target/`。启动工具将 JAR 按 SHA-256 复制到私有 `.runtime/java-releases/`，从独立的只读文件运行。业务运行只需 Java 与 PostgreSQL / PostGIS；启停、发布脚本使用系统 Python 标准库，前端仍使用现有 `riskweb` 环境。原 `riskplatform` 环境只供兼容验证、旧运维工具和 Python 回退使用。

Java 代码修改后，先执行 `bash scripts/java_backend.sh build`，通过验证后执行 `./start.sh restart-backend`。构建只更新候选 JAR；发布前校验文件及数据库，双入口健康与就绪检查通过才保存版本选择，失败则用原 JAR 恢复后端。Web 和数据库保持运行。重启会短暂断开后端连接，需按现场控制要求安排时间。

`start` 和前台 `bash scripts/java_backend.sh run` 使用最近成功的发布文件，构建完成不会自动切换版本；没有发布记录时使用首次构建。`status` 显示运行版本的 SHA-256 前缀。项目 Maven 包装入口会阻止覆盖仍被 Java 进程使用的候选 JAR；旧启动方式直接运行 `target/` 时，先用 `restart-backend` 转入独立发布文件。失败恢复针对应用文件，不回退数据库迁移或外部配置。

源码使用统一的四空格 Java 格式。`bash scripts/format_java.sh` 格式化，`bash scripts/format_java.sh --check` 只检查；工具由 `setup_java.sh` 按固定版本及 SHA-256 安装。

| 命令 | 行为 |
| --- | --- |
| `bash scripts/java_backend.sh check` | 只读核对迁移头、字段类型/长度/可空性、空间类型/SRID、约束和索引 |
| `bash scripts/java_backend.sh migrate` | 带锁、事务与 SHA-256 校验的版本化 SQL 迁移 |
| `bash scripts/java_backend.sh init-admin` | 仅空账号表可用；交互输入密码，无终端时从标准输入读 JSON |
| `bash scripts/java_backend.sh sweep` | 执行一次告警扫描，不生成运动指令 |
| `bash scripts/backup_native_database.sh` | 当前原生库的私有 PostgreSQL 备份和校验文件 |
| `./start.sh switch-backend --to java` | 检查后仅切换后端，失败自动恢复原后端 |
| `./start.sh switch-backend --to python` | 回退原后端，保留 Web、数据库及业务数据 |
| `./start.sh restart-backend` | 仅重启当前类型的后端；Java 发布最新构建，失败恢复原 JAR |
| `./stop.sh --keep-db` | 停止本项目应用，保留数据库 |

启停工具只管理带有项目标识的 Java 服务及原 Uvicorn 服务，不按端口杀进程，也不把随机端口的测试 JVM 当成正式服务。最近成功启动/切换的类型保存在私有 `.runtime/backend-choice`，可用 `--backend` 或 `RISK_BACKEND` 明确覆盖；没有历史选择时默认 Java。

## 入口与配置

| 入口 | 默认地址 | 用途 |
| --- | --- | --- |
| 管理 HTTP / WebSocket | `127.0.0.1:8000` | Web 管理、设备控制台、业务观察 |
| 业务 HTTP / WebSocket | `0.0.0.0:8082` | App、固件与媒体访问 |
| 设备 UDP | `0.0.0.0:8083` | SCU1 视频接收、CRC 校验和组帧 |
| App UDP | `0.0.0.0:8082` | SPV1 鉴权订阅、保活与视频转发 |

两个 Spring HTTP 子上下文共享一个 JVM 的业务服务、事务、运行会话、WebSocket 与视频缓存。同名路径保持各自入口的响应约定；App 和固件继续使用 8082，Web 继续使用 8080 的同源代理。

保留根 `.env` 的 `DATABASE_URL`、`SECRET_KEY`、`BINDING_CODE_KEY`、`PUBLIC_GATEWAY_URL`、`BUSINESS_GATEWAY_ENABLED/HOST/PORT`、`VIDEO_UDP_HOST/PORT`、`WS_ALLOWED_ORIGINS`、`API_DOCS_ENABLED` 和 `ALARM_*`。环境变量覆盖文件值；不执行 dotenv 内容。数据库 URI 中的 SSL 与常用连接参数保留，未知或重复参数明确拒绝。

隔离环境可设置 `RISK_MANAGEMENT_HOST/PORT`、`RISK_BUSINESS_HOST/PORT`、`RISK_DATABASE_SCHEMA` 与 `RISK_UDP_ENABLED`。默认 schema 为 `public`；每个业务连接都验证目标 schema 含完整业务表，避免错误的隔离配置回落到 `public`。

`/health` 只检查 HTTP 进程存活；`/ready` 在全部启用的 HTTP/UDP 监听成功且数据库迁移头正确后返回 200，启动未完成或数据库不可用时返回 503。Swagger `/docs`、ReDoc `/redoc`、`/openapi.json` 保留原文档开关及两个入口各自的契约。

## 与原 Python 后端的接口、功能对比

| 范围 | 兼容情况 |
| --- | --- |
| 路径、方法和入口 | 原 154 项运行时路由声明均保留，没有删除或改名；Web 8080 代理、管理 8000、App/设备 8082、SCU1 UDP 8083 和 SPV1 UDP 8082 保持原端口 |
| 新增接口 | 两个 HTTP 入口增加运维用 `GET /ready`；200 为 `{"status":"ready"}`，503 为 `starting` 或 `unavailable`，已补入各入口 OpenAPI |
| 账号和数据 | 原 scrypt 密码、JWT/App 会话、Fernet 绑定码、用户、设备绑定和业务记录继续使用；迁移不要求重新注册、修改密码或重新绑定 |
| 主从坐标代报 | 继续 `POST /api/v1/device/position`，字段及 WGS84/GCJ-02 约定不变；新样本 201、重复 200、冲突 409；不更新设备心跳。`/api/v1/device/status` 仍是 GET 查询，不是坐标上报入口 |
| 控制、作业与告警 | 布设/回收、接力、距离协同、人工干预、取消、停车确认、三角牌、风险事件和告警保留原业务规则；取消任务仍与设备确认停车分开记录 |
| 视频与实时通知 | JPEG/MJPEG、SCU1/SPV1、WebSocket、绑定范围与退出撤权规则保留；需要 Android/固件现场验收实际网络和运动表现 |
| 校验和错误响应 | 修复迁移中 Web/适配层状态混用：Web 请求体校验 422 / `VALIDATION_ERROR`，App及固件请求体校验 400 / `bad_request`；查询参数校验与业务错误按各自规则返回。恢复 Web/App 401 的 `WWW-Authenticate: Bearer`，405 提供 `Allow` |
| 时间精度 | 与旧 Python 一致，小数秒超过 6 位时截断为微秒，再比较、生成幂等指纹和入库；避免 PostgreSQL 舍入使相同采样时刻误覆盖当前位置 |
| 启动与更新 | Python 热重载改为 Java 构建、检查及显式发布；运行 JAR 与构建目录隔离，失败可恢复原应用文件 |

正常业务请求不需要因为 Java 迁移修改 App 的 URL 或增加字段。错误中文文案、JSON 字段顺序及 `error.details` 不逐字复刻 Pydantic 的逐字段诊断；客户端应按 HTTP 状态和业务错误码处理错误，原生固件继续读取其直接字符串 `error`。接口存在性检查不等于所有输入组合的行为证明，关键流程以集成测试和现场验收为准。

## 业务与一致性

- `api`：入口分离、请求校验、错误契约、认证和响应适配。
- `domain`：账号、事件、登记与绑定、位置代报、三角牌、锥桶作业、告警、App 任务与记录。
- `gateway`：设备会话、序号与回执、指令队列、顺序接力、距离协同及人工干预状态机。
- `media`：JPEG 分片、SCU1 收帧、SPV1 转发、HTTP 预览与媒体权限。
- `realtime` / `diagnostics`：提交后通知、有界 WebSocket 队列、脱敏业务链路及独立调试接收器。
- `persistence` / `security` / `audit`：参数化 JDBC、显式事务、迁移检查、兼容认证与审计。

连接池由 HikariCP 管理，事务按用户、设备、业务对象的顺序加锁；回执、任务状态和 ACK 同事务提交，广播和视频权限在提交后更新。后台每 30 秒扫描真实测量生成告警，人工干预权限每 100 ms 检查。

保留 scrypt 密码、HS256 JWT 与 Fernet 绑定码，不需要重设现有密码。设备在线窗口为 8 秒，按住控制为 1500 ms，App 人工权限为 800 ms；重启改变控制会话，旧指令与迟到回执不能恢复已取消任务。

主从实际位置、心跳、回执、人工核验各自独立。App 代报坐标统一入库 WGS84，不更新设备心跳；UDP 视频不更新心跳；任务取消与实际停车确认分别记录。没有测量、图像或回执时不生成对应结果。

## 数据迁移与回退

原 12 版 Alembic 迁移保存在 `src/main/resources/db/migration/`，对应原迁移头 `0012_binding_secret`。Java 运行时不自动执行 DDL。首次安装需先由数据库管理员安装 PostGIS 并创建数据库及目标 schema，再执行 `migrate`。

已有库先备份、执行 `check`，然后执行 `migrate` 登记校验历史。已有正确结构只增加 `risk_schema_history`，不重建业务表或修改用户密码、设备绑定及记录。旧版迁移头可按顺序升级；未知版本、校验和变化或结构不匹配会失败，事务回滚。保留 `alembic_version`，使 Python 回退仍可读取同一数据结构。

```bash
bash scripts/backup_native_database.sh
bash scripts/java_backend.sh check
bash scripts/java_backend.sh migrate
./start.sh switch-backend --to java
```

切换会短暂断开后端连接，设备按既有失联保护停车；重连后使用新的控制会话，不自动续跑旧运动任务。数据库备份、旧后端、迁移历史与私有配置保留，待现场验证完成后再决定归档。

## 验证

```bash
bash backend-java/mvnw -B package
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/verify_java_core.py
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/verify_java_foundation.py
python3 -B -m unittest discover -s tests -p test_project_lifecycle.py
```

构建包含跨 Python/Java 密码、JWT、Fernet、浮点数/Unicode 幂等指纹、坐标转换、SCU1 二进制、布设路线及接口检查，并生成 `target/route-coverage.json`。原有 154 个运行时接口契约已全部实现；接口存在仍需结合行为验收。

foundation 在本机数据库新建随机临时 schema，用真实 Java SQL 初始化并验证新建、升级、旧库接管、校验失败、管理员初始化、HTTP、PostGIS、WebSocket、SCU1/SPV1 UDP、调试端口及告警，结束时删除测试 schema；不控制已有实车。兼容契约和迁移来源可通过以下命令重新导出：

```bash
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/export_java_compatibility.py
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/export_java_schema.py --check
```

软件回归和协议模拟不能代替 Android 安装包、固件、真实 GPS、主从无线链路与停车表现的现场验收。测试结果见 [验证说明](../docs/TESTING.md)。

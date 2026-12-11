# 测试与验证

自动化测试源码保留在`tests/`和`frontend/tests/`，JPEG夹具`tests/fixtures/business-chain.jpg`由真实端口脚本使用。历史阶段报告、一次性排查日志和旧执行JSON不再保留；需要原始证据时重新运行对应命令。

## 常用命令

Java 后端的直接验收入口：

```bash
bash backend-java/mvnw -B package
bash scripts/java_backend.sh check
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/verify_java_core.py
/opt/miniforge3/envs/riskplatform/bin/python -B scripts/verify_java_foundation.py
```

core 在随机端口验证双入口、文档与认证门禁；foundation 在随机临时 schema 中使用真实 Java SQL 初始化，验证迁移、账号、业务状态机、HTTP / WebSocket、UDP 视频、调试端口和告警，并自动清理。两者不控制已有实车。下述 `revalidate_phases.py` 和 `verify_business_chain.py` 检查原 Python 实现，作为兼容基准保留，不能代替 Java 验收。

在项目根目录激活后端环境：

```bash
source /opt/miniforge3/etc/profile.d/conda.sh
conda activate riskplatform
export PYTHONDONTWRITEBYTECODE=1
python scripts/verify_database.py
python scripts/revalidate_phases.py
python scripts/verify_runtime.py
python scripts/verify_business_chain.py
```

- `verify_database.py`：真实PostgreSQL/PostGIS结构与迁移核对。
- `revalidate_phases.py`：完整后端回归，包含真实数据库/API用例，要求无跳过；数据库测试使用回滚夹具。
- `verify_runtime.py`：只读检查8000/8080的服务身份、页面、API代理和WebSocket鉴权；前后端需已运行。
- `verify_business_chain.py`：只运行App/设备业务链路的真实库回滚用例，不驱动正在运行的实车。

一键启停的进程归属、父子进程识别、PID复用、端口冲突及浏览器命令测试：

```bash
python -B -m unittest discover -s tests -p test_project_lifecycle.py
python -B -m unittest discover -s tests -p test_java_artifact.py
```

上述进程归属测试不启停真实服务；手动启停会中断连接，应先完成现场交接。

前端在`frontend/`执行：

```bash
source /opt/miniforge3/etc/profile.d/conda.sh
conda activate riskweb
npm test
npx vue-tsc --noEmit
npm run build
```

类型检查不生成构建文件；`npm run build`会生成可重新创建的`frontend/dist/`，只在需要构建时执行。

## 当前运行服务的链路验证

先按 [Java 后端说明](../backend-java/README.md) 启动后端、Web及数据库，然后运行：

```bash
python scripts/verify_live_business_chain.py
```

脚本只面向固定的本机8080/8082及本项目原生开发库，以唯一`CHAIN-TEST-...`编号创建临时设备和3个账号。登录、绑定、控制、回执、图像、风险核验和实时通知走真实HTTP/WebSocket，独立数据库读取核对持久化。结束后按精确ID清理临时账号、设备、事件和关联数据，不操作已有实车。

结果写入私有`.runtime/live-chain-<run_id>.json`，含检查、HTTP状态、trace_id、脱敏请求/响应及清理结果。失败退出非零；若清理失败，报告保留准确测试资源ID。不要仅按名称或编号前缀批量删除数据库记录。

此脚本使用协议程序和合成JPEG模拟App/设备；不是Android安装包、固件、4G或真实摄像头验收。`simulate_triangle.py`、`simulate_cones.py`、`seed_phase4.py`等演示工具会保留演示数据，日常回归优先使用回滚测试或自动清理的链路脚本。

## 最近一次验证摘要

2026-12-11 GitHub 首次发布及全新检出验证结果：

| 项目 | 结果与范围 |
| --- | --- |
| Java 构建 | 30 项测试全部通过；原 154 项路由无缺失，两个 HTTP 入口只新增 `GET /ready`；补验微秒时间、Web/App 校验状态、401/405 响应头，原 OpenAPI 仅增加就绪接口 |
| Java 隔离集成 | 239 项检查全部通过；包含真实 SQL 新建、升级、旧库接管、校验失败、管理员初始化、App 控制、位置、布设、WebSocket、SCU1/SPV1 UDP、MJPEG、调试、告警；新增 6/9 位小数秒幂等、截断入库及同一微秒不覆盖坐标，测试 schema 已清理 |
| Java 已上线服务闭环 | 55 项检查通过；覆盖 Web 8080 / App 8082、WebSocket、控制/回收/分段、图像/视频、风险发布撤回、鉴权退出和调试脱敏；精确清理 3 个测试账号、1 台模拟设备和2条事件，报告在私有 `.runtime/live-chain-f26a6302b14945d1.json` |
| 项目启停、发布与回退 | 21 项用例通过（启停 15、发布文件 6）；覆盖进程归属、PID 复用、依赖检查失败不停止服务、重启失败恢复原 JAR、SHA-256、构建与运行文件隔离、符号链接拒绝及发布选择持久化 |
| Java 无数据库检查 | 随机端口验证两入口健康、Web 422/App 400、Bearer/Allow 响应头、就绪接口文档及数据库不可用时 503 |
| 原 Python 兼容基准与项目运维 | 首次发布 `8e07abf` 的全量基准 410 项全部通过，零失败、零跳过；后续仅修改安装/配置和 Web 代理，新增检查见下面独立行 |
| 原 Python App/设备/PostGIS 专项 | 97项全部通过，包含在原实现兼容基准中，覆盖位置代报、主从协同、离线取消、失联从桶、迟到回执、权限、请求序号和提交失败回滚 |
| 前端 | 全新克隆、空 npm 缓存、公开源安装后 131 项全部通过，Vue类型检查及Vite构建通过；新增默认/自定义管理后端代理及拒绝含凭据的代理 URL，保留控制与取消页面回归 |
| 运行入口 | 8000/8080/8082健康、Web深层页面、API代理、WebSocket鉴权及更新后的页面源码读取通过 |
| GitHub 上传范围 | 仅提交源码、文档、配置模板及测试夹具；排除真实配置、密钥、数据库备份、依赖和运行产物；暂存区 12 份 SQL 的 SHA-256 与迁移清单一致，Git 行尾规则保留生成资源原始字节 |
| 全新检出构建 | 从 GitHub 独立克隆，不含 `.env`、`.tools` 或依赖目录；JDK 从官方新下载并核验 SHA-256，用已下载安装包完成安装；Maven 在空缓存和空用户设置下从公开源构建，30 项 Java 测试通过 |
| 首次配置与安装完整性 | 配置生成 4 项检查、篡改 JDK 包拒绝检查 1 项通过；私有 URL 不回显、文件0600、已有配置不覆盖，无效 URL 不落盘 |
| 全新数据库与启动 | 另建 PostgreSQL 集群、PostGIS、账号、密钥及随机端口，16 项检查通过：迁移、首位管理员、双 HTTP/UDP 就绪、Web/App 登录、无地图密钥启动、Web 代理及空间事件入库；结束后清理测试进程、集群和私有配置，未使用生产库 URL |

测试使用隔离 schema、事务回滚夹具或唯一且自动清理的模拟设备，未向已有实车发送控制指令。新版已通过 `restart-backend` 发布到独立 JAR，前端 PID 保持原样；构建入口已实际验证会拒绝覆盖旧启动方式正在使用的 JAR。旧阶段通过数量、旧迁移头和历史设备状态不再保留；当前行为以代码和重新运行的验证结果为准。停车任务规则见[停车与取消未完成任务](BUSINESS_INTEGRATION.md#主从任务与停车取消)。

## 外网与实机验收

App和设备使用服务器实际可达地址的8082入口；视频另需设备UDP8083与App UDP8082可达。当前归属、在线状态、固件能力和公网放行情况需实时核对，不能以历史快照代替。

现场需验证真实GPS、停车、断链或重启不续跑、主从无线链路、摄像头、4G网络和运动表现。软件回归通过不代表实车或手机已完成验收。检查方法见[设备与App接入指南](../README.md#6-设备与app接入8082)、[UDP视频接入](UDP_VIDEO.md)和[人工干预联调](BUSINESS_INTEGRATION.md#主从任务与停车取消)。

## 生成物管理

Python缓存、测试缓存、覆盖率报告及`frontend/dist/`可重新生成，清理时保留源码、夹具和迁移。`npm run build`可重建前端产物；日常Vite开发入口直接使用源码。

`.runtime/`可能包含调试数据，保持私有权限，只清理已结束且不再需要的输出；正在写入的日志和生命周期锁保留。`backups/`、根`.env`、`frontend/.env.local`、已安装依赖及Conda环境不作为临时文件清理。原始需求、对端协议及当前App交接文档保留。

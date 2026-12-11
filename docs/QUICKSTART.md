# 从 GitHub 拉取后首次运行

本流程使用 Java 后端、Vue Web 和一个新的 PostgreSQL/PostGIS 数据库，不依赖原服务器的 `.env`、账号、Conda 环境或 systemd 服务。

## 1. 准备运行环境

已验证环境：Linux x86_64、Java 21、Maven 3.9、Node.js 24.12 以上且低于25、PostgreSQL 18 / PostGIS 3.6、Python 3.11+。Python 在这里仅运行标准库配置及启停脚本，无需安装原 Python 后端依赖。

```bash
git clone https://github.com/KeChaoshi-code/Smart-Cone-Bucket.git
cd Smart-Cone-Bucket
bash scripts/setup_java.sh
node --version
```

`setup_java.sh` 在项目 `.tools/` 安装并校验 JDK、Maven 和 Java 格式化工具，首次下载需要网络。已有 Java 21/Maven 时可设置 `JAVA_HOME`、`MAVEN_HOME` 并跳过安装。Node.js、PostgreSQL 和 PostGIS 需要预先安装；自动 Java 安装仅覆盖 Linux x86_64，其他系统未做此流程的实机验证。

JDK 固定为 Corretto `21.0.13.1.2` 并校验官方 SHA-256。已从官方取得该版本的 Linux x64 tar.gz 时，可设置 `RISK_JAVA_ARCHIVE=/实际路径/amazon-corretto-21.0.13.1.2-linux-x64.tar.gz` 复用该安装包；仍执行同一校验，不接受任意版本的未验证文件。

## 2. 建立自己的空数据库

使用本机或数据库管理员提供的 PostgreSQL。以下是以数据库管理员身份进入 `psql` 后的示例：

```sql
CREATE ROLE risk_user LOGIN;
\password risk_user
CREATE DATABASE risk_incident OWNER risk_user;
\connect risk_incident
CREATE EXTENSION postgis;
\q
```

`\password` 会交互设置数据库密码。PostGIS 扩展由数据库管理员创建，应用账号负责自己的业务表。选择一个专用空数据库，不能直接指向其他系统的业务库。数据库监听端口以自己的安装为准，通常是5432。

## 3. 生成私有配置并构建

```bash
python3 scripts/init_local_env.py --external-database
```

在隐藏输入提示中填写连接 URL，格式为 `postgresql://risk_user:<你的数据库密码>@127.0.0.1:5432/risk_incident`。密码含 `@`、`:`、`#`、`%` 等保留字符时先做 URL 百分号编码。非交互环境可从标准输入提供一行 URL，不要将密码写进命令行参数。

该命令只创建0600权限的 `.env`，自动生成新的 JWT 密钥，不创建数据库，也不会覆盖已有配置。不要先复制 `.env.example`，已有配置可自行编辑。无需取得原服务器的任何密钥。

```bash
bash scripts/java_backend.sh build
bash scripts/java_backend.sh migrate
bash scripts/java_backend.sh check
bash scripts/java_backend.sh init-admin
```

最后一步交互设置首位 Web 管理员用户名和密码。没有默认管理员或默认业务数据；应用不会自动创建设备或绑定。

在 `frontend/` 安装锁定依赖并构建：

```bash
cd frontend
npm ci --include=optional
npm test
npm run build
cd ..
```

## 4. 启动后端和 Web

终端A，在项目根目录运行：

```bash
bash scripts/java_backend.sh run
```

终端B，在同一个检出目录运行：

```bash
cd frontend
npm run dev -- --host 127.0.0.1 --port 8080
```

访问 `http://127.0.0.1:8080/`，使用刚设置的管理员账号登录。管理后端默认 `127.0.0.1:8000`，App/设备 HTTP 默认8082，设备 UDP8083、App UDP8082。两个终端按 Ctrl+C 停止各自服务。

检查 `http://127.0.0.1:8000/ready` 和 `http://127.0.0.1:8082/ready` 应返回 `{"status":"ready"}`。接口文档位于各后端入口的 `/docs`。

`start.sh` 适用于 [原生 Conda/systemd 部署](../README.md#10-新机器首次安装从空目录开始)；本流程使用上述两个终端，不要求安装该服务或创建原服务器的目录。

## 5. 可选配置与端口

- 不填写高德配置也可启动 Web，使用基础瓦片地图。启用高德时，在私有 `frontend/.env.local` 中配置自己的 `VITE_AMAP_KEY` 与 `AMAP_SECURITY_JSCODE`，详见 [地图说明](WEB_MAP_AMAP.md)。
- 后端端口可通过 `RISK_MANAGEMENT_PORT`、`RISK_BUSINESS_PORT`、`VIDEO_UDP_PORT` 设置；Web 的 `RISK_MANAGEMENT_URL` 指向管理后端，例如 `http://127.0.0.1:18000`，并同时代理 API、WebSocket 和视频。默认仍为8000。
- 自定义 Web 地址时，将该实际 Origin 加入后端的 `WS_ALLOWED_ORIGINS`。所有设置均可使用环境变量；后端也读取根 `.env`，Web 读取 `frontend/.env.local`。
- Android App 和设备固件是独立工程，不包含在本仓库；接入字段、绑定与真实主从坐标见 [联调指南](BUSINESS_INTEGRATION.md)。

## 6. 常见首次运行问题

| 现象 | 处理 |
| --- | --- |
| 工具或 JAR 缺失 | 完成 `setup_java.sh` 与 `java_backend.sh build`，或检查 `JAVA_HOME` / `MAVEN_HOME` |
| 数据库校验失败 | 核对私有 URL、数据库可达性和 PostGIS 扩展，执行 `migrate` 后再 `check`；迁移不会在服务启动时自动执行 |
| 端口已占用 | 停止自己的旧实例或配置其他空闲端口，并同步 Web 管理后端代理地址 |
| Web API 请求失败 | 检查后端 `/ready` 与 `RISK_MANAGEMENT_URL`，重启 Vite 以读取环境配置 |
| 数据库或管理员密码不正确 | 使用自己创建的配置及账号；仓库不包含原服务器用户、绑定、密钥或数据库备份 |

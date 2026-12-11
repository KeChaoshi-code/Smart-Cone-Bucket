# 文档导航

日常启动、账号、设备接入和备份先看根目录 [README](../README.md)。文档合并后仅保留下列当前入口，详细 HTTP 字段也可查看两个后端入口各自的 `/docs` 与 `/openapi.json`。

| 文档 | 内容 |
| --- | --- |
| [首次拉取快速开始](QUICKSTART.md) | 新数据库、独立密钥、Java/Node 构建和普通开发环境启动，不依赖原服务器配置 |
| [Java 后端](../backend-java/README.md) | 模块架构、Java 构建、版本化 SQL、运行配置、验证与回退 |
| [平台介绍](../introduce.md) | 事件、任务、锥桶作业、告警、架构及能力边界 |
| [App/设备业务联调](BUSINESS_INTEGRATION.md) | 8082、App 登录、真实位置代报、控制与记录、主从任务、多转弯及停车取消 |
| [设备 UDP 视频接入](UDP_VIDEO.md) | SCU1 接收、SPV1 鉴权订阅、HTTP 预览及探针 |
| [系统数据链路图](系统数据链路图.md) | App、云平台、主从设备与 Web 的数据交互 |
| [Web 绑定管理](WEB_DEVICE_BINDINGS.md) | 设备归属、管理员交接、并发前提及权限 |
| [三角牌任务](TRIANGLE_TASKS.md) | 任务状态、接口及实测位置 |
| [三角架 App 开发接口](../三角架APP开发接口说明.md) | App 绑定、任务、实时通知、告警与固件协作 |
| [地图配置](WEB_MAP_AMAP.md) | 密钥、WGS84/GCJ-02、搜索和选点 |
| [测试与验证](TESTING.md) | Java 验收、原实现兼容基准、运行链路和现场验收范围 |

原始依据保留在根目录：[整体方案](../整体方案设计.md)、[设备接口](../设备端联调接口说明文档.md)、[App JSON 接口](../APP接口请求响应JSON文档.md)。原始文档中的 Mock 和示例端口按当前业务联调说明核对。

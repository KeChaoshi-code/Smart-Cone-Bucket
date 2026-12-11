# 全国道路演示事件

`nationwide-events.json` 是一批用于地图展示的虚构道路事件：42座城市、内地31个省级地区、50个不同道路位置。车辆故障和交通事故各9条，道路养护、设施抢修、临时施工及其他事件各8条；计划状态为36条处理中、10条待处理、4条待关闭。

道路名称与坐标取自 OpenStreetMap 道路节点，坐标系为WGS84；每条记录保留way/node编号及来源链接。道路数据署名和许可见JSON中的`road_attribution`、`license_url`。**事件情景为虚构，地图位置不代表真实发生了事故、施工或其他风险。**

导入后可在事件列表搜索 `DEMO-NATIONWIDE-V1` 精确找到本批记录，或搜索“演示”查看带演示标识的事件。地图选择“显示全部标记”可查看全国分布。

在项目根目录执行：

```bash
conda run -n riskplatform python scripts/create_nationwide_demo_events.py
conda run -n riskplatform python scripts/create_nationwide_demo_events.py --apply
```

第一条只校验并预览；第二条通过当前项目本机API创建事件并记录正常事件历史、操作审计和实时通知。脚本复用已有云平台管理员身份，凭证仅保存在内存中。重复执行按固定事件编号跳过已有记录，可补齐中断的导入；不会删除已有事件或创建设备任务。

记录使用独立来源 `demo-nationwide-v1` 和编号前缀 `DEMO-NATIONWIDE-V1-`。后续如需清理，应按该批次筛选，并先检查是否已有任务、告警或历史引用。

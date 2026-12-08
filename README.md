# Peacefair Energy Monitor（个人维护版）

用于 Home Assistant 的 Peacefair PZEM-004T 交流电能监控集成。通过 Modbus RTU over UDP/TCP 访问 PZEM-004T，读取电压、电流、功率、电能、频率、功率因数，并自动统计日/周/月/年用电量。

- **仓库地址**：https://github.com/devang2/peacefair_energy
- **维护者**：Devang
- **来源**：基于 georgezhao2010 的 peacefair_energy（上游自 2023 年起停更），本仓库按实际运行报错持续修复，独立维护，与上游代码已有较大差异。
- **详细文档**：[简体中文说明](README_Hans.md)

## 相对上游的主要改动

| 项目 | 说明 |
| --- | --- |
| pymodbus 兼容 | 适配 3.x 新 API（`from pymodbus.client`、`FramerType.RTU`），并按版本自动选择 `device_id=`（≥3.10）或 `slave=`（<3.10）；此前从站地址参数被移除，配置的 slave 值实际不生效 |
| 通信容错 | 采集失败时沿用上次有效数据，实体不会被打成不可用；连续失败 2 次后自动重建 Modbus 连接，清除透传网关的半开连接 |
| 日志降噪 | 通信异常首次记录 WARNING，恢复前同类错误降为 DEBUG，恢复后记录 INFO，不再每轮询周期刷屏 |
| 错误信息 | 日志中带上 `协议 host:port slave=地址` 与 pymodbus 版本，便于定位 |
| 能源统计 | 32 位电能计数器回绕处理、周边界改用 ISO 周号、传感器精度与 `state_class` 修正 |

## 安装

将本仓库 `custom_components/peacefair_energy/` 整个目录复制到 `<HA 配置目录>/custom_components/peacefair_energy/`，重启 Home Assistant，然后在「设置 → 设备与服务 → 添加集成」中搜索 *Peacefair Energy Monitor*。

## 已知限制

- 不支持串口直连，仅支持 Modbus RTU over TCP / UDP。
- PZEM-004T 只支持单主站，总线上不能同时有其它轮询方。
- `reset_energy` 服务因 pymodbus API 变更暂时禁用（调用只做本地状态归零，不下发设备指令）。
- 上游原文档中的接线说明、接线图与传感器清单仍然适用，见 [README_Hans.md](README_Hans.md)。

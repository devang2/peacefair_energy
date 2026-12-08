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
| 能源统计 | 读数下降统一按“计数器被复位”处理（宁可丢一个轮询周期的增量，也不写入几十万 kWh 的错误值）、周边界改用 ISO 周号、精度与 `state_class` 修正 |

## 安装

将本仓库 `custom_components/peacefair_energy/` 整个目录复制到 `<HA 配置目录>/custom_components/peacefair_energy/`，重启 Home Assistant，然后在「设置 → 设备与服务 → 添加集成」中搜索 *Peacefair Energy Monitor*。

## 服务

集成提供三个用途完全不同的服务，**作用对象互不重叠**：

| 服务 | 作用 | 是否影响设备 | 可恢复 |
| --- | --- | --- | --- |
| `reset_energy` | 软复位：清本地日/周/月/年的“当前累计”，基线保留，从 0 继续累加 | ❌ 不动设备 | 是 |
| `reset_device_energy_danger` | 硬件复位：下发 0x42，设备内部电能计数清零 | ✅ 写设备 | **否，不可恢复** |
| `set_energy` | 显示校准：总电量显示为指定值（设备读数 + 偏移），不影响统计 | ❌ 只改显示 | 是（改回来即可） |

### 软复位

```yaml
action: peacefair_energy.reset_energy
target:
  entity_id: sensor.192_168_2_14_energy
data:
  period: all        # all / day / week / month / year，默认 all
```

设备里的总电量（例如 9537 kWh）**保持不变**，只是让“今日/本周/本月/今年”从 0 重新开始。

### 硬件复位（危险）

```yaml
action: peacefair_energy.reset_device_energy_danger
target:
  entity_id: sensor.192_168_2_14_energy
data:
  confirm: true
```

双重护栏，缺一不可：

1. **集成选项**里打开「允许设备级复位」（默认关闭）；
2. 调用时必须显式传 `confirm: true`。

执行成功后设备电能寄存器归零，**无法通过本集成还原原有读数**。集成侧会自动把周期累计与基线一起归零，避免把复位误判成 32 位回绕。

### 显示校准

```yaml
action: peacefair_energy.set_energy
target:
  entity_id: sensor.192_168_2_14_energy
data:
  value: 9500.0
```

只影响“总用电量”这一个实体的显示值，偏移量持久化在 `.storage/peacefair_energy/<entry>_state.json` 的 `energy_offset` 字段。设备读数、日/周/月/年统计都不受影响。

## 已知限制

- 不支持串口直连，仅支持 Modbus RTU over TCP / UDP。
- PZEM-004T 只支持单主站，总线上不能同时有其它轮询方。
- 上游原文档中的接线说明、接线图与传感器清单仍然适用，见 [README_Hans.md](README_Hans.md)。

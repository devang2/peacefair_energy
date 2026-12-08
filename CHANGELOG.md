# 变更记录

## 0.7.11

- 新增 `diagnostics.py`：支持「下载诊断信息」，输出配置（设备地址末段掩码）、Modbus 通信状态（协议/端口/从站/pymodbus 版本/参数名/连续失败次数/是否离线）、各周期累计与校准偏移、状态文件是否存在及大小。
- 总用电量实体新增属性 `device_energy`（设备原始读数）与 `energy_offset`（显示校准偏移），便于核对显示值与设备读数。
- 静态检查：`ruff`（F/B/E9 真实缺陷规则）全通过。

## 0.7.10

- 新增三个独立服务：
  - `reset_energy`：软复位，仅清本地日/周/月/年“当前累计”，基线保留，设备计数不变。
  - `reset_device_energy_danger`：硬件复位，下发 0x42 清空设备电能计数。双护栏（选项开关默认关闭 + 必须传 `confirm: true`），**不可恢复**。
  - `set_energy`：显示校准，总电量显示 = 设备读数 + 偏移，不动设备与周期统计。
- 0x42 改为裸帧收发（自实现 `crc16` + `socket.sendto/recvfrom`），规避 pymodbus 3.7–3.9 构造签名差异与 3.10+ 自定义功能码未注册导致解不出应答。
- `ModbusHub` 增加 `RLock`：轮询与服务都跑在 executor 线程、共用同一 socket，必须串行化。
- 原始帧收发前设置 2 秒超时并在 `finally` 恢复原值，避免设备不应答时挂住线程。
- 读数下降不再按 32 位回绕换算（会写入几十万 kWh），统一按“计数器被复位”处理，本次增量计 0。
- `set_energy` 无有效读数时抛 `ServiceValidationError`。

## 0.7.9

- 选项流程改继承 `OptionsFlowWithReload`：保存后由 HA 自动重载条目，采集间隔立即生效。
- 移除 `update_listener` 与 `UN_SUBSCRIPT`（与 `OptionsFlowWithReload` 冲突，HA 2026.12 起会报错）。
- 新增 `.gitattributes`，源码/文本统一 LF。

## 0.7.8

- 修复 HA 2025.12+ 打开「选项」报 500：`OptionsFlow` 不再接受构造函数传入 `config_entry`。
- 修复重载/禁用集成导致日/周/月/年累计清零：状态文件清理从 `async_unload_entry` 移到 `async_remove_entry`。
- 补全选项页翻译（en / zh-Hans）。

## 0.7.7

- 修复从站地址不生效：按 pymodbus 版本自动选择 `device_id=`（≥3.10）或 `slave=`（<3.10）。
- 连续失败 2 次自动重建连接，清除透传网关的半开连接。
- 通信日志降噪：首次 WARNING，恢复前 DEBUG，恢复后 INFO；日志带 `协议 host:port slave=` 上下文。

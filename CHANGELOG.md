# 变更记录

## 0.7.14

- 修复 `sanitize_host` 生成非法 entity_id：此前只把 `.` 和 `:` 换成下划线，遇到连字符主机名（`pzem-004t.local`）、大写、空格或 IPv6 的 `::` 会被 HA 拒绝/告警。改为等价于 slugify 的正则归一化（只保留 `[a-z0-9_]`，折叠连续下划线）。**IPv4 的标识输出与旧版完全一致，现有 IPv4 用户的实体与统计不受影响**；非 IPv4 主机名/IPv6 此前的 entity_id 本就非法、实体从未建成，因此不存在历史损失。
- 修复从站参数名兜底分支的异常漏网：两个参数名都不被接受时，`TypeError` 会冒泡成 "Unexpected error fetching"，且不触发失败计数/重连；现在按通信失败处理。
- 修复 setup 重试导致设备登记重复：`DEVICES` 追加前先判成员，避免删除条目后仍误报"设备已存在"。
- 损坏的 `state.json` 不再静默归零：改名留档为 `*.corrupt-<时间戳>` 并告警，便于人工抢救；同目录只保留最新 3 份，避免无限堆积。
- `manifest.json` 与 `hacs.json` 如实声明最低版本 `"homeassistant": "2025.8.0"`：`OptionsFlowWithReload` 引入于 2025.8，更早版本缺少该类；`OptionsFlow` 的无参构造与框架注入 `self.config_entry` 自 2024.11 起即成立，不构成本版本门槛。
- 状态文件的解析改为先校验结构：`[1, 2]` 这类合法 JSON 但不是对象的内容，不再让 setup 崩掉，而是按损坏文件处理。
- 只在 JSON 非法或非对象时隔离文件；`OSError`（权限、被占用）仅记日志，避免瞬时故障把完好文件移走。
- 隔离文件名精确到微秒，同秒内连续损坏不会互相覆盖；`reset.json` 的隔离同样会打印新文件名。
- 总用电量实体新增属性 `last_reset`（上次复位时间），`_last_reset` 不再是只写不读的死字段；从未复位时返回 `null`（不再显示 1970），写入统一用 UTC，重启前后表示一致。
- 测试增至 110 个用例：新增 entity_id 合法性（按 HA 官方正则）、状态文件解析、损坏备份保留策略、参数归一化与向后兼容断言。

## 0.7.13

均为防御性改动，不改变正常路径的行为。

- 硬件复位（0x42）收发结束后清理 socket 残留字节：部分透传网关会回显请求帧，残留字节会让后续轮询解析错位。
- UDP 应答增加来源校验（按 IP 值比较 + 端口；host 为域名时只校验端口），避免同网段伪造应答被当作设备回复；来源可疑的包会被清掉，不留给下一轮轮询。
- 加载 state.json 时做数值净化：被手工改成字符串的读数不再导致 `TypeError` 中断整轮更新。
- `state.json` 写入 `schema_version`，读到更高版本（含 `2.0` 这类浮点写法）时给出提示，为将来字段迁移留出口。
- 总用电量的显示值钳制为非负，避免负偏移让 `total_increasing` 实体出现负值。
- `set_energy` 增加取值上限（32 位电能寄存器满量程 4294967 kWh）。
- 同一网关多从站：重复配置校验与设备登记键改为 `host:slave`，此前同 host 不同从站会被误判“设备已存在”，卸载时还会误删另一条条目的登记。
- 频率传感器图标由废弃的 `hass:current-ac` 改为 `mdi:current-ac`；`manifest` 的 pymodbus 依赖加上 `<4.0` 上界。
- 测试增至 68 个用例（新增数值净化、设备键、UDP 来源校验与 IP 归一化、结构版本判断）。

## 0.7.12

- 修复状态文件写入非原子：改为“唯一临时文件（`mkstemp`）+ fsync + 原子替换”，避免断电或磁盘写满把 `_state.json` 截断后，日/周/月/年累计被静默归零。
- 修复并发落盘隐患：轮询与服务（软复位/校准）都在 executor 线程写同一文件，除唯一临时文件名外再加按路径的线程锁与替换重试（Windows 并发 `os.replace` 会抛 `PermissionError`）。
- 修复 `coordinator.data` 为 `None` 时读取实体状态抛 `AttributeError`（`state` 与 `set_energy` 均已防护）。
- 修复卸载时 `hass.data[entry_id]` 直接下标在 setup 半途失败场景下抛 `KeyError`。
- 抽出 `logic.py`：`crc16`、`build_reset_energy_frame`、`is_period_boundary`、`energy_delta` 与 Home Assistant 解耦，便于单测。
- 修复 `update_state` 在读数缺失时仍覆盖基线的问题，与 `energy_delta` 的约定保持一致。
- 统一 `state.json` 的基线口径：`last_state` / `last_time` 一律取内存基线而非本次原始读数，避免读数为空时把基线写成 `null`（重启后首轮增量丢失）。
- 新增 `tests/`（pytest，27 个用例）：复位帧字节与 CRC、ISO 周跨年边界、日/月/年边界、增量与复位判定、并发原子写。
- 新增 `pyproject.toml`：统一 ruff 规则集（对齐 HA 的安全/异步/日志/pytest 规则）、锁定 `required-version`、行宽交给 `ruff format` 管理、不再检查 E501（这两点与 HA 做法一致；本仓库行宽 120，HA 用默认 88）。
- 全量执行一次 `ruff format` 统一代码风格；新增 GitHub Actions（ruff check + format --check + pytest）与可选的 pre-commit 配置。

## 0.7.11

- 新增 `diagnostics.py`：支持「下载诊断信息」，输出配置、Modbus 通信状态、各周期累计与校准偏移、状态文件信息。
- 修复 **0.7.10 中三个服务实际不可用**的问题：`HPGRealSensor` 缺少 `history_state` 属性，导致软复位/显示校准/硬件复位后的落盘一律抛 `AttributeError`（服务报错，且改动只在内存生效、重启后丢失）。
- 修复诊断不输出 `modbus` / `energy` 段：coordinator 实际存放在 `hass.data[entry_id]` 下，不是 `hass.data[DOMAIN]` 下。
- 诊断安全与性能：设备地址按 IPv4/IPv6/主机名分别掩码，标题若是地址也一并掩码；取锁与文件 `stat` 移到 executor，避免阻塞事件循环。
- 总用电量实体新增属性 `device_energy`（设备原始读数）与 `energy_offset`（显示校准偏移）；`coordinator.data` 为空时不再抛 `AttributeError`。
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

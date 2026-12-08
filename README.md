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

## 安装与升级

> **动手前先在 HA 里做一次完整备份。** 覆盖文件、改 Marketplace 登记都可能出岔子，备份是唯一的退路。
>
> **设置 → 系统 → 备份 → 创建备份**，备份内容里会包含 `custom_components/` 与 `.storage/`，出问题可直接从「备份」页面还原。建议同时确认一下自动备份是开启状态。

### 首次安装

**方式一：通过存储库安装**（推荐，之后可直接在 UI 里升级）

1. HACS / Marketplace → `⋮` → 自定义存储库 → 添加 `https://github.com/devang2/peacefair_energy`，类型选「集成」；
2. 打开该仓库，点「下载/安装」，按提示重启 Home Assistant；
3. 「设置 → 设备与服务 → 添加集成」→ 搜索 *Peacefair Energy Monitor* → 填地址、端口、协议、从站地址，保存即可。

**方式二：手动复制文件**（不想登记仓库，或 HA 版本里没有 Marketplace）

把本仓库 `custom_components/peacefair_energy/` 整个目录复制到 `<HA 配置目录>/custom_components/peacefair_energy/`，重启 Home Assistant，再按上面第 3 步添加集成。

### 升级

**方式 A — 直接覆盖文件**

1. 先在 HA 里创建一次备份（见上）；
2. 把 `custom_components/peacefair_energy/` 整个目录覆盖到 HA 的同名路径（保险起见可以先停 HA 再拷）；
3. 删掉目标目录里的 `__pycache__`，避免旧 `.pyc` 残留；
4. 重启 HA。

> ⚠️ **覆盖完不要再在 HACS / Marketplace 里点“重新下载”或“更新”。** 那里登记的是原作者仓库，一点就会把你修好的代码换回 2023 年的旧版本。这也是这个 fork 存在的原因。（如果你已经按下面的方式 B 把来源改成了本项目，则不受这条限制，可以直接在 UI 更新。）

**方式 B — 把仓库来源改为本项目**（仅适用于带 Marketplace 的 HA 版本；改一次，以后就能直接在 UI 升级）

原本登记的是原作者仓库，不是本项目。已有集成在跑的时候，Marketplace 不允许直接删掉这条登记（会提示“先将其卸载”），而**卸载会连带删除集成文件**。所以不要从 UI 卸载，改成直接编辑登记文件：

1. 先在 HA 里创建一次备份（见上）；
2. **先停止 Home Assistant**（运行中改登记会被覆盖）。在界面里操作：开发者工具 → 操作（旧版本里叫「服务」）→ 选 `homeassistant.stop` → 执行；或者用你平时管理 HA 的方式停止（HAOS 的终端、Docker / 虚拟机的管理面板都可以）。注意停下之后界面就不可用了，稍后还要把它启动回来，所以请确认自己知道怎么再启动；
3. 编辑 `/config/.storage/marketplace.repositories`（部分版本文件名可能不同，找 `.storage/` 下含 `repository_manifest` 的那个），把 `"repository_manifest": { "name": "Peacefair Energy Monitor" … }` 对应的整段条目删掉（可能是对象里的一组键值，也可能是数组里的一项）。删完务必保持 JSON 合法——不要留下多余逗号或空对象，否则 HA 启动时可能把整份登记判为损坏；拿不准就先把这个文件也备份一份；
4. 重新启动 Home Assistant（用第 2 步同样的方式启动），进入 Marketplace → `⋮` → 自定义存储库 → 添加 `https://github.com/devang2/peacefair_energy`，类型选「集成」；
5. **再安装一次**：打开这个仓库点「安装 / 下载」。因为原来那条登记已经删掉了，Marketplace 会把集成当成“未安装”，必须重装一次，它才会接管后续的版本更新。装的是同一个版本，文件被同样的内容覆盖一遍，`.storage/peacefair_energy/` 里的日/周/月/年累计不受影响；装完按提示重启 Home Assistant；
6. 回来看仓库页面，版本号应显示为它对应的 release（例如 `0.7.11`）而不是一串提交哈希——这说明来源已经接上了，以后有新版直接在这里点更新即可。

**做完这一步，以后就再也不用改文件了** —— 新版发布后，直接在 Marketplace 里对这个仓库点更新即可。

> 说明：方式 B 适用于 Marketplace 的界面（HA 2026.11 起取代 HACS）；更老的纯 HACS 环境未按此验证，那种环境请用方式 A。
>
> 另外记住：以后在 UI 里点更新会**整体覆盖** `custom_components/peacefair_energy/`，所以本地改动要先提交并推送到仓库，再点更新。
>
> ⚠️ **千万别在 HACS / Marketplace 里卸载这个集成。** 看起来“删了还能装回来”，但重装过程很容易把日/周/月/年累计一起丢掉——那些数据存在 `.storage/peacefair_energy/` 下，和集成条目绑定。真要清数据，也应该先备份再操作。

### 升级后自查

- 「设置 → 设备与服务」里该条目没有“失败重试”；
- 总用电量实体的属性里能看到 `device_energy`（设备原始读数）和 `energy_offset`（显示校准偏移）；
- 需要排查问题时，用该条目的「下载诊断信息」，里面的通信状态与周期累计足够定位大部分异常。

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

执行成功后设备电能寄存器归零，**无法通过本集成还原原有读数**。集成侧会自动把周期累计与基线一起归零，避免复位后的电量被重复计入统计。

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

## 许可证

沿用上游的 [MIT License](LICENSE)。

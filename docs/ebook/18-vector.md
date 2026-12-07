# 第 18 章 Vector 适配器

> Vector 是汽车电子领域的标杆厂商，其 XL Driver Library（vxlapi）被广泛用作 CAN 测试基准。CanKit 的 Vector 适配器通过 P/Invoke 调用 `vxlapi`。

## 18.1 概览

- **包**：`CanKit.Adapter.Vector`，依赖 `CanKit.Core`。
- **平台**：Windows（安装 Vector XL Driver）。
- **原生库**：`vxlapi.dll`（x86）/ `vxlapi64.dll`（x64），运行时按进程位数自动解析。
- **scheme**：`vector`。

## 18.2 Endpoint 格式

```
vector://<appName>/<channelIndex>       # 例如 vector://CanKit/0
```

- **`<appName>`**：Vector XL 应用名（用于 `xlOpenPort`）。需要在 Vector Hardware Manager 中配置好应用映射。
- **`<channelIndex>`**：应用通道索引，内部解析为全局通道。

FAKE 构建（无硬件测试）支持：

```
vector://virtual/0
vector://virtual/1        # 成对连接
```

## 18.3 环境准备

按 README 要求：

- 安装 `XL-Driver-Library`；
- 在 `Vector Hardware Manager` 中设置好 app 映射；
- 确保 `vxlapi.dll` / `vxlapi64.dll` 可被加载（PATH 或程序目录）。

## 18.4 快速上手

```csharp
using CanKit.Core;
using CanKit.Core.Definitions;

// 打开 Vector 通道 0，CAN FD 500k/2M
using var bus = CanBus.Open("vector://CanKit/0", cfg => cfg.Fd(500_000, 2_000_000));

bus.Transmit(CanFrame.Classic(0x123, new byte[] { 1, 2, 3 }));

foreach (var rx in bus.Receive(1, 100))
{
    var f = rx.CanFrame;
    Console.WriteLine($"RX id=0x{f.ID:X}, dlc={f.Dlc}");
}
```

## 18.5 关键实现

### 18.5.1 驱动生命周期引用计数

Vector 的驱动需要显式初始化/释放。适配器用 `Utils/DriverRefCounter.cs` 做**引用计数**：多个通道共享一次 `xlOpenDriver`，全部关闭后再 `xlCloseDriver`。

### 18.5.2 位数自动解析

`vxlapi` 分 32/64 位两个 DLL。适配器在运行时按 `Environment.Is64BitProcess` 选择 `vxlapi64.dll` / `vxlapi.dll`（README 明确记载）。

### 18.5.3 总线状态与错误计数需「先请求」

与 Kvaser 的总线利用率类似，Vector 的芯片状态事件需要主动请求：

```csharp
var vbus = (CanKit.Adapter.Vector.VectorBus)bus;
vbus.RequestBusState();
await Task.Delay(200);         // 等 vxlapi 投递状态事件
var state = vbus.BusState;
var counters = vbus.ErrorCounters();
```

`VectorBus` 在收到 chip-state 事件后更新 `BusState` 与 `ErrorCounters`。

### 18.5.4 掩码过滤与软件回退

Vector 硬件过滤是基于掩码的；范围过滤可通过软件回退模拟：

```csharp
cfg.SoftwareFeaturesFallBack(CanFeature.RangeFilter)
   .RangeFilter(0x100, 0x1FF, CanFilterIDType.Standard);
```

## 18.6 特殊能力与限制

| 能力 | 支持情况 |
| --- | --- |
| 经典 CAN | ✅ |
| CAN FD | ✅ |
| 掩码过滤 | ✅ |
| 范围过滤 | 需软件回退 |
| 错误帧 | ✅ |
| 总线状态 / 错误计数 | ✅（需先 `RequestBusState()`） |
| 总线利用率 | ❌（适配器不支持） |
| 硬件周期 | 软件回退 |

README 还提到一个易被忽略的点：

> *If `xlOpenPort` returns no configuration permission, initial timing and output mode may not be applied.*

即若 `xlOpenPort` 没有配置权限，初始时序与输出模式可能不会生效——这通常与 Vector Hardware Manager 的 app 映射配置有关。

## 本章小结

- Vector 适配器通过 vxlapi 交互，需安装 XL Driver 并配置 app 映射。
- 原生库按进程位数自动选择 `vxlapi.dll` / `vxlapi64.dll`。
- 驱动生命周期用引用计数管理；总线状态/错误计数需 `RequestBusState()` 后读取。
- 硬件过滤为掩码式，总线利用率不受支持；FAKE 构建可用 `vector://virtual/*` 测试。

## 延伸阅读

- 源码：`src/adapters/CanKit.Adapter.Vector/`。
- [第 23 章 原生互操作与 Fake 后端](23-native-interop.md)

---

[← 上一章：ZLG 适配器](17-zlg.md) | [返回目录](README.md) | [下一章：ControlCAN 适配器 →](19-controlcan.md)

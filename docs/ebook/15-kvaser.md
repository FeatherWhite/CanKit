# 第 15 章 Kvaser 适配器

> Kvaser 是瑞典的 CAN 设备厂商，其 CANlib 提供跨平台（Windows/Linux）的 SDK。CanKit 的 Kvaser 适配器通过 P/Invoke 调用 `canlib`。

## 15.1 概览

- **包**：`CanKit.Adapter.Kvaser`，依赖 `CanKit.Core`。
- **平台**：Windows / Linux（安装 Kvaser CANlib 驱动 + SDK）。
- **原生库**：`canlib`（`canlib32.dll` / `libcanlib.so`）。
- **scheme**：`kvaser`。
- **DeviceType**：Kvaser。

## 15.2 Endpoint 格式

```
kvaser://0                    # 按通道号打开
kvaser://?ch=1                # query 参数写法
```

## 15.3 快速上手

```csharp
using CanKit.Core;
using CanKit.Core.Definitions;

using var bus = CanBus.Open("kvaser://0", cfg => cfg.Baud(500_000));

bus.Transmit(CanFrame.Classic(0x321, new byte[] { 0xAA, 0xBB }));

foreach (var rx in bus.Receive(1, 100))
{
    var f = rx.CanFrame;
    Console.WriteLine($"RX 0x{f.ID:X} dlc={f.Dlc}");
}
```

CAN FD：

```csharp
using CanKit.Adapter.Kvaser;
var bus = Kvaser.Open(0, cfg => cfg.Fd(1_000_000, 2_000_000));
```

## 15.4 关键特性

### 15.4.1 收发器双轨

Kvaser 适配器包含 `KvaserClassicTransceiver` 与 `KvaserFdTransceiver`，由工厂按 `ProtocolMode` 分派（第 13 章）。

### 15.4.2 硬件周期发送（对象缓冲）

Kvaser 支持 **object buffers**，可用于硬件级周期发送。当设备支持时，`TransmitPeriodic` 会走硬件实现（`KvaserPeriodicTx.cs`）；否则回退到 `SoftwarePeriodicTx`。

### 15.4.3 总线利用率需要「先请求、后读取」

Kvaser 的总线负载不是随时可读的，必须先请求统计、稍等片刻再读取。为此 `KvaserBus` 提供了两个 API：

```csharp
var kbus = (CanKit.Adapter.Kvaser.KvaserBus)bus;

// 方式一：手动请求 + 等待 + 读取
kbus.RequestBusUsage();
await Task.Delay(250);
var load1 = kbus.BusUsage();

// 方式2：异步封装（自动完成请求与等待）
var load2 = await kbus.BusUsageAsync();
```

这一点在 README 中特别强调，因为直接调用 `BusUsage()` 会得到 `null` / 过期值。附录 C 也标注了「Kvaser 的总线利用率需要先请求」。

### 15.4.4 掩码过滤与软件回退

Kvaser 的硬件过滤基于掩码（`canAccept`）。若需要**范围**过滤，可启用软件回退：

```csharp
using var bus = CanBus.Open("kvaser://0", cfg =>
    cfg.SoftwareFeaturesFallBack(CanFeature.RangeFilter)
       .RangeFilter(0x100, 0x1FF, CanFilterIDType.Standard));
```

## 15.5 特殊能力与限制

| 能力 | 支持情况 |
| --- | --- |
| 经典 CAN | ✅ |
| CAN FD | 视设备（CANlib 能力） |
| 掩码过滤 | ✅ |
| 范围过滤 | 需软件回退 |
| 硬件周期 | ✅（对象缓冲） |
| 总线利用率 | ✅（需先请求） |
| 错误帧 | 适配器支持（视设备） |

## 本章小结

- Kvaser 适配器支持 Windows/Linux，通过 `canlib` 交互。
- Endpoint 支持通道号（path）与 `?ch=` 两种写法。
- 提供硬件周期发送（对象缓冲）；`BusUsage` 需「先请求后读取」，或用 `BusUsageAsync()`。
- 硬件过滤为掩码式，范围过滤需启用软件回退。

## 延伸阅读

- 源码：`src/adapters/CanKit.Adapter.Kvaser/`。
- [第 10 章 周期发送与高精度定时](10-periodic-timing.md)

---

[← 上一章：PCAN 适配器](14-pcan.md) | [返回目录](README.md) | [下一章：SocketCAN 适配器 →](16-socketcan.md)

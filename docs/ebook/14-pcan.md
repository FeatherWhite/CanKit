# 第 14 章 PCAN（Peak）适配器

> PCAN 是德国 PEAK-System 的产品线，PCAN-Basic 是其官方 C API。CanKit 的 PCAN 适配器通过 P/Invoke 调用 `PCANBasic.dll`。

## 14.1 概览

- **包**：`CanKit.Adapter.PCAN`，依赖 `CanKit.Core`。
- **平台**：Windows（PCAN-Basic 运行时）。
- **原生库**：`PCANBasic.dll`（必须具备匹配进程位数）。
- **scheme**：`pcan`（别名 `pcanbasic`、`peak`）。
- **DeviceType**：`PCANBasic`。

## 14.2 Endpoint 格式

```
pcan://PCAN_USBBUS1                 # 通道名在 path
pcan://?ch=PCAN_PCIBUS1             # 通道名在 query
pcan:PCAN_USBBUS2                   # 省略 //
```

`PcanEndpoint.Prepare` 依次尝试 path 与 `ch`/`channel`/`bus` 查询参数。通道名由 `PcanProvider.ParseHandle` 解析，支持多种写法：

| 写法 | 结果 |
| --- | --- |
| `PCAN_USBBUS1` | Usb01 |
| `USBBUS1` / `USB1` | Usb01 |
| `PCAN_PCIBUS2` / `PCI2` | Pci02 |
| `PCAN_LANBUS3` / `LAN3` | Lan03 |
| 数字 `1` | 枚举值 1 |
| `PCAN_NONEBUS` / `NONE` / `0` | 0 |

其解析用正则统一处理前缀（见 `PcanProvider.ParseHandle`）：

```csharp
var m = Regex.Match(upper, @"^(?:PCAN_)?USB(?:BUS)?(?<n>\d+)$");
if (m.Success && int.TryParse(m.Groups["n"].Value, out var usbN))
    return FromIndex("Usb", usbN);   // → Usb01 / Usb02 ...
```

## 14.3 快速上手

```csharp
using CanKit.Core;
using CanKit.Core.Definitions;

using var bus = CanBus.Open("pcan://PCAN_USBBUS1", cfg => cfg.Baud(500_000));

var tx = CanFrame.Classic(0x700, new byte[] { 0x01 });
bus.Transmit(tx);

foreach (var rx in bus.Receive(1, 100))
{
    var f = rx.CanFrame;
    Console.WriteLine($"RX 0x{f.ID:X} dlc={f.Dlc}");
}
```

CAN FD：

```csharp
using var bus = CanBus.Open("pcan://PCAN_USBBUS1", cfg =>
    cfg.Fd(1_000_000, 2_000_000).SetProtocolMode(CanProtocolMode.CanFd));
```

## 14.4 关键实现

### 14.4.1 能力嗅探

`PcanProvider` 实现 `ICanCapabilityProvider`，在打开前查询通道是否支持 FD：

```csharp
internal static Capability QueryCapabilities(PcanChannel handle, CanFeature originFeatures)
{
    if (Api.GetValue(handle, PcanParameter.ChannelFeatures, out uint feature) == PcanStatus.OK)
    {
        var feats = (PcanDeviceFeatures)feature;
        CanFeature dyn = originFeatures;
        if ((feats & PcanDeviceFeatures.FlexibleDataRate) == 0)
            dyn &= ~CanFeature.CanFd;
        originFeatures = dyn;
    }
    else
    {
        CanKitLogger.LogWarning($"PCAN: PcanBus get channel features failed. Channel={handle}");
    }
    return new(originFeatures);
}
```

静态能力声明：

```csharp
public CanFeature StaticFeatures => CanFeature.CanClassic | CanFeature.CanFd |
                                    CanFeature.RangeFilter | CanFeature.ErrorFrame |
                                    CanFeature.ListenOnly | CanFeature.Echo;
```

### 14.4.2 发送：驱动写满即停

PCAN 的 `CAN_Write` 在发送缓冲满时返回 `TransmitBufferFull` / `TransmitQueueFull`。收发器不把它当错误，而是**停止并返回已发送数**（第 13 章四步法），让上层可重试。

### 14.4.3 接收：时间戳与池化载荷

```csharp
var st = PcanBasicNative.CAN_Read((UInt16)ch.Handle, out PcanBasicNative.TpcanMsg pmsg, out var timestamp);
...
var frame = CanFrame.Classic((int)pmsg.ID, slice, isExt, isRtr,
    bus.Options.BufferAllocator.FrameNeedDispose, isErr);
yield return new CanReceiveData(frame) { ReceiveTimestamp = timestamp.ToTimeSpan() };
```

注意错误帧（`PCAN_MESSAGE_ERRFRAME`）也被识别，并通过 `isErr` 标记进 `CanFrame`。

### 14.4.4 强类型入口

```csharp
using CanKit.Adapter.PCAN;
var bus = Pcan.Open("PCAN_USBBUS1", cfg => cfg.TimingClassic(500_000));
```

## 14.5 特殊能力与限制

| 能力 | 支持情况 |
| --- | --- |
| 经典 CAN | ✅ |
| CAN FD | 视硬件（运行时嗅探） |
| 范围过滤 | ✅（`RangeFilter`） |
| 错误帧 | ✅ |
| 只听模式 | ✅ |
| 回环模式 | ✅ |
| 发送超时 | ❌（PCAN 忽略 TX 超时） |
| 总线利用率 | ❌ |

## 14.6 原生库加载注意事项

- 必须安装 PCAN 驱动与 PCAN-Basic；
- `PCANBasic.dll` 的位数必须与进程匹配（x86/x64）；若丢失或位数不符，CanKit 会抛出 `CanNativeCallException`，消息中会指明库名、厂商运行时与位数。

## 本章小结

- PCAN 适配器经 P/Invoke 调用 `PCANBasic.dll`，scheme 为 `pcan`（含别名）。
- 通道名解析非常宽容，支持多种厂商命名与索引写法。
- 能力嗅探在打开前查询通道特性，据此裁剪 FD 支持。
- 发送遵循「写满即停」策略；接收识别错误帧并携带硬件时间戳。
- PCAN 忽略 TX 超时、不支持总线利用率。

## 延伸阅读

- 源码：`src/adapters/CanKit.Adapter.PCAN/`。
- [第 7 章 门面与端点系统](07-endpoints-facade.md) —— 能力嗅探的上游。

---

[← 上一章：适配器共性模式](13-adapter-patterns.md) | [返回目录](README.md) | [下一章：Kvaser 适配器 →](15-kvaser.md)

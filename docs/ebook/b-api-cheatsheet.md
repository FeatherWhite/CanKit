# 附录 B API 速查表

> 常用类型与方法的「口袋参考」。

## B.1 打开与查询

```csharp
using CanKit.Core;

// 打开（endpoint）
using var bus = CanBus.Open("socketcan://can0", cfg => cfg.Baud(500_000));

// 打开（DeviceType）
var bus2 = CanBus.Open(DeviceType.FromId("PCANBasic"), cfg => cfg.Baud(500_000));

// 打开前查询能力
Capability caps = CanBus.QueryCapabilities("kvaser://0");

// 枚举端点
using CanKit.Core.Endpoints;
foreach (var ep in BusEndpointEntry.Enumerate("pcan")) { }
```

## B.2 发送

```csharp
// 单帧（同步 / 异步）
int n1 = bus.Transmit(frame);
int n2 = await bus.TransmitAsync(frame);

// 批量
int n3 = bus.Transmit(frames);
int n4 = await bus.TransmitAsync(frames);

// Span 批量
int n5 = bus.Transmit(frames.AsSpan());
```

## B.3 接收

```csharp
// 主动接收
IReadOnlyList<CanReceiveData> list1 = bus.Receive(2, timeOut: 100);
var list2 = await bus.ReceiveAsync(10, timeOut: 500);

// 异步流（.NET 8+）
await foreach (var rec in bus.GetFramesAsync(ct)) { }

// 事件
bus.FrameObserved += (s, rec) => { var f = rec.CanFrame; };
```

## B.4 构建帧

```csharp
using CanKit.Abstractions.API.Can.Definitions;

CanFrame classic  = CanFrame.Classic(0x123, new byte[] { 0x11, 0x22 });
CanFrame extRtr   = CanFrame.Classic(0x18DAF110, default, isExtendedFrame: true, isRemoteFrame: true);
CanFrame fd       = CanFrame.Fd(0x123, new byte[] { 0x01, 0x02 }, BRS: true);
CanFrame byFlags  = CanFrame.Create(0x123, FrameFlags.Ext | FrameFlags.Brs, data);

int bytes = CanFrame.DlcToLen(9);        // 12
byte dlc  = CanFrame.LenToDlc(13);       // 10
```

## B.5 帧属性

```csharp
f.ID; f.FrameKind; f.Data; f.Dlc; f.Len;
f.IsExtendedFrame; f.IsRemoteFrame; f.IsErrorFrame;
f.BitRateSwitch; f.ErrorStateIndicator;
rec.ReceiveTimestamp; rec.SystemTimestamp; rec.IsEcho;
```

## B.6 初始化配置器（`IBusInitOptionsConfigurator`）

```csharp
cfg.Baud(500_000);
cfg.TimingClassic(500_000);
cfg.TimingFd(1_000_000, 2_000_000);
cfg.InternalRes(true);
cfg.SetProtocolMode(CanProtocolMode.CanFd);
cfg.SetWorkMode(ChannelWorkMode.ListenOnly);
cfg.EnableErrorInfo();
cfg.RangeFilter(0x100, 0x1FF, CanFilterIDType.Standard);
cfg.AccMask(0x123, 0x7FF, CanFilterIDType.Standard);
cfg.SoftwareFeaturesFallBack(CanFeature.Filters);
cfg.UseChannelIndex(0);
cfg.UseChannelName("PCAN_USBBUS1");
cfg.SetAsyncBufferCapacity(4096);
cfg.BufferAllocator(new ArrayPoolBufferAllocator());
cfg.ExceptionPolicy(policy);
cfg.Custom("PollingInterval", 10);
```

## B.7 运行状态

```csharp
bus.Options;            // IBusRTOptionsConfigurator
bus.BusState;           // BusState
bus.NativeHandle;       // BusNativeHandle
bus.Reset();
bus.ClearBuffer();
```

## B.8 周期发送

```csharp
using CanKit.Abstractions.API.Common;

using var handle = bus.TransmitPeriodic(frame,
    new PeriodicTxOptions(TimeSpan.FromMilliseconds(100), repeat: -1));
handle.Update(period: TimeSpan.FromMilliseconds(50));
handle.Completed += (s, e) => { };
handle.Stop();
```

## B.9 事件

```csharp
bus.FrameObserved += (s, rec) => { };             // 推荐
bus.ErrorFrameReceived += (s, err) => { };
bus.BackgroundExceptionOccurred += (s, ex) => { };
bus.FaultOccurred += (s, ex) => { };
#pragma warning disable CS0618
bus.FrameReceived += (s, rec) => { };             // 已过时
#pragma warning restore CS0618
```

## B.10 诊断

```csharp
using CanKit.Core.Diagnostics;

CanKitLogger.Configure(e => Console.WriteLine(e.ToString()));
CanKitLogger.LogError("msg", ex);

var policy = new CanExceptionPolicy { LogThreshold = CanExceptionSeverity.Warning };
err.Type; err.ErrorCounters; err.ProtocolViolation; err.ProtocolViolationLocation;
```

## B.11 队列装饰器

```csharp
using CanKit.Core;

var q = bus.WithQueuedTx(new QueuedCanBusOptions
{
    Capacity = 8192,
    FullPolicy = TxQueueFullPolicy.DropOldest
});
q.Transmit(frame);   // 返回「已入队数量」
```

## B.12 位时序求解

```csharp
using CanKit.Core.Utils;
using CanKit.Abstractions.API.Common.Definitions;

var seg = BitTimingSolver.FromSamplePoint(fClockMHz: 80, targetBitrate: 500_000, samplePoint: 0.875);
Console.WriteLine(seg);   // BRP=..., TSEG1=..., TSEG2=..., SJW=...
```

---

[← 附录 A Endpoint 参考手册](a-endpoint-reference.md) | [返回目录](README.md) | [附录 C 行为差异对照表 →](c-behavior-matrix.md)

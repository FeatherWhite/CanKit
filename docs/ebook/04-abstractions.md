# 第 4 章 抽象层详解（CanKit.Abstractions.API）

> 本章聚焦「使用者会直接接触」的 API 契约：接口、枚举、结构体与能力模型。它们是 CanKit 得以统一多厂商的地基。

## 4.1 ICanBus：通道的核心契约

`ICanBus` 代表一个已打开的 CAN 通道，它把「打开/关闭、缓冲控制、帧收发、事件通知」全部收敛到一个接口：

```csharp
public interface ICanBus : IDisposable
{
    IBusRTOptionsConfigurator Options { get; }   // 只读运行时选项
    BusState BusState { get; }                   // 当前总线/控制器状态
    BusNativeHandle NativeHandle { get; }        // 底层原生句柄（互操作用）

    void Reset();                                // 复位通道
    void ClearBuffer();                          // 清空内部缓冲

    // 发送（同步）—— 返回被底层接受的帧数
    int Transmit(IEnumerable<CanFrame> frames, int timeOut = 0);
    int Transmit(ReadOnlySpan<CanFrame> frames, int timeOut = 0);
    int Transmit(in CanFrame frame, int timeOut = 0);

    // 接收（同步）—— 返回在超时窗口内收到的帧
    IReadOnlyList<CanReceiveData> Receive(int count = 1, int timeOut = 0);

    // 发送 / 接收（异步）
    Task<int> TransmitAsync(IEnumerable<CanFrame> frames, int timeOut = 0, CancellationToken ct = default);
    Task<IReadOnlyList<CanReceiveData>> ReceiveAsync(int count = 1, int timeOut = 0, CancellationToken ct = default);

    // 异步流（.NET 8+）
    IAsyncEnumerable<CanReceiveData> GetFramesAsync(CancellationToken ct = default);

    // 事件
    [Obsolete] event EventHandler<CanReceiveData> FrameReceived;
    event EventHandler<CanReceiveDataView> FrameObserved;
    event EventHandler<ICanErrorInfo> ErrorFrameReceived;
    event EventHandler<Exception> BackgroundExceptionOccurred;
    event EventHandler<Exception> FaultOccurred;
}
```

### 4.1.1 关于 `timeOut` 语义

CanKit 对所有 `timeOut` 参数采用统一约定：

- `-1`：无限等待；
- `0`：不等待，立即返回；
- `> 0`：毫秒超时。

但请注意接口注释中的反复强调：

> *实际行为取决于适配器/驱动，并非所有硬件都会遵循。*

例如 PCAN、Kvaser 往往忽略 **发送** 超时（写驱动缓冲即时返回），而 SocketCAN 对收发超时都有较好支持。这种「统一接口 + 差异行为」的取舍，是 CanKit 的一贯风格（详见附录 C 行为矩阵）。

### 4.1.2 强类型扩展 `ICanBus<out TConfigurator>`

为了让使用者拿到厂商专属的运行时配置器，CanKit 提供了泛型版本：

```csharp
public interface ICanBus<out TConfigurator> : ICanBus
    where TConfigurator : IBusRTOptionsConfigurator
{
    new TConfigurator Options { get; }
}
```

于是 `VirtualBus : ICanBus<VirtualBusRtConfigurator>` 既能当作通用 `ICanBus` 使用，又能暴露厂商特有选项。`out`（协变）让 `ICanBus<Derived>` 可以安全地赋给 `ICanBus<Base>`。

## 4.2 ICanDevice：设备级抽象

`ICanDevice` 比 `ICanBus` 更「物理」——它代表一块设备（可能含多个通道）。在 CanKit 中，多数适配器用 `NullDevice<T>` 实现它，因为**真正的资源打开发生在总线（通道）创建时**：

```csharp
public interface ICanDevice : IDisposable
{
    IDeviceRTOptionsConfigurator Options { get; }
}

public interface ICanDevice<out TConfigurator> : ICanDevice
    where TConfigurator : IDeviceRTOptionsConfigurator
{
    new TConfigurator Options { get; }
}
```

设备与总线的生命周期由 `IOwnership` 绑定：`CanBus.Open` 会把 `DeviceOwner` 附加到总线上，**总线释放时自动释放设备**（第 7 章详解）。

## 4.3 ITransceiver：协议编解码的落点

`ITransceiver` 是「帧 ↔ 厂商原始报文」的编解码层，也是经典 CAN 与 CAN FD 分野的地方：

```csharp
public interface ITransceiver
{
    int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, IEnumerable<CanFrame> frames);
    int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, ReadOnlySpan<CanFrame> frames);
    int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, in CanFrame frame);
    IEnumerable<CanReceiveData> Receive(ICanBus<IBusRTOptionsConfigurator> bus, int count = 1, int timeOut = 0);
}
```

注意两点设计：

1. **收发器接收 `ICanBus` 作为参数**，而不是持有它。这样同一个收发器实例可被多个通道复用，且便于测试（传入 mock bus）。
2. **`Receive` 返回 `IEnumerable<CanReceiveData>`**（惰性序列）。PCAN 的实现里就是 `yield return` 逐帧读取，天然适配「一次读 N 帧」的轮询模式。

## 4.4 事件模型

`ICanBus` 暴露五类事件，构成 CanKit 的「被动接收 + 诊断」体系：

| 事件 | 参数 | 触发时机 |
| --- | --- | --- |
| `FrameReceived` | `CanReceiveData` | 收到新帧（**已过时**，改用 `FrameObserved`） |
| `FrameObserved` | `CanReceiveDataView` | 收到新帧（只读视图，推荐） |
| `ErrorFrameReceived` | `ICanErrorInfo` | 控制器检测到总线错误帧 |
| `BackgroundExceptionOccurred` | `Exception` | 后台收发循环发生非致命异常 |
| `FaultOccurred` | `Exception` | 连接中断 / 致命驱动错误 |

### 4.4.1 为什么有 FrameReceived 和 FrameObserved 两个

`FrameReceived` 曾把 `CanFrame` 的所有权直接交给订阅者，容易引发「谁来 Dispose」的困惑。`FrameObserved` 改为传递 `CanReceiveDataView`——一个纯只读快照，**订阅者不拥有内存、不应保存**，从而明确了帧的生存期：

```csharp
// 推荐：FrameObserved，只读视图
bus.FrameObserved += (_, rec) =>
{
    var f = rec.CanFrame;              // CanFrameView
    Console.WriteLine($"RX {f.FrameKind} ID=0x{f.ID:X} DLC={f.Dlc}");
};

// 兼容：FrameReceived（已标记 Obsolete）
#pragma warning disable CS0618
bus.FrameReceived += (_, rec) => { /* rec.CanFrame 为 CanFrame */ };
#pragma warning restore CS0618
```

### 4.4.2 事件处理器的安全约束

所有后台触发的事件，其处理器都应**快速且绝不抛异常**。CanKit 内部对订阅者回调做了保护——在 `VirtualBus.InternalDeliver` 中可以看到：

```csharp
try { var span = Volatile.Read(ref FrameObserved); span?.Invoke(this, new CanReceiveDataView(data)); }
catch (Exception e)
{
    _exceptions.Report(e, CanExceptionSource.SubscriberCallback,
        severity: _exceptionPolicy.SubscriberCallbackSeverity,
        message: "Virtual FrameObserved handler threw an exception.");
}
```

即使订阅者抛异常，也不会打断后台接收循环。

## 4.5 枚举全集（CanEnums.cs）

`CanEnums.cs` 汇总了 CanKit 的协议级枚举，值得通读一遍：

- **`FrameErrorType`**（`[Flags]`）：错误类型位标志——`TxTimeout`、`ArbitrationLost`、`ProtocolViolation`、`AckError`、`BusOff`、`DeviceError` 等。
- **`CanControllerStatus`**（`[Flags]`）：控制器状态——`RxOverflow`、`TxWarning`、`RxPassive`、`Active` 等。
- **`CanProtocolViolationType`**：协议违规细分——`Bit`、`Form`、`Stuff`、`Bit0`、`Bit1`、`Overload` 等。
- **`FrameErrorLocation`**：错误发生位置（`StartOfFrame`…`Intermission`，以及被动错误标志等扩展位）。
- **`CanTransceiverStatus`**：收发器物理状态（`CanHShortToGnd`、`CanLShortToCanH` 等），用于诊断线束故障。
- **`FrameDirection`**：`Tx` / `Rx`。
- **`CanFeature`**（`[Flags]`）：设备能力标志，下一节详述。
- **`TxRetryPolicy`**：`AlwaysRetry` / `NoRetry`。
- **`ChannelWorkMode`**：`Normal` / `ListenOnly` / `Echo`。
- **`CanFilterIDType`**：`Standard` / `Extend`。
- **`BusState`**：`None` / `ErrActive` / `ErrWarning` / `ErrPassive` / `BusOff`。

这些枚举不是「凑数」的，它们直接映射到第 12 章的错误诊断能力。

## 4.6 结构体全集（CanStructs.cs）

### 4.6.1 接收结果 CanReceiveData

```csharp
public readonly record struct CanReceiveData(CanFrame CanFrame)
{
    public TimeSpan ReceiveTimestamp { get; init; }     // 设备（硬件）时间戳
    public DateTime SystemTimestamp { get; init; } = DateTime.Now;  // 系统时间
    public bool IsEcho { get; init; }                   // 是否为发送回显
}
```

对应的只读视图 `CanReceiveDataView`：

```csharp
public readonly struct CanReceiveDataView(CanReceiveData ReceiveData)
{
    public CanFrameView CanFrame { get; } = new(ReceiveData.CanFrame);
    public TimeSpan ReceiveTimestamp { get; } = ReceiveData.ReceiveTimestamp;
    public DateTime SystemTimestamp { get; } = ReceiveData.SystemTimestamp;
    public bool IsEcho { get; } = ReceiveData.IsEcho;
}
```

`IsEcho` 用于区分「自己发出的回显帧」和「来自其他节点的真实接收帧」——在回环（Echo）模式或某些硬件上尤其重要。

### 4.6.2 错误计数与原生句柄

```csharp
public readonly record struct CanErrorCounters
{
    public int TransmitErrorCounter { get; init; }  // TEC
    public int ReceiveErrorCounter  { get; init; }  // REC
    public override string ToString() => $"TEC:{TransmitErrorCounter}, REC:{ReceiveErrorCounter}";
}

public readonly struct BusNativeHandle(nint value)
{
    public readonly nint HandleValue = value;
    public static readonly BusNativeHandle Zero = new(0);
}
```

`BusNativeHandle` 是对厂商句柄 / 文件描述符的**不透明封装**，仅用于与原生 SDK 互操作，实例释放后不应缓存。

### 4.6.3 位时序结构

`CanStructs.cs` 还定义了时序三件套，供第 11 章使用：

```csharp
public readonly record struct BitTimingSegments(uint Brp, uint Tseg1, uint Tseg2, uint Sjw)
{
    public uint Ntq => 1 + Tseg1 + Tseg2;                       // 每比特 TQ 数
    // 采样点（千分比）：(1 + TSEG1) / Ntq * 1000
}

public readonly record struct CanClassicTiming(CanPhaseTiming Nominal, uint? clockMHz);
public readonly record struct CanFdTiming(CanPhaseTiming Nominal, CanPhaseTiming Data, uint? clockMHz);
```

其中 `CanPhaseTiming` 支持两种指定方式：**目标比特率 + 采样点**，或**直接给底层分段**。这种「双模式」设计兼顾了易用性与精确控制。

## 4.7 能力模型：CanFeature 与 Capability

CanKit 用 `CanFeature` 位标志描述「设备/通道支持哪些功能」：

```csharp
[Flags]
public enum CanFeature
{
    CanClassic    = 1 << 0,   // 经典 CAN
    CanFd         = 1 << 1,   // CAN FD
    MaskFilter    = 1 << 2,   // 掩码过滤
    CyclicTx      = 1 << 3,   // 硬件周期发送
    BusUsage      = 1 << 4,   // 总线利用率
    ListenOnly    = 1 << 5,   // 只听模式
    Echo          = 1 << 6,   // 回环模式
    ErrorCounters = 1 << 7,   // 错误计数
    ErrorFrame    = 1 << 8,   // 错误帧
    TxRetryPolicy = 1 << 9,   // 发送重试策略
    RangeFilter   = 1 << 10,  // 范围过滤
    TxTimeOut     = 1 << 11,  // 发送超时支持
    Filters       = MaskFilter | RangeFilter,
    All           = int.MaxValue,
}
```

`Capability` 则把内置能力与厂商自定义能力打包：

```csharp
public sealed class Capability
{
    public CanFeature Features { get; }                        // 内置能力位标志
    public IReadOnlyDictionary<string, object?> Custom { get; } // 供应商自定义键值对
}
```

使用者在**打开前**就能查询能力：

```csharp
var capability = CanBus.QueryCapabilities("kvaser://0");
Console.WriteLine($"support: {capability.Features}");
```

这背后是 `ICanCapabilityProvider`（SPI）在起作用（第 8 章）。

## 4.8 过滤器：ICanFilter 与 IFilterRule

过滤是「统一接口 + 差异巨大」的典型。CanKit 抽象出两级：

```csharp
public interface ICanFilter
{
    IList<IFilterRule> FilterRules { get; }          // 硬件过滤规则
    IList<IFilterRule> SoftwareFilterRules { get; }  // 软件回退过滤规则
}

public interface IFilterRule
{
    Func<CanFrame, bool> Build();     // 编译为谓词
    CanFilterIDType FilterIdType { get; }  // Standard / Extend
}
```

要点：

- **规则可编译为谓词**（`Build()` 返回 `Func<CanFrame, bool>`），因此软件过滤只是一个 LINQ 式的判定。
- **硬件规则与软件回退规则分列**，让「一部分交给硬件、一部分留给软件」成为可能。
- 初始化时通过配置器声明：

```csharp
cfg.SoftwareFeaturesFallBack(CanFeature.Filters)
   .RangeFilter(0x100, 0x1FF, CanFilterIDType.Standard);
// 或
cfg.AccMask(0x123, 0x7FF, CanFilterIDType.Standard);
```

各家支持的过滤类型不同：PCAN 支持范围过滤，Kvaser 支持掩码，SocketCAN 走内核 `can_raw` 掩码过滤，ZLG 每通道通常只允许一种规则类型。不一致时，`SoftwareFeaturesFallBack` 会启用软件兜底（第 13 章、附录 C）。

## 4.9 选项与配置器接口

`IOptionsConfigurator.cs` 定义了三层接口体系：

```
ICanOptionsConfigurator                      // 基础：Features / Capabilities
├── IDeviceRTOptionsConfigurator             // 设备运行时（只读）
├── IBusRTOptionsConfigurator                // 通道运行时（只读）
├── IDeviceInitOptionsConfigurator           // 设备初始化（可写）
└── IBusInitOptionsConfigurator              // 通道初始化（可写）
```

`IBusInitOptionsConfigurator` 是使用者最常打交道的接口，提供了丰富的链式方法（节选）：

```csharp
IBusInitOptionsConfigurator Baud(uint bitrate);
IBusInitOptionsConfigurator TimingClassic(uint bitrate);
IBusInitOptionsConfigurator TimingFd(uint nominal, uint data);
IBusInitOptionsConfigurator InternalRes(bool enabled);
IBusInitOptionsConfigurator SetProtocolMode(CanProtocolMode mode);
IBusInitOptionsConfigurator SetWorkMode(ChannelWorkMode mode);
IBusInitOptionsConfigurator RangeFilter(int min, int max, CanFilterIDType idType);
IBusInitOptionsConfigurator AccMask(int accCode, int accMask, CanFilterIDType idType);
IBusInitOptionsConfigurator EnableErrorInfo();
IBusInitOptionsConfigurator UseChannelIndex(int index);
IBusInitOptionsConfigurator UseChannelName(string name);
IBusInitOptionsConfigurator SetAsyncBufferCapacity(int capacity);
IBusInitOptionsConfigurator BufferAllocator(IBufferAllocator allocator);
IBusInitOptionsConfigurator ExceptionPolicy(CanExceptionPolicy policy);
IBusInitOptionsConfigurator SoftwareFeaturesFallBack(CanFeature fallback);
IBusInitOptionsConfigurator Custom(string key, object value);   // 厂商专属参数透传
```

其中 `Custom(key, value)` 是一个**逃生舱（escape hatch）**：当某个厂商有特殊参数，而统一接口无法表达时，可通过它把任意键值对透传给适配器，避免为个别需求污染公共接口。

### 4.9.1 配置器的实现基类

CanKit 为配置器提供了基类 `CallOptionsConfigurator<TOption, TSelf>`，其中 `UpdateSoftwareFeatures` 负责在运行时合并软件回退能力：

```csharp
public abstract class CallOptionsConfigurator<TOption, TSelf>
    where TOption : class, ICanOptions
    where TSelf : CallOptionsConfigurator<TOption, TSelf>
{
    protected CanFeature _feature;
    protected TOption? _options;
    private CanFeature _softwareFeature;

    public virtual TSelf Init(TOption options) { _options = options; _feature = options.Features; return (TSelf)this; }

    public TSelf UpdateSoftwareFeatures(CanFeature softwareFeatures)
    {
        _feature &= ~_softwareFeature;   // 移除旧的软件能力
        _softwareFeature = softwareFeatures;
        _feature |= softwareFeatures;    // 叠加新的
        return (TSelf)this;
    }
}
```

`CRTP`（奇异递归模板）风格的 `TSelf` 让链式调用返回具体类型，兼顾了泛型复用与流畅 API。

## 本章小结

- `ICanBus` 是核心契约，统一了收发、缓冲、事件与诊断；泛型版本暴露厂商专属选项。
- `ICanDevice` / `ITransceiver` 分别抽象「设备」与「协议编解码」，由 `IOwnership` 绑定生命周期。
- 事件采用「推」范式，`FrameObserved` 取代 `FrameReceived`，订阅者回调受保护。
- `CanEnums.cs` / `CanStructs.cs` 是全库的「协议词典」，值得通读。
- `CanFeature` / `Capability` 描述能力；`ICanFilter` / `IFilterRule` 抽象过滤并支持软件回退。
- 四层配置器接口区分「初始化/运行时」与「可写/只读」，`Custom(key, value)` 提供逃生舱。

## 延伸阅读

- [第 7 章 门面与端点系统](07-endpoints-facade.md) —— 看配置器如何被实际填充。
- [第 8 章 SPI 扩展接口](08-spi-interfaces.md) —— `ICanCapabilityProvider` 如何嗅探能力。
- 源码目录：`CanKit.Abstractions/API/`。

---

[← 上一章：整体架构与分层](03-architecture.md) | [返回目录](README.md) | [下一章：统一帧模型 →](05-frame-model.md)



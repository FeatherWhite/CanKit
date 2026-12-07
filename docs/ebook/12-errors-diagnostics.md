# 第 12 章 错误处理与诊断

> CAN 是「会出错的网络」：电磁干扰、线束断路、节点掉线都会产生错误。CanKit 的错误体系分为「异常」「事件」「错误帧信息」三层，本章逐一拆解。

## 12.1 三层错误模型

```
┌──────────────────────────────────────────────────────────┐
│ ① 异常（Exceptions）—— 同步调用失败                       │
│    CanKitException 及其子类；Open/Transmit/Configure 抛出  │
├──────────────────────────────────────────────────────────┤
│ ② 事件（Events）—— 异步/后台异常                         │
│    BackgroundExceptionOccurred / FaultOccurred            │
├──────────────────────────────────────────────────────────┤
│ ③ 错误帧信息（ICanErrorInfo）—— 总线级物理错误            │
│    ErrorFrameReceived；含 TEC/REC、错误位置、收发器状态   │
└──────────────────────────────────────────────────────────┘
```

- **异常**用于「我调用你失败了」；
- **事件**用于「后台循环出问题了」；
- **错误帧信息**用于「总线/控制器检测到物理错误」。

## 12.2 异常体系

### 12.2.1 统一错误码

```csharp
public enum CanKitErrorCode
{
    Unknown = 0,
    DeviceCreationFailed = 1001,
    DeviceDisposed = 1002,
    DeviceNotOpen = 1003,

    ChannelOptionTypeMismatch = 2001,
    ChannelInitializationFailed = 2002,
    ChannelDisposed = 2003,
    ChannelFaulted = 2004,
    ChannelConfigurationInvalid = 2005,

    TransceiverMismatch = 3001,
    ProviderMismatch = 3002,
    FactoryDeviceMismatch = 3003,

    FilterConfigurationConflict = 4001,
    FeatureNotSupported = 5001,
    TransportOperationFailed = 6001,

    NativeCallFailed = 9000,
    NativeLibraryNotFound = 9001,
}
```

错误码按「域」分段：设备 1xxx、通道 2xxx、收发器 3xxx、过滤 4xxx、能力 5xxx、传输 6xxx、原生 9xxx。这种分段让定位问题非常高效。

### 12.2.2 异常基类与子类

```csharp
public class CanKitException : Exception
{
    public CanKitException(CanKitErrorCode errorCode, string message,
        uint? nativeErrorCode = null, Exception? innerException = null) : base(message, innerException)
    {
        ErrorCode = errorCode;
        NativeErrorCode = nativeErrorCode;
    }
    public CanKitErrorCode ErrorCode { get; }
    public uint? NativeErrorCode { get; }
}
```

主要子类：

| 异常 | 错误码 | 何时抛出 |
| --- | --- | --- |
| `CanFactoryException` | `DeviceCreationFailed` | 工厂创建失败 |
| `CanBusCreationException` | `ChannelInitializationFailed` | 总线创建失败 |
| `CanOptionTypeMismatchException` | `ChannelOptionTypeMismatch` | 选项类型不匹配 |
| `CanFeatureNotSupportedException` | `FeatureNotSupported` | 设备不支持某能力 |
| `CanProviderMismatchException` | `ProviderMismatch` | Provider 类型不匹配 |
| `CanFactoryDeviceMismatchException` | `FactoryDeviceMismatch` | 工厂与设备类型不匹配 |
| `CanNativeCallException` | `NativeCallFailed` / `NativeLibraryNotFound` | 原生调用失败 / 库未加载 |

`CanNativeCallException` 额外携带 `Operation`（失败的操作名），并允许指定库级错误码：

```csharp
public class CanNativeCallException : CanBusException
{
    public CanNativeCallException(string operation, string message,
        CanKitErrorCode errorCode, uint? nativeErrorCode = null, Exception? innerException = null)
        : base(errorCode, $"{message} (Operation: {operation})", nativeErrorCode, innerException)
    { Operation = operation; }
    public string Operation { get; }
}
```

## 12.3 原生库加载失败：可诊断的错误

驱动未安装、或位数不匹配（32 位进程加载 64 位 DLL）是最常见的入门障碍。CanKit 在 `NativeLibraryLoad` 中把它封装成**信息丰富**的异常：

```csharp
public static class NativeLibraryLoad
{
    // 判断异常（或其内部异常）是否为原生映像加载失败
    public static bool IsFailure(Exception exception)
    {
        for (var current = exception; current != null; current = current.InnerException)
        {
            if (current is CanNativeCallException { ErrorCode: CanKitErrorCode.NativeLibraryNotFound })
                return false;                                     // 已包装过，避免重复包装
            if (current is DllNotFoundException or BadImageFormatException)
                return true;
        }
        return false;
    }

    // 生成「带库名、厂商运行时、位数、搜索路径」的可读消息
    public static string FormatMessage(string libraryName, string vendorRuntime, Exception? cause = null)
    {
        var bitness = Environment.Is64BitProcess ? "64-bit" : "32-bit";
        var mismatch = HasBadImage(cause)
            ? $" The loaded image is invalid or does not match this {bitness} process."
            : string.Empty;

        return $"Native library '{libraryName}' could not be loaded.{mismatch} " +
               $"Install the {vendorRuntime} and ensure '{libraryName}' is on the DLL search path for this {bitness} process.";
    }
}
```

于是用户看到的不再是干瘪的 `DllNotFoundException`，而是一句**可操作**的提示：

> Native library 'PCANBasic.dll' could not be loaded. The loaded image is invalid or does not match this 64-bit process. Install the PCAN-Basic runtime and ensure 'PCANBasic.dll' is on the DLL search path for this 64-bit process.

CHANGELOG 的 `Unreleased` 记录了这一增强：各厂商适配器在首次原生调用处，把 `DllNotFoundException` / `BadImageFormatException` 包装为**适配器专属的 `CanNativeCallException`**，并保留原始异常。

## 12.4 事件模型：后台异常与故障

第 4 章介绍了两个关键事件，这里深入其语义：

| 事件 | 语义 | 典型场景 |
| --- | --- | --- |
| `BackgroundExceptionOccurred` | 后台收发循环中的**非致命**异常 | 瞬时 IO 错误、订阅者回调抛异常 |
| `FaultOccurred` | **致命**故障，通道可能已不可用 | 设备拔出、驱动崩溃、不可恢复错误 |

两者都由 `CanBusExceptionDispatcher` 统一上报（下一节）。设计上的关键约定：

- 事件可能在**后台线程**触发；
- 处理器必须**快速且不抛异常**；
- `FaultOccurred` 至多触发一次（用 `_faulted` 标志去重）。

## 12.5 CanExceptionPolicy：异常分级策略

不同异常对业务的严重程度不同。`CanExceptionPolicy` 用「阈值」把异常映射到三类处理动作：

```csharp
public sealed class CanExceptionPolicy
{
    public static CanExceptionPolicy Default { get; set; } = new();

    public CanExceptionSeverity LogThreshold { get; init; } = CanExceptionSeverity.Error;
    public CanExceptionSeverity BackgroundEventThreshold { get; init; } = CanExceptionSeverity.Debug;
    public CanExceptionSeverity FaultThreshold { get; init; } = CanExceptionSeverity.Fault;
    public CanExceptionSeverity AsyncReceiverFailThreshold { get; init; } = CanExceptionSeverity.Fault;
    public CanExceptionSeverity SubscriberCallbackSeverity { get; init; } = CanExceptionSeverity.Error;
    public bool IgnoreOperationCanceledException { get; init; } = true;
    public Func<Exception, CanExceptionSource, CanExceptionSeverity>? Classifier { get; init; }

    internal CanExceptionSeverity Classify(Exception exception, CanExceptionSource source)
    {
        if (exception is OperationCanceledException) return CanExceptionSeverity.Info;
        if (exception is CanBusDisposedException && source == CanExceptionSource.BackgroundLoop)
            return CanExceptionSeverity.Info;
        if (exception is CanKitException) return CanExceptionSeverity.Error;
        return CanExceptionSeverity.Error;
    }
}
```

关键设计：

- **`IgnoreOperationCanceledException = true`**：取消异常默认被忽略（因为它通常是**预期内**的）；
- **`Classifier` 可插拔**：业务可注入自己的分类函数，覆盖内置 `Classify`；
- **四个阈值**分别决定「是否记日志」「是否触发 Background 事件」「是否让异步接收者失败」「是否判定为 Fault」。

可通过初始化配置器注入策略：

```csharp
using var bus = CanBus.Open("pcan://PCAN_USBBUS1", cfg =>
    cfg.ExceptionPolicy(new CanExceptionPolicy
    {
        LogThreshold = CanExceptionSeverity.Warning,
        FaultThreshold = CanExceptionSeverity.Error
    }));
```

## 12.6 CanBusExceptionDispatcher：统一分发器

`CanBusExceptionDispatcher` 是错误上报的「中枢」，把一次 `Report` 分派到四个出口：

```csharp
public void Report(Exception exception, CanExceptionSource source,
    CanExceptionSeverity? severity = null, string? message = null)
{
    if (exception == null) throw new ArgumentNullException(nameof(exception));

    if (_policy.IgnoreOperationCanceledException && exception is OperationCanceledException)
        return;                                                    // 忽略取消

    var effectiveSeverity = severity
        ?? (_policy.Classifier?.Invoke(exception, source) ?? _policy.Classify(exception, source));
    var logMessage = message ?? $"{_component} exception ({source}, {effectiveSeverity}).";

    // ① 日志（best-effort）
    try
    {
        if (effectiveSeverity >= _policy.LogThreshold)
        {
            if (effectiveSeverity >= CanExceptionSeverity.Error) CanKitLogger.LogError(logMessage, exception);
            else CanKitLogger.LogWarning(logMessage, exception);
        }
    }
    catch { /* best-effort logging only */ }

    var shouldNotify   = effectiveSeverity >= _policy.BackgroundEventThreshold;
    var shouldFailAsync = effectiveSeverity >= _policy.AsyncReceiverFailThreshold;
    var shouldFault    = effectiveSeverity >= _policy.FaultThreshold;

    // ② 让异步接收者感知（写入 AsyncFramePipe 的异常脉冲）
    if (shouldFailAsync) { try { _failAsyncReceivers(exception); } catch { } }

    // ③ 故障：只触发一次，并停止后台循环
    if (shouldFault && Interlocked.Exchange(ref _faulted, 1) == 0)
    {
        try { _raiseFault(exception); } catch { }
        try { _stopBackground(); } catch { }
    }

    // ④ 后台异常事件
    if (shouldNotify) { try { _raiseBackground(exception); } catch { } }
}
```

它通过构造函数注入五个回调，与具体总线解耦：

```csharp
_exceptions = new CanBusExceptionDispatcher(
    "Vector CAN bus",
    _exceptionPolicy,
    raiseBackground: ex => { try { Volatile.Read(ref BackgroundExceptionOccurred)?.Invoke(this, ex); } catch { } },
    raiseFault:       ex => { try { Volatile.Read(ref FaultOccurred)?.Invoke(this, ex); } catch { } },
    stopBackground:   () => { },
    failAsyncReceivers: ex => { try { _asyncRx.ExceptionOccured(ex); } catch { } });
```

注意 `failAsyncReceivers` 直接调用 `AsyncFramePipe.ExceptionOccured`——这正是第 9 章 `_exceptionPulse` 的入口。**后台致命异常 → 停止循环 → 唤醒所有挂起的异步接收者**，形成一条完整链路。

所有回调都用 `try/catch {}` 包裹：**错误上报本身绝不能成为新的错误源**。

## 12.7 日志：CanKitLogger

CanKit 内置一个可插拔的日志门面：

```csharp
public static class CanKitLogger
{
    private static Action<CanKitLogEntry> _logHandler = DefaultLogHandler;

    public static void Configure(Action<CanKitLogEntry> handler) => _logHandler = handler ?? throw ...;

    public static void Log(CanKitLogLevel level, string message, Exception? exception = null)
    {
        var entry = new CanKitLogEntry(DateTime.UtcNow, level, message, exception);
        _logHandler?.Invoke(entry);
    }

    public static void LogError(string message, Exception? exception = null) => Log(CanKitLogLevel.Error, message, exception);
    public static void LogWarning(string message, Exception? exception = null) => Log(CanKitLogLevel.Warning, message, exception);

    private static void DefaultLogHandler(CanKitLogEntry entry)
    {
#if DEBUG
        Debug.WriteLine(entry.ToString());
#endif
    }
}
```

使用方式——在应用启动时替换为你的日志框架：

```csharp
CanKitLogger.Configure(entry => myLogger.Log(entry.Level, entry.Message, entry.Exception));
```

默认处理器**只在 DEBUG 构建下输出到 `Debug`**，因此在 Release 下不会污染控制台。

## 12.8 错误帧信息：ICanErrorInfo

当 CAN 控制器检测到物理总线错误时，可通过 `ErrorFrameReceived` 事件获得 `ICanErrorInfo`。它是 CanKit 诊断能力最丰富的类型：

```csharp
public interface ICanErrorInfo
{
    FrameErrorType Type { get; init; }                                   // 错误类型（位标志）
    CanControllerStatus ControllerStatus { get; init; }                  // 控制器状态
    CanProtocolViolationType ProtocolViolation { get; init; }            // 协议违规细分
    FrameErrorLocation ProtocolViolationLocation { get; init; }          // 违规发生位置
    CanTransceiverStatus TransceiverStatus { get; init; }                // 收发器物理状态
    DateTime SystemTimestamp { get; init; }                              // 系统时间戳
    uint RawErrorCode { get; init; }                                     // 原始错误码
    TimeSpan? DeviceTimeSpan { get; init; }                              // 设备时间偏移
    FrameDirection Direction { get; init; }                              // Tx / Rx
    byte? ArbitrationLostBit { get; init; }                              // 仲裁丢失位（0–31）
    CanErrorCounters? ErrorCounters { get; init; }                       // TEC / REC
    CanFrame? Frame { get; init; }                                       // 关联的原始帧
}
```

这些字段的能力因适配器而异（附录 C）。例如：

- **PCAN**：可提供错误类型与计数；
- **Kvaser**：可提供较细的协议违规与位置；
- **SocketCAN**：提供 `can_frame` 中的错误类与位置；
- **Vector**：错误计数需主动请求；
- **Virtual**：可手工注入错误（用于测试）。

订阅示例：

```csharp
var bus = CanBus.Open("socketcan://can0", cfg => cfg.EnableErrorInfo());

bus.ErrorFrameReceived += (s, err) =>
{
    Console.WriteLine($"Error: {err.Type} @ {err.SystemTimestamp:O}; TEC/REC={err.ErrorCounters}");
    if (err.ProtocolViolation != CanProtocolViolationType.None)
        Console.WriteLine($"  违规: {err.ProtocolViolation} @ {err.ProtocolViolationLocation}");
};
```

> 注意：**必须**在打开时调用 `EnableErrorInfo()`（即 `AllowErrorInfo = true`），否则部分适配器不会上报错误帧，订阅也会抛 `CanBusConfigurationException`。

## 12.9 便捷扩展：CanKitExtension

`CanKitExtension` 提供两个实用工具。

### 12.9.1 取错误帧原始数据

```csharp
public static ReadOnlySpan<byte> RawData(this ICanErrorInfo e)
    => (e?.Frame) is { } f ? f.Data.Span : ReadOnlySpan<byte>.Empty;
```

### 12.9.2 由 TEC/REC 推断控制器状态

```csharp
public static CanControllerStatus ToControllerStatus(int rec, int tec,
    int warningLimit = 96, int passiveLimit = 128)
{
    var s = CanControllerStatus.None;
    if (rec == 0 && tec == 0) return s;

    if (rec >= passiveLimit) s |= CanControllerStatus.RxPassive;
    else if (rec >= warningLimit) s |= CanControllerStatus.RxWarning;

    if (tec >= passiveLimit) s |= CanControllerStatus.TxPassive;
    else if (tec >= warningLimit) s |= CanControllerStatus.TxWarning;

    if (rec < warningLimit && tec < warningLimit)
        s |= CanControllerStatus.Active;

    return s;
}
```

这段逻辑把第 1 章的 CAN 错误状态机（Error Active / Warning / Passive）**数值化**了：超过 `warningLimit`（默认 96）为 Warning，超过 `passiveLimit`（默认 128）为 Passive。适配器可用它把两个计数器翻译成统一的状态枚举。

### 12.9.3 能力校验

```csharp
public static class CanKitErr
{
    public static void ThrowIfNotSupport(CanFeature deviceFeatures, CanFeature checkFeature)
    {
        if ((deviceFeatures & checkFeature) == checkFeature) return;
        throw new CanFeatureNotSupportedException(checkFeature, deviceFeatures);
    }
}
```

在配置阶段校验「设备是否支持某能力」，例如「请求 FD 但设备只支持经典 CAN」时抛出 `CanFeatureNotSupportedException`。

## 12.10 诊断最佳实践

```csharp
// 1) 应用启动时重定向日志
CanKitLogger.Configure(e => myLogger.Write(e.Level, e.ToString()));

// 2) 打开时按需启用错误信息
using var bus = CanBus.Open(ep, cfg => cfg
    .EnableErrorInfo()
    .ExceptionPolicy(new CanExceptionPolicy { LogThreshold = CanExceptionSeverity.Warning }));

// 3) 订阅三类诊断事件
bus.ErrorFrameReceived          += (s, err) => metrics.RecordError(err);
bus.BackgroundExceptionOccurred += (s, ex)  => log.Warn("background", ex);
bus.FaultOccurred               += (s, ex)  => { log.Error("fault", ex); reconnect(); };

// 4) 消费异步接收时，用 try/catch 感知后台故障
try
{
    await foreach (var f in bus.GetFramesAsync(ct)) Process(f);
}
catch (Exception ex)
{
    log.Error("receive loop failed", ex);   // 来自 _exceptionPulse 的传播
}
```

## 本章小结

- CanKit 错误体系分三层：异常（同步）、事件（后台）、错误帧信息（总线物理错误）。
- `CanKitErrorCode` 按域分段（设备/通道/收发器/过滤/能力/传输/原生），便于定位。
- `NativeLibraryLoad` 把原生库缺失/位数错误包装成信息丰富、可操作的异常。
- `CanExceptionPolicy` 用阈值把异常分级，决定日志/事件/异步失败/Fault 四种动作。
- `CanBusExceptionDispatcher` 是错误分派中枢，链路闭合到 `AsyncFramePipe` 的异常脉冲。
- `CanKitLogger` 是轻量可插拔日志门面，默认仅在 DEBUG 输出。
- `ICanErrorInfo` 提供最丰富的诊断字段；`CanKitExtension` 提供状态推断与能力校验。

## 延伸阅读

- [第 9 章 收发流水线与背压](09-async-pipeline.md) —— 异常脉冲如何唤醒异步接收。
- [第 23 章 原生互操作与 Fake 后端](23-native-interop.md) —— 原生库加载细节。
- 源码：`CanKit.Core/Diagnostics/`、`CanKit.Abstractions/API/Can/Exceptions/`。

---

[← 上一章：位时序求解器](11-bit-timing.md) | [返回目录](README.md) | [下一章：适配器共性模式 →](13-adapter-patterns.md)



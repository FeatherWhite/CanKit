# 第 10 章 周期发送与高精度定时

> 「每 100ms 发一帧」听起来简单，做起来却涉及硬件能力探测、绝对时间对齐、调度抖动等一系列问题。本章看 CanKit 如何应对。

## 10.1 硬件周期发送 vs 软件周期发送

周期发送有两种实现方式：

| 方式 | 依赖 | 精度 | 适用 |
| --- | --- | --- | --- |
| **硬件周期发送** | 设备支持（如 Kvaser 对象缓冲、SocketCAN BCM、ZLG 循环发送） | 高（由硬件计时） | 有能力的设备 |
| **软件周期发送** | 由 CanKit 用定时器 + 线程实现 | 受 OS 调度影响 | 通用回退 |

CanKit 的策略是**优先硬件、否则软件回退**。`CanFeature.CyclicTx` 表示设备支持硬件周期发送（第 4 章）。

## 10.2 IPeriodicTx 接口

无论硬件还是软件，对外都暴露统一的 `IPeriodicTx`：

```csharp
public interface IPeriodicTx : IDisposable
{
    TimeSpan Period { get; }        // 当前周期
    int RepeatCount { get; }        // 发送总次数，-1 无限
    int RemainingCount { get; }     // 剩余次数，-1 无限

    void Stop();                                                    // 停止
    void Update(CanFrame? frame = null, TimeSpan? period = null, int? repeatCount = null);  // 运行时更新
    event EventHandler? Completed;                                  // 完成事件
}
```

典型用法：

```csharp
var handle = bus.TransmitPeriodic(
    CanFrame.Classic(0x321, new byte[] { 0xAA }),
    new PeriodicTxOptions(TimeSpan.FromMilliseconds(100), repeat: -1, fireImmediately: true));

// ... 运行时调整周期
handle.Update(period: TimeSpan.FromMilliseconds(50));

// ... 停止
handle.Stop();
```

## 10.3 PeriodicTxOptions

```csharp
public readonly record struct PeriodicTxOptions
{
    public TimeSpan Period { get; init; }     // 间隔，必须 > 0
    public int Repeat { get; init; }          // 首次之后的重复次数，-1 无限
    public bool FireImmediately { get; init; }// 是否立即首发
    public bool IsInfinite => Repeat < 0;

    public PeriodicTxOptions(TimeSpan period, int repeat = -1, bool fireImmediately = true)
    {
        if (period <= TimeSpan.Zero) throw new ArgumentOutOfRangeException(nameof(period), "Period must be greater than zero.");
        if (repeat < -1) throw new ArgumentOutOfRangeException(nameof(repeat), "Repeat must be -1 (infinite) or >= 0.");
        Period = period; Repeat = repeat; FireImmediately = fireImmediately;
    }
}
```

注意 `Repeat` 的语义是「**首次之后的重复次数**」：`Repeat = 0` 表示只发一次；`Repeat = -1` 表示无限。

## 10.4 SoftwarePeriodicTx 实现剖析

`SoftwarePeriodicTx` 是软件回退的核心，其循环有几个值得学习的工程技巧。

### 10.4.1 绝对时间对齐，而非「发送后休眠」

朴素做法是「发一帧 → `Sleep(period)` → 发一帧」，但这样**误差会累积**（每次 `Sleep` 的不精确都会叠加）。CanKit 采用**绝对时间基准 + 跳拍对齐**：

```csharp
var t0 = _ctx.t0;       // 基准时刻
long n = 1;

while (!token.IsCancellationRequested)
{
    TimeSpan period;
    lock (_gate) period = _period;
    if (period != _ctx.lastPeriodApplied) _sUpdatePolicy(ref _ctx, period);

    var target = t0 + TimeSpan.FromTicks(period.Ticks * n);   // 第 n 拍的绝对目标时刻
    _sPreWait(ref _ctx, sw, target, token);                   // 睡/自旋到目标

    if (TrySendOnce()) RecordJitter(sw.Elapsed - target);     // 记录抖动
    if (DecreaseAndMaybeFinish()) break;

    // 关键：跳过落拍，保持绝对对齐
    n = Math.Max(n + 1, (long)Math.Floor((sw.Elapsed - t0).Ticks / (double)period.Ticks) + 1);
}
```

`target = t0 + period × n` 是**绝对**的，因此单次抖动不会传递到下一次。如果某次发送耗时过长（越过了一个或多个周期），`n` 会**直接跳到下一个未过期的拍点**（`Math.Floor(...) + 1`），避免「补发」造成的时间雪崩。

### 10.4.2 抖动统计

每次发送都记录「实际时刻 − 目标时刻」的偏差：

```csharp
private void RecordJitter(TimeSpan delta)
{
    long ns = (long)(delta.TotalMilliseconds * 1_000_000.0);
    Interlocked.Exchange(ref _jitterLastNs, ns);
    InterlockedExtensions.Min(ref _jitterMin, ns);
    InterlockedExtensions.Max(ref _jitterMax, ns);
    Interlocked.Add(ref _jitterCount, 1);
    Interlocked.Add(ref _jitterSumNs, ns);
}

public (long lastNs, long minNs, long maxNs, long count, long avgNs) GetJitterStats() { ... }
```

`InterlockedExtensions.Min/Max` 用 `Interlocked.CompareExchange` 实现了无锁的极值更新——这是并发统计的经典手法。

### 10.4.3 精度分级策略

软件周期发送的效果与周期长短强相关。CanKit 按周期把策略分为四档（`PrecisionTier`：Ultra / Tight / Normal / Coarse）：

```csharp
private struct TimerPolicy
{
    public PrecisionTier Tier;
    public double GuardMs;        // 预等余量（Windows）
    public int SpinBudgetUs;      // 尾段最多自旋
    public int FineYieldUs;       // Yield 阈值
    public uint TolerableDelayMs; // Windows 容差
    public bool UseThreadSleep;   // 粗粒度直接 Sleep
}
```

周期越短（如 ≤4ms 属 Ultra），越倾向「粗睡 + 精细自旋」；周期越长，越可以直接 `Sleep`。这种分级避免了「所有场景都用自旋」导致的 CPU 浪费。

此外，构造函数会对过短周期发出警告（源码注释「最小限度 2ms，小于 2ms 可靠性无法保证」）：

```csharp
if (options.Period < TimeSpan.FromMilliseconds(2))
    CanKitLogger.LogWarning("SoftwarePeriodicTx: period < 2 ms may be unstable on general-purpose OS schedulers.");
```

## 10.5 PreciseDelay：跨平台高精度延迟

`SoftwarePeriodicTx` 的 `_sPreWait` 最终依赖 `PreciseDelay`。它的思路是「**粗粒度休眠 + 细粒度自旋**」两段式：

```csharp
public static void Delay(TimeSpan delay, bool onWindowsUseTimeBeginPeriod = false,
    double spinBackoffMs = 0.8, CancellationToken ct = default)
{
    if (delay <= TimeSpan.Zero) return;

    var start = Stopwatch.GetTimestamp();
    var freq = Stopwatch.Frequency;
    var target = start + (long)(delay.TotalSeconds * freq);

    var coarseMs = Math.Max(0, delay.TotalMilliseconds - Math.Max(0.1, spinBackoffMs));
    if (coarseMs >= 0.5)
    {
        if (RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
        {
            using var _ = onWindowsUseTimeBeginPeriod ? new TimePeriodScope(1) : null;
            WindowsHighResWaitableTimer.SleepMs(coarseMs, ct);   // Windows 高精度可等待定时器
        }
        else
        {
            Task.Delay(TimeSpan.FromMilliseconds(coarseMs), ct).GetAwaiter().GetResult();
        }
    }

    // 尾段自旋，逼近精确时刻
    while (true)
    {
        ct.ThrowIfCancellationRequested();
        long now = Stopwatch.GetTimestamp();
        if (now >= target) break;

        double remainingUs = (target - now) * 1_000_000.0 / freq;
        if (remainingUs > 150) Thread.SpinWait(200);
        else { while (Stopwatch.GetTimestamp() < target) { } break; }
    }
}
```

关键设计：

- **先睡后旋**：把 `delay - spinBackoffMs` 交给系统休眠（省 CPU），最后 `spinBackoffMs`（默认 0.8ms）用自旋精确命中。
- **`Stopwatch` 作为时间基准**：`Stopwatch.GetTimestamp()` 基于高性能计数器，不受系统时钟调整影响（CHANGELOG 中记录了从 `Environment.TickCount` 迁移到 `Stopwatch` 的改进）。
- **平台差异化**：
  - Windows 上使用 **高精度可等待定时器**（`CreateWaitableTimerEx` + `CREATE_WAITABLE_TIMER_HIGH_RESOLUTION`）；
  - 其他平台用 `Task.Delay`。

### 10.5.1 Windows 高精度定时器

`WindowsHighResWaitableTimer` 封装了 Win32 API：

```csharp
private const uint CREATE_WAITABLE_TIMER_HIGH_RESOLUTION = 0x00000002;

[DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
private static extern SafeWaitHandle CreateWaitableTimerEx(
    IntPtr lpTimerAttributes, string lpTimerName, uint dwFlags, uint dwDesiredAccess);
```

CHANGELOG 的 `0.5.6` 记录：

> *Reworked Windows precision delays to use safe wait handles, respond directly to cancellation, and fall back when high-resolution waitable timers are unavailable.*

即：使用 `SafeWaitHandle`（避免句柄泄漏）、直接响应取消令牌、并在高精度定时器不可用时优雅回退。这是「跨平台高精度」必须要处理的兼容性细节。

## 10.6 入口：TransmitPeriodic

周期发送的统一入口是 `ICanBus.TransmitPeriodic`（在总线扩展方法中）：

```csharp
var handle = bus.TransmitPeriodic(
    CanFrame.Classic(0x321, new byte[] { 0xAA }),
    new PeriodicTxOptions(TimeSpan.FromMilliseconds(100)));
```

其内部逻辑是：

```
若设备支持 CanFeature.CyclicTx（硬件周期发送） → 用硬件实现
否则                                          → new SoftwarePeriodicTx(...)
```

各家适配器的硬件周期发送实现各不相同：

| 适配器 | 硬件周期发送 |
| --- | --- |
| Kvaser | 对象缓冲（object buffers），可用时启用 |
| ZLG | 内置循环发送特性（supported devices） |
| SocketCAN | BCM（Broadcast Manager），`BCMPeriodicTx.cs` |
| Kvaser/PCAN | 视型号，否则软件回退 |
| Virtual / 通用 | 软件回退 |

无论哪条路径，都返回统一的 `IPeriodicTx`，使用者无需关心底层差异。

## 10.7 抖动与实时性提醒

软件周期发送受操作系统调度影响，CanKit 坦率地在多处做了提示与统计：

- 周期 < 2ms 时打印警告；
- 提供 `GetJitterStats()` 供业务监控抖动；
- 线程优先级提升（`TryRaiseThreadPriority` → `AboveNormal`）。

> **实践建议**：对时序要求严格的场景（如某些诊断定时、网关转发），优先选择支持硬件周期发送的设备；软件回退适合对抖动容忍度较高的场景，且周期不建议低于 5–10ms。

## 本章小结

- 周期发送「硬件优先、软件回退」，统一由 `IPeriodicTx` 暴露。
- `PeriodicTxOptions.Repeat` 语义是「首次之后的重复次数」，`-1` 为无限。
- `SoftwarePeriodicTx` 用**绝对时间基准 + 跳拍对齐**避免误差累积，并统计抖动。
- 精度分级（Ultra/Tight/Normal/Coarse）让不同周期采用不同的休眠/自旋策略。
- `PreciseDelay` 用「粗睡 + 自旋」实现跨平台高精度延迟，Windows 上使用高精度可等待定时器。
- `TransmitPeriodic` 是统一入口，按 `CanFeature.CyclicTx` 选择硬件或软件实现。

## 延伸阅读

- [第 11 章 位时序求解器](11-bit-timing.md)
- [第 16 章 SocketCAN 适配器](16-socketcan.md) —— BCM 硬件周期发送。
- 源码：`CanKit.Core/Utils/SoftwarePeriodicTx.cs`、`PreciseDelay.cs`。

---

[← 上一章：收发流水线与背压](09-async-pipeline.md) | [返回目录](README.md) | [下一章：位时序求解器 →](11-bit-timing.md)


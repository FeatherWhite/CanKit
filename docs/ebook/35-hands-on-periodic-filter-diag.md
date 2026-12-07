# 第 35 章 里程碑 7：周期发送、过滤与诊断

> **目标**：补上「工程三件套」——周期性发送、可回退的过滤、可观测的诊断。
> **验收**：周期发送 100 帧且周期偏差可控；过滤规则生效；异常可从事件中观测。

## 35.1 目标拆解

| 能力 | 交付物 | 对应 CanKit |
| --- | --- | --- |
| 周期发送 | `IPeriodicTx` + `PeriodicTx` + `TransmitPeriodic()` | 第 10 章 |
| 过滤与回退 | 硬件/软件规则分流 + `SoftwareFallback` | 第 4、13 章 |
| 诊断 | `MiniExceptionPolicy` + 分派器 + 事件 | 第 12 章 |

## 35.2 周期发送：接口

```csharp
namespace MiniCan.Core;

/// <summary>可控的周期发送任务。</summary>
public interface IPeriodicTx : IDisposable
{
    TimeSpan Period { get; }
    int RemainingCount { get; }         // -1 表示无限
    void Update(MiniFrame? frame = null, TimeSpan? period = null);
    void Stop();
    event EventHandler? Completed;      // 因到达次数而结束
}
```

门面扩展方法：

```csharp
public static class MiniBusExtensions
{
    public static IPeriodicTx TransmitPeriodic(this IMiniBus bus, MiniFrame frame,
        TimeSpan period, int repeat = -1, bool fireImmediately = true)
        => PeriodicTx.Start(bus, frame, period, repeat, fireImmediately);
}
```

> **硬件 vs 软件**：CanKit 会优先使用硬件周期发送（如 SocketCAN BCM、Kvaser 对象缓冲），不支持时回退到软件（第 10 章）。MiniCan 的内存适配器只提供软件实现——但接口一致，将来接入支持硬件周期的设备时，只需在 `TransmitPeriodic` 里按能力分流。

## 35.3 周期发送：绝对时间对齐实现

朴素实现「发送 → Sleep(period) → 发送」会**累积误差**。正确做法是以**绝对时间基准**计算每一拍的目标时刻。

```csharp
using System.Diagnostics;
using MiniCan.Abstractions;

namespace MiniCan.Core;

public sealed class PeriodicTx : IPeriodicTx
{
    private readonly IMiniBus _bus;
    private readonly CancellationTokenSource _cts = new();
    private readonly object _gate = new();

    private MiniFrame _frame;
    private TimeSpan _period;
    private int _remaining;                 // -1 无限
    private readonly bool _fireImmediately;
    private Task? _task;

    // 抖动统计
    private long _sent, _jitterCount, _jitterSumNs;
    private long _jitterMinNs = long.MaxValue, _jitterMaxNs = long.MinValue;

    private PeriodicTx(IMiniBus bus, MiniFrame frame, TimeSpan period, int repeat, bool fireImmediately)
    {
        if (period <= TimeSpan.Zero) throw new ArgumentOutOfRangeException(nameof(period));
        _bus = bus; _frame = frame; _period = period;
        _remaining = repeat; _fireImmediately = fireImmediately;

        // 通用 OS 调度器下，< 2ms 的周期不可靠（与 CanKit 同样的提醒）
        if (period < TimeSpan.FromMilliseconds(2))
            Console.WriteLine("MiniCan: period < 2 ms may be unstable on general-purpose OS schedulers.");
    }

    public static IPeriodicTx Start(IMiniBus bus, MiniFrame frame, TimeSpan period,
        int repeat = -1, bool fireImmediately = true)
    {
        var tx = new PeriodicTx(bus, frame, period, repeat, fireImmediately);
        tx._task = Task.Factory.StartNew(tx.Loop, tx._cts.Token,
            TaskCreationOptions.LongRunning, TaskScheduler.Default);
        return tx;
    }

    public TimeSpan Period { get { lock (_gate) return _period; } }
    public int RemainingCount { get { lock (_gate) return _remaining; } }
    public event EventHandler? Completed;
```

核心循环：

```csharp
    private void Loop()
    {
        try { Thread.CurrentThread.Priority = ThreadPriority.AboveNormal; } catch { }

        var sw = Stopwatch.StartNew();
        var t0 = sw.Elapsed;
        long n = 1;

        // 立即首发
        if (_fireImmediately)
        {
            if (!SendOnce()) return;
            if (DecreaseAndFinish()) return;
            t0 = sw.Elapsed;                  // 以首发时刻重新对齐基准
            n = 1;
        }

        while (!_cts.IsCancellationRequested)
        {
            TimeSpan period;
            lock (_gate) period = _period <= TimeSpan.Zero ? TimeSpan.FromMilliseconds(1) : _period;

            var target = t0 + TimeSpan.FromTicks(period.Ticks * n);   // ★ 第 n 拍的绝对目标
            SleepUntil(sw, target);

            var sendAt = sw.Elapsed;
            if (SendOnce())
                RecordJitter(sendAt - target);
            if (DecreaseAndFinish()) break;

            // ★ 跳拍：若已越过若干拍，直接对齐到下一个未过期拍点，避免「补发」
            n = Math.Max(n + 1, (long)Math.Floor((sw.Elapsed - t0).Ticks / (double)period.Ticks) + 1);
        }
    }

    /// <summary>粗粒度休眠 + 尾段自旋（第 10 章 PreciseDelay 的简化版）。</summary>
    private void SleepUntil(Stopwatch sw, TimeSpan target)
    {
        while (!_cts.IsCancellationRequested)
        {
            var remain = target - sw.Elapsed;
            if (remain <= TimeSpan.Zero) return;
            if (remain.TotalMilliseconds > 1.5) Thread.Sleep(1);
            else Thread.SpinWait(64);
        }
    }

    private bool SendOnce()
    {
        try
        {
            MiniFrame f;
            lock (_gate)
            {
                if (_remaining == 0) return false;
                f = _frame;
            }
            var n = _bus.Transmit(f);
            if (n > 0) Interlocked.Increment(ref _sent);
            return n > 0;
        }
        catch { return false; }
    }

    private bool DecreaseAndFinish()
    {
        lock (_gate)
        {
            if (_remaining == 0) return false;
            if (_remaining > 0 && --_remaining == 0)
            {
                try { Completed?.Invoke(this, EventArgs.Empty); } catch { }
                Stop();
                return true;
            }
        }
        return false;
    }

    private void RecordJitter(TimeSpan delta)
    {
        long ns = (long)(delta.TotalMilliseconds * 1_000_000.0);
        InterlockedExtensions.Min(ref _jitterMinNs, ns);
        InterlockedExtensions.Max(ref _jitterMaxNs, ns);
        Interlocked.Add(ref _jitterSumNs, ns);
        Interlocked.Add(ref _jitterCount, 1);
    }

    /// <summary>返回 (已发送, 最小/最大/平均抖动纳秒)。</summary>
    public (long Sent, long MinNs, long MaxNs, double AvgNs) GetStats()
    {
        var c = Interlocked.Read(ref _jitterCount);
        var sum = Interlocked.Read(ref _jitterSumNs);
        return (_sent,
            _jitterMinNs == long.MaxValue ? 0 : _jitterMinNs,
            _jitterMaxNs == long.MinValue ? 0 : _jitterMaxNs,
            c > 0 ? sum / (double)c : 0);
    }

    public void Update(MiniFrame? frame = null, TimeSpan? period = null)
    {
        lock (_gate)
        {
            if (frame is not null) _frame = frame.Value;
            if (period is > TimeSpan.Zero) _period = period.Value;
        }
    }

    public void Stop() { try { _cts.Cancel(); } catch { } }

    public void Dispose()
    {
        Stop();
        try { _task?.Wait(200); } catch { }      // 温和等待，不阻塞太久
        _cts.Dispose();
    }
}
```

`InterlockedExtensions` 是无锁极值更新工具（与 CanKit 一致）：

```csharp
internal static class InterlockedExtensions
{
    public static void Min(ref long location, long value)
    {
        long initial, computed;
        do
        {
            initial = Volatile.Read(ref location);
            computed = Math.Min(initial, value);
            if (computed == initial) return;
        } while (Interlocked.CompareExchange(ref location, computed, initial) != initial);
    }

    public static void Max(ref long location, long value)
    {
        long initial, computed;
        do
        {
            initial = Volatile.Read(ref location);
            computed = Math.Max(initial, value);
            if (computed == initial) return;
        } while (Interlocked.CompareExchange(ref location, computed, initial) != initial);
    }
}
```

### 35.3.1 三个关键设计点

1. **绝对目标 `t0 + period × n`**：单次抖动不会传递到下一拍；
2. **跳拍 `n = floor(elapsed/period) + 1`**：若某次耗时越过了若干拍，直接跳到下一个未过期拍点，**不补发**；
3. **尾段自旋**：把「休眠 + 自旋」结合，兼顾 CPU 与精度。

这三条正是 CanKit `SoftwarePeriodicTx` 的精髓（第 10 章）。

## 35.4 过滤：硬件优先，软件兜底

第 4 章讲过 CanKit 的过滤抽象要点：**规则可编译为谓词，硬件规则与软件回退规则分列**。MiniCan 用一个小的编译器表达这套分流：

```csharp
namespace MiniCan.Core;

internal static class FilterCompiler
{
    /// <summary>
    /// 编译「软件过滤谓词」。
    /// 返回 null 表示不需要软件过滤（全部规则已由硬件处理）。
    /// </summary>
    public static Func<MiniFrame, bool>? Compile(MiniBusOptions options)
    {
        var rules = options.Filters;
        if (rules.Count == 0) return null;

        // 何时必须走软件？
        //   1) 调用方显式要求 Filters 软件回退；
        //   2) 设备能力里根本没有 Filters。
        bool needSoftware = options.SoftwareFallback.HasFlag(MiniFeature.Filters)
                         || !options.Features.HasFlag(MiniFeature.Filters);

        if (!needSoftware) return null;                 // 全权交给硬件

        return f => rules.Any(r => r.Match(f));         // 多条规则取「或」
    }
}
```

把它接进 `MemoryBus.ApplyConfig`：

```csharp
private void ApplyConfig()
{
    _filter = FilterCompiler.Compile(_options);   // 内存适配器没有硬件过滤 → 全部走软件
}
```

> **真实适配器怎么做**：在 `Open` 时把硬件**能**支持的规则下发给驱动（如 PCAN 的 `CAN_FilterMessages`、SocketCAN 的 `setsockopt(can_filter)`），把剩下的交给 `FilterCompiler`。这正是 CanKit 各适配器的做法（第 13 章、附录 C）。

## 35.5 诊断：策略 + 分派器

### 35.5.1 严重度与策略

```csharp
namespace MiniCan.Core;

public enum MiniSeverity { Debug = 0, Info = 1, Warning = 2, Error = 3, Fault = 4 }
public enum MiniExceptionSource { BackgroundLoop = 1, SubscriberCallback = 2, Unknown = 255 }

public sealed class MiniExceptionPolicy
{
    public static MiniExceptionPolicy Default { get; set; } = new();

    public MiniSeverity LogThreshold { get; init; } = MiniSeverity.Error;
    public MiniSeverity BackgroundEventThreshold { get; init; } = MiniSeverity.Info;
    public MiniSeverity FaultThreshold { get; init; } = MiniSeverity.Fault;
    public bool IgnoreCancellation { get; init; } = true;

    /// <summary>可插拔分类器（覆盖内置逻辑）。</summary>
    public Func<Exception, MiniExceptionSource, MiniSeverity>? Classifier { get; init; }

    internal MiniSeverity Classify(Exception ex, MiniExceptionSource src)
    {
        if (ex is OperationCanceledException) return MiniSeverity.Info;   // 预期内
        if (ex is MiniCanException) return MiniSeverity.Error;
        return MiniSeverity.Error;
    }
}
```

### 35.5.2 分派器

`MiniExceptionDispatcher` 把一次 `Report` 分派到三个出口：**日志、后台事件、故障处理**（含唤醒异步等待者）。

```csharp
public sealed class MiniExceptionDispatcher
{
    private readonly MiniExceptionPolicy _policy;
    private readonly Action<Exception> _raiseBackground;
    private readonly Action<Exception> _raiseFault;
    private readonly Action<Exception> _failWaiters;
    private int _faulted;

    public MiniExceptionDispatcher(MiniExceptionPolicy policy,
        Action<Exception> raiseBackground, Action<Exception> raiseFault, Action<Exception> failWaiters)
    {
        _policy = policy;
        _raiseBackground = raiseBackground;
        _raiseFault = raiseFault;
        _failWaiters = failWaiters;
    }

    public bool IsFaulted => Volatile.Read(ref _faulted) != 0;

    public void Report(Exception ex, MiniExceptionSource source, MiniSeverity? severity = null)
    {
        if (_policy.IgnoreCancellation && ex is OperationCanceledException) return;

        var sev = severity ?? (_policy.Classifier?.Invoke(ex, source) ?? _policy.Classify(ex, source));

        // ① 日志（best-effort）
        if (sev >= _policy.LogThreshold)
            Console.WriteLine($"[MiniCan/{source}] {sev}: {ex.Message}");

        // ② 致命：唤醒等待者 + 触发故障事件（只一次）
        if (sev >= _policy.FaultThreshold && Interlocked.Exchange(ref _faulted, 1) == 0)
        {
            try { _failWaiters(ex); } catch { }
            try { _raiseFault(ex); } catch { }
        }

        // ③ 后台事件
        if (sev >= _policy.BackgroundEventThreshold)
            try { _raiseBackground(ex); } catch { }
    }
}
```

### 35.5.3 接进 MemoryBus

```csharp
private readonly MiniExceptionDispatcher _exceptions;

// 构造函数中：
_exceptions = new MiniExceptionDispatcher(
    MiniExceptionPolicy.Default,
    raiseBackground: ex => { try { Volatile.Read(ref BackgroundExceptionOccurred)?.Invoke(this, ex); } catch { } },
    raiseFault:       ex => { try { Volatile.Read(ref FaultOccurred)?.Invoke(this, ex); } catch { } },
    failWaiters:      ex => _pipe.Fail(ex));

// 订阅者回调异常
try { Volatile.Read(ref FrameObserved)?.Invoke(this, data); }
catch (Exception ex) { _exceptions.Report(ex, MiniExceptionSource.SubscriberCallback); }

// 后台泵异常（M8）
catch (Exception ex) { _exceptions.Report(ex, MiniExceptionSource.BackgroundLoop); }
```

所有回调都用 `try/catch` 包裹——**错误上报本身绝不能成为新的错误源**（第 12 章）。

## 35.6 验收测试

### 35.6.1 周期发送

```csharp
[Fact]
public async Task Periodic_Sends_Expected_Count()
{
    using var a = MiniBus.Open("mini://p1/ch0");
    using var b = MiniBus.Open("mini://p1/ch1");

    var done = new TaskCompletionSource();
    using var tx = a.TransmitPeriodic(MiniFrame.Classic(0x200, new byte[] { 1 }),
        TimeSpan.FromMilliseconds(10), repeat: 10);
    tx.Completed += (_, _) => done.TrySetResult();

    await Task.WhenAny(done.Task, Task.Delay(2000));

    var rx = b.Receive(100, timeOut: 200);       // 收集
    Assert.True(rx.Count >= 9, $"got {rx.Count}");
}

[Fact]
public async Task Periodic_Keeps_Absolute_Alignment()
{
    using var a = MiniBus.Open("mini://p2/ch0");
    var tx = (PeriodicTx)a.TransmitPeriodic(MiniFrame.Classic(0x201, new byte[] { 1 }),
        TimeSpan.FromMilliseconds(20), repeat: 25);

    await Task.Delay(700);                        // 让任务跑完
    var (sent, minNs, maxNs, avgNs) = tx.GetStats();

    Assert.True(sent >= 20);
    Assert.True(Math.Abs(avgNs) < 5_000_000, $"avg jitter {avgNs} ns");   // 平均 < 5ms
}
```

> 断言用「>=」与「< 阈值」而不是精确值——**周期发送天然有抖动**，测试必须容忍（第 25 章的 `PeriodicMatrix` 也是用「偏差容忍」而非精确相等）。

### 35.6.2 过滤

```csharp
[Fact]
public void Filter_Blocks_Non_Matching_Frames()
{
    using var a = MiniBus.Open("mini://f1/ch0");
    using var b = MiniBus.Open("mini://f1/ch1", cfg =>
        cfg.Filter(new MiniFilterRule(MiniFilterKind.Range, 0x100, 0x1FF)));

    a.Transmit(MiniFrame.Classic(0x150, new byte[] { 1 }));   // 应通过
    a.Transmit(MiniFrame.Classic(0x250, new byte[] { 2 }));   // 应被过滤

    var rx = b.Receive(10, timeOut: 100);
    Assert.Single(rx);
    Assert.Equal(0x150, rx[0].Frame.ID);
}

[Fact]
public void Software_Fallback_Enables_Filtering()
{
    using var a = MiniBus.Open("mini://f2/ch0");
    using var b = MiniBus.Open("mini://f2/ch1", cfg => cfg
        .SoftwareFallback(MiniFeature.Filters)
        .Filter(new MiniFilterRule(MiniFilterKind.Mask, 0x123, 0x7FF)));

    a.Transmit(MiniFrame.Classic(0x123, new byte[] { 1 }));
    a.Transmit(MiniFrame.Classic(0x124, new byte[] { 1 }));

    Assert.Single(b.Receive(10, timeOut: 100));
}
```

### 35.6.3 诊断

```csharp
[Fact]
public void Subscriber_Exception_Is_Reported_As_Background()
{
    using var a = MiniBus.Open("mini://d1/ch0");
    using var b = MiniBus.Open("mini://d1/ch1");

    Exception? captured = null;
    var seen = new ManualResetEventSlim(false);
    b.BackgroundExceptionOccurred += (_, ex) => { captured = ex; seen.Set(); };

    b.FrameObserved += (_, _) => throw new InvalidOperationException("boom");
    a.Transmit(MiniFrame.Classic(0x1, new byte[] { 1 }));

    Assert.True(seen.Wait(500));
    Assert.IsType<InvalidOperationException>(captured);
}
```

## 35.7 验收清单

- [ ] `TransmitPeriodic` 可发送指定次数并触发 `Completed`
- [ ] 平均抖动在容忍范围内；`GetStats()` 可读
- [ ] `Update(frame/period)` 运行时生效
- [ ] 过滤规则正确放行/拦截
- [ ] `SoftwareFallback(Filters)` 能强制软件过滤
- [ ] 订阅者抛异常 → 触发 `BackgroundExceptionOccurred`，且不影响后续分发
- [ ] 全部测试通过

## 35.8 与 CanKit 的差异

| 项 | CanKit | MiniCan | 何时需要补上 |
| --- | --- | --- | --- |
| 硬件周期发送 | Kvaser/ZLG/BCM 硬件实现 | 仅软件 | 接入支持设备时 |
| 定时精度 | Windows 高精度可等待定时器 | `Thread.Sleep` + 自旋 | 亚毫秒级需求 |
| 日志 | `CanKitLogger.Configure` 可插拔 | `Console.WriteLine` | 生产环境 |
| 错误帧信息 | `ICanErrorInfo`（TEC/REC/位置/收发器状态） | 未定义 | 需要详细诊断时 |
| 能力嗅探 | `ICanCapabilityProvider` | 静态能力 | 设备能力差异大时 |

## 本章小结

- 周期发送的关键是**绝对时间对齐 + 跳拍**，而非「发送后休眠」。
- 抖动必须被量化统计，测试也必须容忍抖动。
- 过滤遵循「硬件优先、软件兜底」，用 `SoftwareFallback` 显式表达回退意愿。
- 诊断采用「策略 + 分派器」，阈值决定日志/事件/故障三种动作。
- 所有错误上报路径都要用 `try/catch` 兜底。

## 延伸阅读

- [第 10 章 周期发送与高精度定时](10-periodic-timing.md)、[第 12 章 错误处理与诊断](12-errors-diagnostics.md)。

---

[← 上一章：里程碑 6 异步流水线](34-hands-on-pipeline.md) | [返回目录](README.md) | [下一章：收官：接入真实硬件与验收 →](36-hands-on-wrapup.md)




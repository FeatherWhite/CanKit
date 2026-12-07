# 第 34 章 里程碑 6：异步流水线与背压

> **目标**：让 `ReceiveAsync` / `GetFramesAsync` 真正可用，并在过载时**受控丢弃**而非内存暴涨。
> **验收**：异步接收能拿到帧；缓冲容量为 N 时，超量帧被丢弃且触发 `onDropped`。

## 34.1 为什么不能只用 ConcurrentQueue

M5 的 `ConcurrentQueue` 能工作，但有两个致命问题：

1. **无界**：消费慢 → 队列无限增长 → 内存爆炸；
2. **无异步等待**：`Receive` 只能靠 `Thread.Sleep` 轮询，浪费 CPU 且不精确。

CanKit 的答案是 `AsyncFramePipe`（第 9 章）：基于 `System.Threading.Channels` 的**有界、非阻塞发布、可异步等待**的管道。

## 34.2 FramePipe 设计

三条设计准则：

- **发布绝不阻塞**（`TryWrite`）：慢消费者不能拖垮生产者/后台循环；
- **有界 + `DropOldest`**：满时丢最旧的，保留最新数据（符合 CAN 实时语义）；
- **异常脉冲**：后台一旦出错，挂起的等待者要立刻醒来。

```csharp
using System.Threading.Channels;
using System.Runtime.CompilerServices;

namespace MiniCan.Core;

public sealed class FramePipe<T>
{
    private readonly Channel<T> _channel;

    // 异常脉冲：用 TCS 作为「出错信号」，让等待者立刻醒来
    private volatile TaskCompletionSource<Exception?> _pulse =
        new(TaskCreationOptions.RunContinuationsAsynchronously);

    public FramePipe(int? capacity = null, Action<T>? onDropped = null)
    {
        if (capacity is > 0)
        {
            var opt = new BoundedChannelOptions(capacity.Value)
            {
                SingleReader = false,
                SingleWriter = false,
                FullMode = BoundedChannelFullMode.DropOldest,   // 满时丢最旧
            };
            _channel = onDropped is null
                ? Channel.CreateBounded<T>(opt)
                : Channel.CreateBounded<T>(opt, onDropped);      // 丢帧时回调
        }
        else
        {
            _channel = Channel.CreateUnbounded<T>();             // 未设容量：无界（有风险）
        }
    }

    /// <summary>非阻塞发布：永不因消费者慢而阻塞发送方。</summary>
    public void Publish(T item) => _channel.Writer.TryWrite(item);

    /// <summary>同步尝试读取一帧。</summary>
    public bool TryRead(out T item) => _channel.Reader.TryRead(out item!);

    public void Clear() { while (_channel.Reader.TryRead(out _)) { } }

    /// <summary>通知所有等待者：出现异常。</summary>
    public void Fail(Exception ex)
    {
        var old = Interlocked.Exchange(ref _pulse,
            new TaskCompletionSource<Exception?>(TaskCreationOptions.RunContinuationsAsynchronously));
        _ = old.TrySetResult(ex);
    }
}
```

## 34.3 异步批量接收

`ReceiveBatchAsync` 要同时等待「新数据」与「异常脉冲」：

```csharp
    public async Task<IReadOnlyList<T>> ReceiveBatchAsync(
        int count, int timeoutMs, CancellationToken ct)
    {
        var list = new List<T>(Math.Max(1, Math.Min(count, 256)));

        if (timeoutMs == 0)                                  // 不等待：有多少读多少
        {
            while ((count == 0 || list.Count < count) && _channel.Reader.TryRead(out var it))
                list.Add(it);
            return list;
        }

        var token = ct;
        CancellationTokenSource? linked = null;
        try
        {
            if (timeoutMs > 0)                               // 用 CancelAfter 实现超时
            {
                linked = CancellationTokenSource.CreateLinkedTokenSource(ct);
                linked.CancelAfter(timeoutMs);
                token = linked.Token;
            }

            while (count == 0 || list.Count < count)
            {
                var readTask = _channel.Reader.ReadAsync(token).AsTask();
                var pulse = _pulse;

                // 谁先发生：读到数据，还是后台出错？
                var done = await Task.WhenAny(readTask, pulse.Task).ConfigureAwait(false);
                if (done == readTask)
                {
                    try { list.Add(await readTask.ConfigureAwait(false)); }
                    catch (OperationCanceledException) { return list; }
                    catch (ChannelClosedException cce) when (cce.InnerException is not null)
                    { throw cce.InnerException; }
                }
                else
                {
                    var ex = await pulse.Task.ConfigureAwait(false);
                    throw ex ?? new InvalidOperationException("Pipe signalled.");
                }
            }
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            return list;                                     // 是「超时」而非「用户取消」
        }
        finally { linked?.Dispose(); }

        return list;
    }
```

两个与 CanKit 一致的细节：

- **超时用 `CancelAfter` 实现**，避免为每次等待创建定时器；
- **区分「超时取消」与「用户取消」**：`catch (...) when (!ct.IsCancellationRequested)`。

## 34.4 异步流

```csharp
    public async IAsyncEnumerable<T> ReadAllAsync(
        [EnumeratorCancellation] CancellationToken ct)
    {
        while (true)
        {
            var waitTask = _channel.Reader.WaitToReadAsync(ct).AsTask();
            var pulse = _pulse;

            var done = await Task.WhenAny(waitTask, pulse.Task).ConfigureAwait(false);
            if (done == pulse.Task)
            {
                var ex = await pulse.Task.ConfigureAwait(false);
                throw ex ?? new InvalidOperationException("Pipe signalled.");
            }

            if (!await waitTask.ConfigureAwait(false)) break;   // 通道已关闭

            while (_channel.Reader.TryRead(out var it))
                yield return it;                                 // 攒批后一次性 yield
        }
    }
```

## 34.5 把 FramePipe 接入 MemoryBus

改造很小——把 `ConcurrentQueue` 换成 `FramePipe`，并把异步成员接到管道上：

```csharp
public sealed class MemoryBus : IMiniBus
{
    private readonly FramePipe<MiniReceiveData> _pipe;
    private long _dropped;

    internal MemoryBus(MemoryHub hub, MiniBusOptions options, IMiniTransceiver transceiver)
    {
        _hub = hub; _options = options; _transceiver = transceiver;

        // 容量来自选项：>0 有界（会丢帧）；否则无界
        _pipe = new FramePipe<MiniReceiveData>(
            options.AsyncBufferCapacity > 0 ? options.AsyncBufferCapacity : null,
            dropped => Interlocked.Increment(ref _dropped));     // 丢帧回调

        _hub.Attach(this);
        ApplyConfig();
    }

    /// <summary>累计丢弃的帧数（有界缓冲溢出）。</summary>
    public long DroppedFrames => Interlocked.Read(ref _dropped);

    // ---- 拉模式：同步 ----
    public IReadOnlyList<MiniReceiveData> Receive(int count = 1, int timeOut = 0)
    {
        ThrowIfDisposed();
        var list = new List<MiniReceiveData>(Math.Max(1, Math.Min(count, 256)));
        if (count <= 0) return list;

        var sw = timeOut > 0 ? Stopwatch.StartNew() : null;
        while (list.Count < count)
        {
            while (list.Count < count && _pipe.TryRead(out var d)) list.Add(d);
            if (list.Count >= count || timeOut == 0) break;
            if (sw is not null && sw.ElapsedMilliseconds >= timeOut) break;
            Thread.Sleep(1);
        }
        return list;
    }

    // ---- 异步：直接委托给管道 ----
    public Task<IReadOnlyList<MiniReceiveData>> ReceiveAsync(
        int count = 1, int timeOut = 0, CancellationToken ct = default)
        => _pipe.ReceiveBatchAsync(count, timeOut, ct);

    public IAsyncEnumerable<MiniReceiveData> GetFramesAsync(CancellationToken ct = default)
        => _pipe.ReadAllAsync(ct);

    // ---- 投递：事件 + 管道 ----
    internal void Deliver(MiniReceiveData data)
    {
        if (_disposed) return;

        var pred = _filter;
        if (pred is not null && !pred(data.Frame)) return;

        try { Volatile.Read(ref FrameObserved)?.Invoke(this, data); }
        catch (Exception ex) { RaiseBackground(ex); }

        _pipe.Publish(data);                 // 非阻塞入管道
    }

    private void RaiseBackground(Exception ex)
    {
        try { Volatile.Read(ref BackgroundExceptionOccurred)?.Invoke(this, ex); } catch { }
    }

    /// <summary>致命故障：唤醒所有挂起的异步等待者。</summary>
    private void RaiseFault(Exception ex)
    {
        _pipe.Fail(ex);                                          // 关键：脉冲
        try { Volatile.Read(ref FaultOccurred)?.Invoke(this, ex); } catch { }
        RaiseBackground(ex);
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _hub.Detach(this);
        _pipe.Clear();
    }
}
```

**关键改动点**：

| 位置 | M5 | M6 |
| --- | --- | --- |
| 缓冲 | `ConcurrentQueue`（无界） | `FramePipe`（可界、可丢） |
| 发布 | `Enqueue` | `Publish`（`TryWrite` 非阻塞） |
| `ReceiveAsync` | 抛 `NotSupported` | `_pipe.ReceiveBatchAsync` |
| `GetFramesAsync` | 抛 `NotSupported` | `_pipe.ReadAllAsync` |
| 故障传播 | 仅事件 | `_pipe.Fail` + 事件 |

## 34.6 背压演示

容量设为 4，快速发 100 帧、慢慢取，观察丢帧统计：

```csharp
using var a = MiniBus.Open("mini://bp/ch0");
using var b = MiniBus.Open("mini://bp/ch1", cfg => cfg.AsyncBuffer(4));   // 只缓存 4 帧

for (int i = 0; i < 100; i++)
    a.Transmit(MiniFrame.Classic(0x100 + i, new byte[] { (byte)i }));

Thread.Sleep(50);                                          // 让管道「满」

var got = b.Receive(4, timeOut: 100);                      // 只拿到最新的一批
Console.WriteLine($"received={got.Count}");                // ≈ 4
Console.WriteLine($"dropped={((MemoryBus)b).DroppedFrames}");   // ≈ 96
```

**这就是背压**：不是让生产者无限堆积，而是**有界 + 丢最旧 + 可观测**。生产环境应把 `DroppedFrames` 接入监控（第 9 章）。

## 34.7 补充：真实硬件的「接收泵」

内存适配器是「推送式」的（发送方线程直接投递）。真实适配器则需要**后台循环**主动从设备读。这正是背压真正发挥作用的场景：

```csharp
// 接入真实 SDK 时，在 Bus 构造中启动一个后台泵
private Task? _pump;
private readonly CancellationTokenSource _cts = new();

private void StartPump()
{
    _pump = Task.Factory.StartNew(() =>
    {
        while (!_cts.IsCancellationRequested)
        {
            try
            {
                // 从设备读若干帧（收发器内部调用原生 API）
                foreach (var data in _transceiver.Receive(this, 64, timeOut: 10))
                    Deliver(data);                    // 事件 + 管道（非阻塞）
            }
            catch (Exception ex)
            {
                RaiseFault(ex);                       // 唤醒异步等待者 + 触发故障事件
                break;
            }
        }
    }, _cts.Token, TaskCreationOptions.LongRunning, TaskScheduler.Default);
}
```

要点：

- 泵用 `LongRunning` 任务（或专用线程）运行，避免占用线程池；
- 每轮批量读（如 64 帧），减少原生调用次数；
- `Deliver` **绝不阻塞**，因此即使消费者很慢，泵也不会被拖住；
- 一旦异常，先 `_pipe.Fail` 唤醒等待者，再退出循环。

> CanKit 的做法与此完全一致：后台读取任务 + `AsyncFramePipe` + `CanBusExceptionDispatcher`（第 9、12 章）。

## 34.8 验收测试

```csharp
[Fact]
public async Task ReceiveAsync_Returns_Sent_Frame()
{
    using var a = MiniBus.Open("mini://a1/ch0");
    using var b = MiniBus.Open("mini://a1/ch1");

    a.Transmit(MiniFrame.Classic(0x123, new byte[] { 1, 2, 3 }));

    var rx = await b.ReceiveAsync(1, timeOut: 500);
    Assert.Single(rx);
    Assert.Equal(0x123, rx[0].Frame.ID);
}

[Fact]
public async Task GetFramesAsync_Yields_Frames()
{
    using var a = MiniBus.Open("mini://a2/ch0");
    using var b = MiniBus.Open("mini://a2/ch1");
    using var cts = new CancellationTokenSource(1000);

    a.Transmit(MiniFrame.Classic(0x1, new byte[] { 1 }));
    a.Transmit(MiniFrame.Classic(0x2, new byte[] { 2 }));

    int n = 0;
    await foreach (var f in b.GetFramesAsync(cts.Token))
        if (++n == 2) break;

    Assert.Equal(2, n);
}

[Fact]
public void Bounded_Pipe_Drops_Oldest_And_Counts()
{
    using var a = MiniBus.Open("mini://a3/ch0");
    using var b = MiniBus.Open("mini://a3/ch1", cfg => cfg.AsyncBuffer(4));

    for (int i = 0; i < 100; i++) a.Transmit(MiniFrame.Classic(0x100 + i, new byte[] { 1 }));
    Thread.Sleep(50);

    var bus = (MemoryBus)b;
    var got = b.Receive(4, timeOut: 100);
    Assert.Equal(4, got.Count);
    Assert.True(bus.DroppedFrames > 0);
}

[Fact]
public async Task ReceiveAsync_Times_Out_With_Empty_List()
{
    using var b = MiniBus.Open("mini://a4/ch0");
    var rx = await b.ReceiveAsync(1, timeOut: 50);
    Assert.Empty(rx);                                  // 超时（非用户取消）返回空列表
}
```

## 34.9 验收清单

- [ ] `FramePipe` 有界时丢最旧并触发 `onDropped`
- [ ] `Publish` 不阻塞
- [ ] `ReceiveAsync` 支持超时，超时返回已收到的部分
- [ ] `GetFramesAsync` 可作为异步流消费
- [ ] `Fail()` 能立刻唤醒挂起的异步等待者
- [ ] `DroppedFrames` 可用于监控
- [ ] 全部测试通过

## 34.10 与 CanKit 的差异

| 项 | CanKit | MiniCan | 何时需要补上 |
| --- | --- | --- | --- |
| 泛型管道复用 | `AsyncFramePipe<T>` | `FramePipe<T>` | 已具备 |
| 池化载荷内存 | `IBufferAllocator` + `IsExternalInit` | 未做 | 高频场景（第 24 章） |
| 丢帧内存归还 | `onDropped` 里 `Dispose` | 无所有权，无需归还 | 引入池化后 |
| 队列装饰器 | `QueuedCanBus` | 未做 | 多线程发送时（第 9 章） |

## 本章小结

- 有界管道 + `DropOldest` 是「确定性背压」的核心。
- `Publish` 用 `TryWrite` 非阻塞，慢消费者不拖垮生产者。
- 超时用 `CancelAfter` 实现，并区分超时与用户取消。
- 异常脉冲让挂起的异步等待者立刻感知后台故障。
- 真实适配器需要后台「接收泵」，而泵之所以安全，正是因为 `Deliver` 不阻塞。

## 延伸阅读

- [第 9 章 收发流水线与背压](09-async-pipeline.md)、[第 24 章 性能与内存优化](24-performance-memory.md)。

---

[← 上一章：里程碑 5 实现第一个适配器](33-hands-on-adapter.md) | [返回目录](README.md) | [下一章：里程碑 7 周期发送、过滤与诊断 →](35-hands-on-periodic-filter-diag.md)



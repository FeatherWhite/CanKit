# 第 9 章 收发流水线与背压

> 接收是 CAN 通信最容易被忽视、却最容易出问题的环节：数据来得比处理快，缓冲区就爆。CanKit 用 `AsyncFramePipe` 给出了一个优雅的答案。

## 9.1 两种接收范式

回顾第 3 章的数据流，CanKit 同时提供两条接收路径：

- **推（Push）**：`FrameObserved` / `FrameReceived` 事件，在后台线程同步回调；
- **拉（Pull）**：`Receive` / `ReceiveAsync` / `GetFramesAsync`，从内部管道读取。

两条路径共享**同一条后台接收循环**。循环从硬件读到帧后，先触发事件，再把帧 `Publish` 进管道。

```csharp
// VirtualBus.InternalDeliver —— 事件 + 管道，双路分发
var span = Volatile.Read(ref FrameObserved);
span?.Invoke(this, new CanReceiveDataView(data));   // 推

_asyncRx.Publish(data);                              // 拉（入管道）
```

## 9.2 AsyncFramePipe：基于 Channel 的管道

`AsyncFramePipe<T>` 是 CanKit 的接收缓冲核心，建立在 `System.Threading.Channels` 之上：

```csharp
public sealed class AsyncFramePipe<T>
{
    private readonly Channel<T> _channel;

    private volatile TaskCompletionSource<Exception?> _exceptionPulse =
        new(TaskCreationOptions.RunContinuationsAsynchronously);

    public AsyncFramePipe(int? capacity = null, Action<T>? onDropped = null)
    {
        if (capacity.HasValue)
        {
            var opt = new BoundedChannelOptions(capacity.Value)
            {
                SingleReader = false,
                SingleWriter = false,
                FullMode = BoundedChannelFullMode.DropOldest   // 满时丢最旧
            };
            _channel = onDropped is null
                ? Channel.CreateBounded<T>(opt)
                : Channel.CreateBounded<T>(opt, onDropped);
        }
        else
        {
            _channel = Channel.CreateUnbounded<T>();           // 无界
        }
    }

    public void Publish(T frame) => _ = _channel.Writer.TryWrite(frame);
    public void Clear() { while (_channel.Reader.TryRead(out _)) { } }
}
```

三个设计要点：

1. **有界 + `DropOldest`**：当消费速度跟不上时，丢弃**最旧**的帧而不是阻塞生产者。这符合 CAN 的实时性语义——「最新数据比历史数据更重要」。
2. **`TryWrite`（非阻塞）**：`Publish` 绝不阻塞后台接收循环。慢消费者不会拖垮硬件轮询。
3. **`onDropped` 回调**：丢帧时可做统计或告警。

## 9.3 拉取：超时、取消与异常感知

`ReceiveBatchAsync` 实现「最多读 count 帧，最多等 timeout 毫秒」：

```csharp
public async Task<IReadOnlyList<T>> ReceiveBatchAsync(int count, int timeoutMs, CancellationToken cancellationToken)
{
    var list = new List<T>((int)Math.Max(1, Math.Min(count, 256)));

    if (timeoutMs == 0)   // 不等待：有多少读多少
    {
        while ((count == 0 || list.Count < count) && _channel.Reader.TryRead(out var item))
            list.Add(item);
        return list;
    }

    CancellationToken token = cancellationToken;
    CancellationTokenSource? linkedCts = null;
    try
    {
        if (timeoutMs > 0)
        {
            linkedCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            linkedCts.CancelAfter(timeoutMs);          // 超时用取消令牌实现
            token = linkedCts.Token;
        }

        while (count == 0 || list.Count < count)
        {
            var readTask = _channel.Reader.ReadAsync(token).AsTask();
            var bgException = _exceptionPulse;

            // 关键：读 与 后台异常 谁先发生
            var completed = await Task.WhenAny(readTask, bgException.Task).ConfigureAwait(false);
            if (completed == readTask)
            {
                list.Add(await readTask.ConfigureAwait(false));
            }
            else
            {
                var ex = await bgException.Task.ConfigureAwait(false);
                throw ex ?? new InvalidOperationException("Exception signalled.");
            }
        }
    }
    catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
    {
        return list;   // 是超时导致的取消，不是用户取消 → 正常返回已读到的帧
    }
    finally { linkedCts?.Dispose(); }

    return list;
}
```

两个精妙之处：

- **超时用 `CancelAfter` + 取消令牌实现**，避免 `Task.Delay` 的定时器分配。
- **区分「超时取消」与「用户取消」**：`catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)` ——若是超时触发，返回已收到的帧；若是用户主动取消，异常继续向上抛。

### 9.3.1 异常传播：_exceptionPulse

后台接收循环一旦发生致命异常，等待中的异步接收者必须被唤醒。CanKit 用一个 `TaskCompletionSource` 作为「脉冲信号」：

```csharp
private volatile TaskCompletionSource<Exception?> _exceptionPulse = new(TaskCreationOptions.RunContinuationsAsynchronously);

public void ExceptionOccured(Exception ex)
{
    // 原子替换：新等待者拿到新 TCS，老等待者被老 TCS 唤醒
    var old = Interlocked.Exchange(ref _exceptionPulse,
        new TaskCompletionSource<Exception?>(TaskCreationOptions.RunContinuationsAsynchronously));
    _ = old.TrySetResult(ex);
}
```

于是 `Task.WhenAny(readTask, _exceptionPulse.Task)` 就能让所有挂起的 `ReceiveAsync` **立即抛出后台异常**，而不是傻等到超时。这是「后台故障 → 前台感知」的关键机制。

## 9.4 异步流：ReadAllAsync 与 GetFramesAsync

.NET 8+ 的 `ICanBus.GetFramesAsync` 返回 `IAsyncEnumerable<CanReceiveData>`，其底层就是 `AsyncFramePipe.ReadAllAsync`：

```csharp
public async IAsyncEnumerable<T> ReadAllAsync(
    [EnumeratorCancellation] CancellationToken cancellationToken)
{
    while (true)
    {
        var waitTask = _channel.Reader.WaitToReadAsync(cancellationToken).AsTask();
        var faultSnap = _exceptionPulse;

        // 同样：等待数据 与 等待后台异常 二选一
        var completed = await Task.WhenAny(waitTask, faultSnap.Task).ConfigureAwait(false);
        if (completed == faultSnap.Task)
        {
            var ex = await faultSnap.Task.ConfigureAwait(false);
            throw ex ?? new InvalidOperationException("Fault signalled.");
        }

        if (!await waitTask.ConfigureAwait(false)) break;

        while (_channel.Reader.TryRead(out var item))
            yield return item;      // 攒批后一次性 yield，减少 await 次数
    }
    ...
}
```

使用起来非常自然：

```csharp
await foreach (var rec in bus.GetFramesAsync(ct))
{
    Console.WriteLine($"ID=0x{rec.CanFrame.ID:X}");
}
```

## 9.5 背压：容量即策略

`AsyncFramePipe` 的容量来自总线选项 `AsyncBufferCapacity`：

```csharp
// VirtualBus 构造
_asyncRx = new AsyncFramePipe<CanReceiveData>(
    Options.AsyncBufferCapacity > 0 ? Options.AsyncBufferCapacity : null,
    static data => data.CanFrame.Dispose());   // 丢帧时归还内存
```

- **容量 > 0**：有界通道，满时丢弃最旧帧（并调用 `onDropped` 归还其载荷内存）。
- **容量 = 0 / 未设置**：无界通道，永不丢弃，但**有内存增长风险**。

因此初始化时可以通过配置器声明容量：

```csharp
using var bus = CanBus.Open("socketcan://can0", cfg =>
    cfg.Baud(500_000).SetAsyncBufferCapacity(1024));
```

> **实践建议**：高吞吐场景应设置一个有界容量（如 1024–8192），让「消费不过来」表现为**受控丢帧**而不是内存爆炸。若业务不允许丢帧，则应在消费者侧保持足够快的处理速度。

## 9.6 后台接收与 The &quot;onDropped&quot; 语义

`onDropped` 回调除了归还内存，也可用于统计丢帧：

```csharp
private long _dropped;
_asyncRx = new AsyncFramePipe<CanReceiveData>(capacity, data =>
{
    data.CanFrame.Dispose();     // 归还池化内存
    Interlocked.Increment(ref _dropped);
});
```

这提醒我们：**有界通道的丢帧是「静默」的，除非你主动挂钩 `onDropped`**。生产环境建议挂钩并暴露指标。

## 9.7 发送队列装饰器：QueuedCanBus

接收有背压，发送侧也有并发问题：多个线程同时 `Transmit` 可能打乱顺序、甚至冲突。`QueuedCanBus` 用「入队 + 单后台线程发送」把写入串行化（第 7 章 7.9 引入）：

```csharp
public enum TxQueueFullPolicy
{
    DropOldest,     // 丢弃最老的以容纳新元素（高实时性）
    ReturnPartial   // 不丢弃旧元素；尽量接纳一部分，返回已接纳数量（保守有序）
}

public sealed class QueuedCanBusOptions
{
    public int Capacity { get; init; } = 1024;          // 队列容量
    public int SendBatchSize { get; init; } = 64;       // 每批发送量
    public TxQueueFullPolicy FullPolicy { get; init; } = TxQueueFullPolicy.ReturnPartial;
    public TimeSpan BackoffInitial { get; init; } = TimeSpan.FromMilliseconds(1);
    public TimeSpan BackoffMax { get; init; } = TimeSpan.FromMilliseconds(8);
    public double BackoffFactor { get; init; } = 2.0;
    public bool OwnsInnerBus { get; init; } = false;
}
```

实现的关键点：

```csharp
var bco = new BoundedChannelOptions(_opts.Capacity)
{
    SingleReader = true,
    SingleWriter = false,
    FullMode = _opts.FullPolicy == TxQueueFullPolicy.DropOldest
        ? BoundedChannelFullMode.DropOldest
        : BoundedChannelFullMode.DropWrite
};
_txChan = Channel.CreateBounded<CanFrame>(bco);
_worker = Task.Run(SendLoop, _cts.Token);

// 透明转发底层事件
_inner.FrameObserved += (s, view) => FrameObserved?.Invoke(this, view);
```

两个重要语义差异：

1. **`Transmit` 返回值变了**：`QueuedCanBus.Transmit` 返回的是「成功入队数量」，**不是**「驱动立即接受的数量」——因为真正的下发由后台线程异步完成。源码注释专门强调：

   > *注意：本包装的 Transmit 返回“成功入队的数量”，并非“驱动立即接受的数量”。*

2. **统计分离**：`_enqOk`（入队成功）/ `_enqDrop`（入队丢弃）/ `_drvAccepted`（驱动接受）/ `_drvBusy`（驱动繁忙）分别计数，并配合**指数回退**（`_backoff` 从 `BackoffInitial` 翻倍至 `BackoffMax`）应对驱动繁忙。

它实现了 `IAsyncDisposable`，可 `await using` 优雅关闭。

## 本章小结

- CanKit 有「推（事件）」与「拉（管道）」两条接收路径，共享同一后台循环。
- `AsyncFramePipe` 基于 `System.Threading.Channels`，有界时用 `DropOldest` 实现受控丢帧。
- `Publish` 用 `TryWrite` 非阻塞，慢消费者不拖垮硬件轮询。
- 超时用 `CancelAfter` 实现，并区分「超时取消」与「用户取消」。
- `_exceptionPulse`（TCS 脉冲）把后台致命异常即时传播给挂起的异步接收者。
- `QueuedCanBus` 用「入队 + 单写线程 + 指数回退」为发送侧提供并发安全与背压。

## 延伸阅读

- [第 12 章 错误处理与诊断](12-errors-diagnostics.md) —— `_exceptionPulse` 的上游。
- [第 24 章 性能与内存优化](24-performance-memory.md) —— 丢帧与内存归还。
- 源码：`CanKit.Core/Utils/AsyncFramePipe.cs`、`QueuedTxCanBus.cs`。

---

[← 上一章：SPI 扩展接口](08-spi-interfaces.md) | [返回目录](README.md) | [下一章：周期发送与高精度定时 →](10-periodic-timing.md)


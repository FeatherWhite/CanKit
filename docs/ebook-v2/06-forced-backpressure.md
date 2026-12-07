# 第 6 章 题三 · 慢消费者不该拖垮硬件

> 前两章解决「代码怎么组织」。这一章开始解决**时间**的问题：当两端速度差两个数量级时，数据放在哪里。

## 6.1 这道题是被什么逼出来的

**场景**：CAN 通信的两端，速度差极大。

- **硬件侧**：总线每秒可以送来上万帧，后台循环以毫秒级轮询，**它不能等**。
- **业务侧**：一帧可能要触发数据库写入、UI 刷新、网络上报——**慢 100 倍很正常**。

**约束**：

| # | 约束 | 为什么不能让步 |
| --- | --- | --- |
| C1 | 硬件轮询**绝不能被阻塞** | 总线不会因为你的线程忙就暂停；阻塞 = 丢帧 + 驱动缓冲溢出 |
| C2 | 内存**不能无限增长** | 业务侧卡住 10 分钟，不能把进程撑爆 |
| C3 | 业务侧要能「**主动拉**」 | 不是所有场景都适合事件回调（例如批处理、背压感知） |
| C4 | 业务侧异常**不能炸掉**硬件循环 | 用户的回调代码质量不可控 |
| C5 | 后台崩溃时，**等待中的业务必须立刻知道** | 否则它会傻等到超时，误判为「总线没数据」 |

**被逼到墙角的那一刻**是 C1 与 C2 的冲突：

> C1 说：生产者（硬件循环）不能等。
> C2 说：不能让它无限往里堆。
>
> **在「不能等」且「不能无限堆」的前提下，多出来的数据该去哪？**

## 6.2 直觉答案：一个 `ConcurrentQueue`

最常见的做法：

```csharp
private readonly ConcurrentQueue<CanReceiveData> _rx = new();

// 生产者
_rx.Enqueue(data);

// 消费者（阻塞式拉取）
public IReadOnlyList<CanReceiveData> Receive(int count, int timeOut)
{
    var list = new List<CanReceiveData>();
    var sw = Stopwatch.StartNew();
    while (list.Count < count && sw.ElapsedMilliseconds < timeOut)
    {
        while (list.Count < count && _rx.TryDequeue(out var d)) list.Add(d);
        Thread.Sleep(1);          // ← 问题在这里
    }
    return list;
}
```

**这个方案能跑，但有三个问题：**

### 问题一：它是无界的（违反 C2）

`ConcurrentQueue` 没有容量上限。业务侧卡住时，队列无限增长。

在 CAN 场景下，这个后果比看起来严重：

- 每秒 1 万帧 × 每帧约 100 字节 ≈ **每秒 1 MB**；
- 业务侧卡 10 分钟 → **600 MB** 的积压数据，且**全部是过期的**。

### 问题二：它只能「轮询」，无法「等待」（违反 C3 的体验）

`Thread.Sleep(1)` 有两个代价：

- **CPU 开销**：1ms 粒度轮询意味着每秒 1000 次唤醒；
- **延迟不精确**：`Sleep(1)` 实际可能是 1.5ms 或 15ms（取决于系统定时器精度）。

而且它**无法与异常协同**：如果后台循环炸了，这个循环只会一直傻等到超时。

### 问题三：它无法表达「后台出事了」（违反 C5）

这是最隐蔽也最要命的一条。

考虑这个时序：

```
t=0ms    业务调用 ReceiveAsync(count: 1, timeOut: 5000)
t=10ms   后台循环抛异常（设备被拔出）
t=5000ms 业务超时返回「空列表」
```

业务代码看到空列表，会做出**完全错误**的判断：「总线上没有数据」。

**真相是：设备已经掉线了。**

> 这就是「无界队列 + 轮询」方案的致命缺陷：**它把「没有数据」和「坏掉了」编码成了同一个结果。**

## 6.3 降阶链

### 低阶问题 1：数据从哪来，到哪去？

| 角色 | 在 CAN 场景里是谁 | 频率 |
| --- | --- | --- |
| 生产者 | 后台硬件轮询循环 | 高频（万级/秒） |
| 消费者 | 业务代码 | 低频（百级/秒 或更低） |

**结论**：这是一个典型的**生产者-消费者 + 速率不匹配**问题。

> ✅ 可验证：给出两端的具体频率
> ✅ 缩空间：把问题归入已知类别，排除了「不需要缓冲」的假设
> ✅ 不靠灵感：分类

### 低阶问题 2：**谁可以等？**

这是整章最关键的一问。

| 角色 | 能等吗 | 为什么 |
| --- | --- | --- |
| 生产者（硬件循环） | **绝对不行** | 总线不会等你；等待 = 丢帧 + 驱动缓冲溢出 |
| 消费者（业务） | **可以等** | 业务本来就是「等下一帧」的语义 |

**「谁可以等」决定了整个架构**：

> 不能等的一侧 → 必须提供**非阻塞**的写入口（写失败也要立刻返回）
> 可以等的一侧 → 让它去**异步等待**，而不是忙轮询

> ✅ 可验证：检查生产者的写入调用是否有「永不阻塞」的保证
> ✅ 缩空间：**一次性确定了架构的骨架**——生产者非阻塞、消费者异步等待
> ✅ 不靠灵感：只问一个问题，答案由物理约束给出

**记住这条**：**并发设计的第一问不是「用不用锁」，而是「谁可以等」。**

### 低阶问题 3：满了怎么办？

既然不能无限堆，就必须在四种策略里选：

| 策略 | 行为 | 优点 | 致命缺点 |
| --- | --- | --- | --- |
| 丢新（DropWrite） | 新数据丢弃 | 保住历史顺序 | **最新数据丢失**——而最新数据往往最重要 |
| **丢旧（DropOldest）** | 丢最旧的，腾出位置 | 永远保留最新 | 会丢失历史（对本场景无害） |
| 阻塞（Block） | 生产者等待 | 不丢数据 | **违反 C1**（生产者不能等） |
| 限流（Backpressure） | 通知上游减速 | 不丢数据 | 上游是硬件，**无法减速** |

### 低阶问题 4：为什么本场景该选「丢最旧」？

理由不是「习惯」，而是**领域语义**：

> 对于**实时监控 / 状态同步**类数据，「当前值」比「历史序列」更有价值。
> 你的业务想知道的是「现在总线上是什么状态」，而不是「过去 600MB 的历史」。

反例：如果是**审计日志**或**命令序列**，丢最旧就是灾难——那就必须选阻塞或限流。

> **结论**：丢弃策略由「数据的语义」决定，不由「性能」决定。
> ✅ 可验证：用容量 4 的管道灌 100 帧，收到的应是最后几帧
> ✅ 缩空间：确定容量策略
> ✅ 不靠灵感：从数据语义推理

### 低阶问题 5：异步等待怎么实现？

手写「等待 + 唤醒」意味着自己管理 `ManualResetEventSlim` / `SemaphoreSlim`，容易出错。

**.NET 已经给了答案**：`System.Threading.Channels`。

```csharp
var channel = Channel.CreateBounded<T>(new BoundedChannelOptions(capacity)
{
    SingleReader = false,
    SingleWriter = false,
    FullMode = BoundedChannelFullMode.DropOldest,   // 低阶 4 的答案
});
```

它同时满足：非阻塞写（`TryWrite`）、有界、可 `await` 读、支持丢弃策略。

> ✅ 可验证：`TryWrite` 在满时立即返回 false 而不阻塞
> ✅ 缩空间：确定「不自己造轮子」
> ✅ 不靠灵感：查标准库

### 低阶问题 6：超时怎么实现最省？

两种写法：

```csharp
// 写法 A：Task.Delay + WhenAny
var read = reader.ReadAsync(ct).AsTask();
var timeout = Task.Delay(timeoutMs);
var done = await Task.WhenAny(read, timeout);     // ← 每次都创建一个 Timer

// 写法 B：链接取消令牌 + CancelAfter
using var linked = CancellationTokenSource.CreateLinkedTokenSource(ct);
linked.CancelAfter(timeoutMs);
await reader.ReadAsync(linked.Token);
```

**B 更省**：`CancelAfter` 内部复用定时器机制，不需要为每次等待创建一个 `Task` + `Timer` 对象。在高频等待场景下，这个差别是可观的内存与 GC 差异。

> ✅ 可验证：压测下 B 的分配量显著低于 A
> ✅ 缩空间：确定超时实现方式
> ✅ 不靠灵感：对比两条路线的分配量

### 低阶问题 7：后台死了，等待者怎么知道？

回到问题三（6.2 的 C5）。需要一个**把「异常」也当作一种「数据」投递给等待者**的机制。

降阶：

**7a. 等待者在等什么？** → 等「有东西可读」这个条件成立。

**7b. 异常能不能也让它成立？** → 能。用一个 `TaskCompletionSource` 作为「异常信号」：

```csharp
private volatile TaskCompletionSource<Exception?> _pulse =
    new(TaskCreationOptions.RunContinuationsAsynchronously);

public void Fail(Exception ex)
{
    // 原子换出旧 TCS 并让它完成：已在等待的人立刻醒来
    var old = Interlocked.Exchange(ref _pulse, new TaskCompletionSource<Exception?>(...));
    _ = old.TrySetResult(ex);
}
```

**7c. 等待者怎么同时等两者？** → `Task.WhenAny`：

```csharp
var readTask = _channel.Reader.ReadAsync(token).AsTask();
var pulse   = _pulse;                                  // 先快照，避免竞态
var done    = await Task.WhenAny(readTask, pulse.Task);
if (done == readTask) { /* 正常取数据 */ }
else { var ex = await pulse.Task; throw ex; }           // 立刻抛出，不等超时
```

**为什么 `Interlocked.Exchange` 而不是直接 `TrySetResult`？**

因为一个 TCS 只能完成一次。若直接 `TrySetResult`：

- 第一次异常 → TCS 完成 → 所有等待者醒来；
- **第二次异常 → TCS 已完成 → `TrySetResult` 返回 false → 没人被唤醒**。

「换出旧的、放入新的」保证**每一次异常都有新的 TCS 可被唤醒**。

> ✅ 可验证：后台抛异常后，挂起的 `ReceiveAsync` 应在毫秒级抛出该异常
> ✅ 缩空间：确定「异常脉冲」机制
> ✅ 不靠灵感：追问「一个 TCS 能完成几次」

### 低阶问题 8：超时取消 与 用户取消，怎么区分？

两者都是 `OperationCanceledException`，但语义相反：

| 情况 | 应该做的事 |
| --- | --- |
| **超时**（时间到了） | **正常返回**已收到的部分 |
| **用户取消**（外部 `Cancel`） | **继续抛**，让调用方处理 |

`.NET` 的异常过滤器正好解决这个：

```csharp
catch (OperationCanceledException) when (!ct.IsCancellationRequested)
{
    return list;      // 不是用户取消 → 是超时 → 正常返回
}
```

条件 `when (!ct.IsCancellationRequested)` 的含义：

> 抛出取消异常，但**用户的令牌并没有被取消** → 那一定是内部（超时）引起的 → 按正常流程处理。

> ✅ 可验证：超时返回空列表；用户取消抛 `OperationCanceledException`
> ✅ 缩空间：确定异常处理的分支
> ✅ 不靠灵感：追问「同一个异常类型能代表几种语义」

## 6.4 信号表

| ① 信号（你看到的） | ② 调用什么 | ③ 为什么是它（连接） | ④ 不奏效时怎么降阶 |
| --- | --- | --- | --- |
| 生产者比消费者**快一个数量级以上** | **生产者-消费者 + 有界缓冲** | 速率不匹配是**结构问题**，不是性能问题；缓冲是唯一解 | 若两端速率接近 → 直接同步调用，不必引入缓冲 |
| 有一端**不能等**（硬件/实时/中断） | **该侧一律非阻塞写**（`TryWrite`） | 「谁可以等」决定整个架构的骨架 | 若两端都能等 → 用异步队列，实现更简单 |
| 队列**无界**，且消费可能卡住 | **设容量 + 明确丢弃策略** | 无界队列等于「拿内存当缓冲」，代价不可控 | 若确实不能丢 → 改为背压（限流上游），接受吞吐下降 |
| 需要**选**丢弃策略 | **按「数据语义」选** | 实时状态 → 丢最旧；审计/命令 → 阻塞或限流 | 若语义混合 → 拆成两条独立管道 |
| 需要「等待 N 毫秒」 | **`CancelAfter`**（而非 `Task.Delay` + `WhenAny`） | 复用内部定时器机制，避免为每次等待新建对象 | 若需高精度 → `Stopwatch` + 短自旋 |
| 后台线程可能出错，而前台在等 | **TCS「异常脉冲」+ `WhenAny`** | 把「异常」也当作一种**可投递的数据** | 若错误可恢复 → 投递「错误事件」而不是终止信号 |
| 同一个异常类型代表多种语义 | **异常过滤器（`when`）区分** | 语义不同 → 处理必然不同（超时=正常，取消=继续抛） | 若无法从上下文区分 → 定义自己的异常子类型 |
| 需要「一次性完成」的信号对象 | **换出并替换**（`Interlocked.Exchange`） | `TaskCompletionSource` 只能完成一次；重复信号需要新实例 | 若信号需重复触发 → 用 `AsyncAutoResetEvent` 之类的可重用原语 |

## 6.5 回到源码：每个小问的落点

```csharp
// 低阶 2 + 3 + 4：有界 + 非阻塞 + 丢最旧
public AsyncFramePipe(int? capacity = null, Action<T>? onDropped = null)
{
    if (capacity.HasValue)
    {
        var opt = new BoundedChannelOptions(capacity.Value)
        {
            SingleReader = false,
            SingleWriter = false,
            FullMode = BoundedChannelFullMode.DropOldest,   // 低阶 4
        };
        _channel = onDropped is null
            ? Channel.CreateBounded<T>(opt)
            : Channel.CreateBounded<T>(opt, onDropped);     // 丢帧可观测
    }
    else _channel = Channel.CreateUnbounded<T>();
}

// 低阶 2：生产者永不阻塞
public void Publish(T frame) => _ = _channel.Writer.TryWrite(frame);   // 返回 bool，忽略即为"尽力而为"

// 低阶 7：异常脉冲
private volatile TaskCompletionSource<Exception?> _exceptionPulse = new(...);

public void ExceptionOccured(Exception ex)
{
    var old = Interlocked.Exchange(ref _exceptionPulse,
        new TaskCompletionSource<Exception?>(TaskCreationOptions.RunContinuationsAsynchronously));
    _ = old.TrySetResult(ex);          // 换出旧的并唤醒
}

// 低阶 6 + 7 + 8：超时 + 异常 + 取消语义
public async Task<IReadOnlyList<T>> ReceiveBatchAsync(int count, int timeoutMs, CancellationToken ct)
{
    if (timeoutMs == 0) { /* 尽力读，不等待 */ }

    var token = ct;
    CancellationTokenSource? linkedCts = null;
    try
    {
        if (timeoutMs > 0)
        {
            linkedCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            linkedCts.CancelAfter(timeoutMs);        // 低阶 6
            token = linkedCts.Token;
        }

        while (count == 0 || list.Count < count)
        {
            var readTask = _channel.Reader.ReadAsync(token).AsTask();
            var bgException = _exceptionPulse;       // 先快照，避免竞态

            var completed = await Task.WhenAny(readTask, bgException.Task).ConfigureAwait(false);
            if (completed == readTask)
            {
                try { list.Add(await readTask.ConfigureAwait(false)); }
                catch (OperationCanceledException) { return list; }
                catch (ChannelClosedException cce) { throw cce.InnerException ?? cce; }
            }
            else
            {
                var ex = await bgException.Task.ConfigureAwait(false);
                throw ex ?? new InvalidOperationException("Exception signalled.");   // 低阶 7
            }
        }
    }
    catch (OperationCanceledException) when (!ct.IsCancellationRequested)
    {
        return list;                                  // 低阶 8：超时 → 正常返回
    }
    finally { linkedCts?.Dispose(); }

    return list;
}
```

## 6.6 结构提取：这一步可迁移到哪里

### 模式 12：「谁可以等」是并发设计的第一问

```
设计任何生产者-消费者 / 异步管线：
  第一问不是「用什么锁」，而是「哪一侧绝对不能等」。
  不能等的一侧 → 非阻塞接口（TryXxx）
  可以等的一侧 → 异步等待
一旦这条定了，架构的骨架就定了。
```

**适用场景**：日志采集、消息中间件、UI 事件流、遥测上报、网络收发。

### 模式 13：丢弃策略由**数据语义**决定，不由性能决定

| 数据语义 | 正确策略 |
| --- | --- |
| 实时状态（当前值最重要） | 丢最旧 |
| 审计 / 命令 / 事务 | 阻塞或限流（**不能丢**） |
| 可以重算的缓存 | 丢任意 / 让上层重取 |

> 选错的代价：审计日志丢最旧 = 数据全部作废；实时状态阻塞 = 系统卡死。

### 模式 14：把「异常」也变成一种「数据」

```
有个后台任务在跑，前台在等它的结果：
  不要让前台「等结果 or 等超时」，而是让它「等结果 or 等异常」。
  实现：把异常投进同一个等待原语（TCS / 通道）。
```

**为什么重要**：它把「坏掉了」和「没数据」在**类型层面**区分开，避免把故障误判为空结果。

### 模式 15：一次性完成的信号对象，需要「换出并替换」

```
用 TaskCompletionSource / 一次性句柄通知多个等待者：
  注意它只能完成一次。
  若信号可能重复触发 → Interlocked.Exchange 换出新实例，再完成旧的。
```

**识别信号**：第二次触发时「没人被唤醒」。

### 模式 16：用异常过滤器区分「同类型、异语义」的异常

```
同一个异常类型在两种情况都可能出现，但处理方式相反：
  catch (XxxException) when (区分条件) { 处理 A }
  catch (XxxException)                    { 处理 B }
```

**最典型的例子**：`OperationCanceledException` —— 超时（正常）vs 用户取消（异常）。

## 6.7 迁移练习

**练习 1（第一问）**：挑一个你项目里的异步流程（消息处理、日志、上传），回答：

| 问题 | 你的答案 |
| --- | --- |
| 生产者是谁？频率多少？ | |
| 消费者是谁？频率多少？ | |
| **哪一侧绝对不能等？** | |
| 不能等的一侧，现在的写入口是阻塞的吗？ | |

**练习 2（语义定策略）**：为你项目里的一条数据流判断语义，并写出正确的丢弃策略：

| 数据流 | 语义（状态/审计/缓存） | 正确策略 | 现在的策略 | 是否匹配 |
| --- | --- | --- | --- | --- |

**练习 3（故障可见性）**：找出一个「等待超时」的地方，问自己：

> 如果后台在 100ms 时就已经死了，我的代码会在什么时候知道？

如果答案是「等超时之后」，那就需要模式 14。

**练习 4（一次性陷阱）**：搜索你项目里所有 `TaskCompletionSource`，检查是否存在「第二次触发时无人被唤醒」的可能。

## 本章小结

- 这道题的核心冲突是「**生产者不能等**」与「**内存不能无限增长**」。
- 并发设计的第一问是「**谁可以等**」——它一次性决定架构骨架。
- 直觉方案（`ConcurrentQueue` + `Thread.Sleep`）的致命缺陷是：**把「没有数据」和「坏掉了」编码成了同一个结果**。
- 丢弃策略由**数据语义**决定：实时状态用丢最旧，审计/命令必须不丢。
- 超时用 `CancelAfter`；异常用「TCS 脉冲 + `WhenAny`」投递；取消语义用异常过滤器区分。
- 「一次性完成的对象」需要 `Interlocked.Exchange` 换出替换，否则第二次信号无人被唤醒。

## 延伸阅读

- 下一道题：当「定时」这件事被交给操作系统，误差会往哪里跑？→ [第 7 章 题四 · 误差不该累积](07-forced-periodic.md)。
- 想看这道题的完整代码：第一版《CanKit 深入解析》第 9 章。

---

[← 上一章：题二 · 适配器不该认识内核](05-forced-registry.md) | [返回目录](README.md) | [下一章：题四 · 误差不该累积 →](07-forced-periodic.md)


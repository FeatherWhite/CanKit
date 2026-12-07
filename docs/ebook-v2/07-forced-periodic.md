# 第 7 章 题四 · 误差不该累积

> 上一章解决「数据放哪里」，这一章解决「时间怎么对齐」。

## 7.1 这道题是被什么逼出来的

**场景**：需要一个「每 100ms 发一帧」的周期发送功能，硬件不支持（或厂商没实现），只能用软件模拟。

**约束**：

| # | 约束 | 为什么不能让步 |
| --- | --- | --- |
| C1 | **长时间运行不漂移** | 周期发送常用于心跳、状态广播；漂移会导致对端判超时 |
| C2 | **不能饿死 CPU** | 纯自旋能做到精确，但不能让一个 CPU 核心跑到 100% |
| C3 | 跨平台（Windows / Linux） | 定时器精度机制在两个系统上完全不同 |
| C4 | 抖动必须**可观测** | 否则出问题只能靠猜 |
| C5 | 周期必须能**运行时修改** | 业务可能需要变速 |

**被逼到墙角的那一刻**是 C1 与 C2 的冲突：

> C1 要求精确，C2 要求省 CPU。而这两者在操作系统调度下天然对立。
>
> 但在解决这个冲突之前，还有一个**更基础的问题**必须先问清楚——

## 7.2 直觉答案：发一帧，睡一会

```csharp
// 直觉方案
while (running)
{
    bus.Transmit(frame);
    Thread.Sleep(period);          // 例如 100ms
}
```

**这个方案能工作，但会漂移——而且是不可逆地漂移。**

### 问题一：误差累积（违反 C1）

关键在于每一轮的**实际周期**是什么：

```
一轮的实际耗时 = 发送耗时 + Sleep 的实际耗时
               ≈ 0.5ms   + 103ms（Sleep 的实际值总比请求值大）
               = 103.5ms
```

于是：

| 轮次 | 理想时刻 | 实际时刻 | 累计偏差 |
| :-: | --- | --- | --- |
| 1 | 100ms | 103.5ms | +3.5ms |
| 2 | 200ms | 207.0ms | +7.0ms |
| 3 | 300ms | 310.5ms | +10.5ms |
| … | … | … | … |
| 580 | 58.0s | 60.0s | **+2.0s** |

**运行 1 分钟，就偏了 2 秒。** 运行 10 分钟，偏差按分钟级增长。

而问题的**根因不是「Sleep 不准」**，而是：

> **每一轮都从「上一轮结束」开始计时。**
> 误差不是被「引入」的，而是被「继承并累加」的。

### 问题二：`Sleep` 的精度取决于系统定时器

- Windows 默认时钟中断粒度约 **15.6ms**。请求 `Sleep(1)` 可能实际睡 15ms。
- 即使 `Thread.Sleep(100)`，实际值也常在 100–116ms 之间浮动。

这是**系统行为**，不是 .NET 的 bug。所以正确做法不是「更努力地睡」，而是**换一种计时方式**。

### 问题三：抖动不可观测（违反 C4）

上面的循环里，你**无法知道**实际偏了多少。

出问题时，只能看到「对端报超时」，然后开始猜——是网络？是总线负载？是代码？

## 7.3 降阶链

### 低阶问题 1：误差为什么会累积？

用一句话说清机制：

> 因为**参照系选错了**——用的是「相对时间」（上一轮结束 + 周期），而正确做法是「绝对时间」（基准 + 周期 × 轮次）。

做个对比：

| 参照系 | 第 n 轮的目标时刻 | 误差行为 |
| --- | --- | --- |
| 相对时间（错） | 上一轮实际结束时刻 + period | **逐轮累加** |
| 绝对时间（对） | `t0 + period × n` | **不累加**（每次重新对齐到绝对刻度） |

**关键收益**：换成绝对时间后，**第 100 轮的误差与第 1 轮的误差同量级**——因为它不再依赖前 99 轮的累积结果。

> ✅ 可验证：跑 1000 轮，检查第 1000 轮的目标时刻仍等于 `t0 + 1000 × period`
> ✅ 缩空间：确定「绝对时间基准」这一根本策略
> ✅ 不靠灵感：追问「误差是怎么传递的」

### 低阶问题 2：那具体怎么写？

```csharp
var sw = Stopwatch.StartNew();
var t0 = sw.Elapsed;                 // 基准时刻
long n = 1;

while (!cancelled)
{
    var target = t0 + TimeSpan.FromTicks(period.Ticks * n);   // ★ 绝对目标
    SleepUntil(sw, target);                                   // 睡/自旋到目标
    SendOnce();
    n++;
}
```

**注意 `t0` 一旦确定就不能改**（除非用户改了周期，那就重置基准）。

> ✅ 可验证：单轮 sleep 的误差不会传递到下一轮
> ✅ 缩空间：确定实现骨架
> ✅ 不靠灵感：公式代入

### 低阶问题 3：如果一次发送耗时**越过了好几拍**怎么办？

场景：某次 `Transmit` 阻塞了 500ms，而周期是 100ms。此时 `n` 已经落后了 5 拍。

两种做法：

| 做法 | 行为 | 后果 |
| --- | --- | --- |
| **补发**（catch up） | 连续快速发 5 帧追平 | ① 瞬间冲击总线 ② 与「周期发送」的语义矛盾（发的是历史时刻的帧） |
| **跳拍**（skip） | 直接跳到下一个未过期的拍点 | 丢几拍，但**立即回到正确的时间刻度** |

选**跳拍**：

```csharp
// 跳到下一个未过期的拍点
n = Math.Max(n + 1, (long)Math.Floor((sw.Elapsed - t0).Ticks / (double)period.Ticks) + 1);
```

**为什么跳拍是对的**：

> 周期发送的语义是「**在每个周期点上，总线上应该是这个值**」。
> 补发产生的是「迟到的历史值」，它不仅无用，还会**制造瞬时负载**——可能引发新的延迟，形成恶性循环。

> ✅ 可验证：人为让一次发送阻塞 5 个周期，检查随后是否立即回到正轨
> ✅ 缩空间：确定「跳拍而非补发」
> ✅ 不靠灵感：追问「补发的帧代表哪个时刻」

### 低阶问题 4：怎么量化抖动？（C4）

既然抖动不可避免，就让它**可测量**。

记录的是「实际发送时刻 − 目标时刻」：

```csharp
private void RecordJitter(TimeSpan delta)
{
    long ns = (long)(delta.TotalMilliseconds * 1_000_000.0);
    Interlocked.Exchange(ref _jitterLastNs, ns);
    InterlockedExtensions.Min(ref _jitterMinNs, ns);     // 无锁极值
    InterlockedExtensions.Max(ref _jitterMaxNs, ns);
    Interlocked.Add(ref _jitterSumNs, ns);
    Interlocked.Add(ref _jitterCount, 1);
}

public (long lastNs, long minNs, long maxNs, long count, long avgNs) GetJitterStats();
```

**这一步的价值**：把「感觉不太准」变成「平均偏差 0.8ms，最大 12ms，1000 次采样」。

有了这四个数，你才能判断：

- 平均偏差接近 0 → 绝对时间基准起作用了（误差没累积）；
- 最大偏差很大 → 系统调度有突发，可能需要提高线程优先级；
- 偏差持续为正 → 说明还有系统性偏差（可能 `t0` 之外还有开销）。

> ✅ 可验证：统计值随负载变化而变化
> ✅ 缩空间：确定可观测性方案
> ✅ 不靠灵感：把「不确定」变成「可测量」

### 低阶问题 5：所有周期都该用同一套等待策略吗？

试试极端值：

| 周期 | 纯 `Sleep` | 问题 |
| --- | --- | --- |
| 1ms | 实际可能睡 15ms | 完全不可用 |
| 10ms | 误差 ±50% | 勉强 |
| 1s | 误差 16ms | 完全可接受（1.6%） |

**结论**：**不同量级需要不同策略**。降阶为「分级」：

| 分级 | 周期量级 | 策略 |
| --- | --- | --- |
| Ultra | ≤ 4ms | 极短粗睡 + 长自旋 |
| Tight | ≤ 10ms | 短粗睡 + 中等自旋 |
| Normal | ≤ 50ms | `Sleep` 到接近目标 + 短自旋 |
| Coarse | > 50ms | 直接 `Sleep` |

**通用结构**：把「休眠 + 自旋」看成两段，自旋段的比例随「所需精度 / 周期」上升。

```csharp
private void SleepUntil(Stopwatch sw, TimeSpan target)
{
    while (!_cts.IsCancellationRequested)
    {
        var remain = target - sw.Elapsed;
        if (remain <= TimeSpan.Zero) return;
        if (remain.TotalMilliseconds > 1.5) Thread.Sleep(1);   // 粗睡
        else Thread.SpinWait(64);                               // 细旋
    }
}
```

> ✅ 可验证：不同周期下的抖动统计符合分级预期
> ✅ 缩空间：确定「分级」而非「一套参数」
> ✅ 不靠灵感：代入极端值检验

### 低阶问题 6：跨平台的高精度怎么处理？

Windows 有一个特别的机制——**高精度可等待定时器**（`CreateWaitableTimerEx` + `CREATE_WAITABLE_TIMER_HIGH_RESOLUTION`，自 Windows 10 1803 起）。

它的价值：**毫秒以下的休眠精度**，远优于默认的 15.6ms 粒度。

但要注意三个坑（这三个都在 CHANGELOG 里被明确修过）：

| 坑 | 处理 |
| --- | --- |
| 句柄泄漏 | 用 `SafeWaitHandle`，不要用裸 `IntPtr` |
| 取消响应迟钝 | 等待时直接传入取消令牌的 `WaitHandle` |
| 高精度定时器不可用（老系统） | 优雅回退到普通 `Sleep` |

```csharp
using var timer = CreateWaitableTimerEx(IntPtr.Zero, null,
    CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ACCESS);   // 失败则返回 null → 回退
```

> ✅ 可验证：在支持/不支持高精度定时器的系统上都能工作
> ✅ 缩空间：确定平台差异的处理方式
> ✅ 不靠灵感：查平台文档 + 列出失败模式

### 低阶问题 7：周期太短怎么办？

不假装支持，而是**明确警告**：

```csharp
if (options.Period < TimeSpan.FromMilliseconds(2))
    CanKitLogger.LogWarning(
        "SoftwarePeriodicTx: period < 2 ms may be unstable on general-purpose OS schedulers.");
```

**为什么「明确警告」比「努力优化」更重要**：

> 通用操作系统**不提供硬实时保证**。低于 2ms 的软件定时，在负载波动下必然失准。
> 与其让用户以为「能跑」，不如让他知道「这里有个物理上限，想要更准请用硬件周期发送」。

这条也是**诚实设计**的一部分：**承认能力的边界，比隐藏它更有价值**。

> ✅ 可验证：周期 < 2ms 时控制台/日志出现警告
> ✅ 缩空间：确定「边界要显式声明」
> ✅ 不靠灵感：承认 OS 的非实时本质

## 7.4 信号表

| ① 信号（你看到的） | ② 调用什么 | ③ 为什么是它（连接） | ④ 不奏效时怎么降阶 |
| --- | --- | --- | --- |
| 周期性任务**越跑越偏** | **绝对时间基准**（`t0 + period × n`） | 误差累积的根因是「参照系选错」：相对 → 绝对 | 若基准也会漂（时钟源不准）→ 换单调时钟（`Stopwatch`） |
| 一次执行**超时越过了好几拍** | **跳拍，不补发** | 周期发送的语义是「每个周期点上总线应是这个值」；迟到的历史值有害 | 若业务要求「必须补上」→ 改用队列逐条发送，而不是周期发送 |
| 「精度不够」但不知道差多少 | **抖动统计**（last/min/max/avg） | 把「不确定」变成「可测量」，才能定位 | 若统计本身有开销 → 降采样（每 N 次记录一次） |
| 同一套参数在**不同量级**下表现差异巨大 | **按量级分级策略** | 「固定比例的自旋/休眠」只在特定量级成立 | 若量级跨度不大 → 用单一策略，减少复杂度 |
| 需要比系统粒度更细的等待 | **高精度定时器 + 优雅回退** | 利用平台提供的最优机制，但要为不支持的情况留退路 | 若平台无此机制 → 加大自旋比例（接受 CPU 代价） |
| 能力存在**物理上限**（如 <2ms 定时） | **显式警告，不假装支持** | 通用 OS 无硬实时保证；承认边界比隐藏它更有价值 | 若必须更准 → 引导使用硬件周期发送（`CanFeature.CyclicTx`） |
| 高精度句柄用完不释放 | **`SafeHandle`** | 原生句柄的释放必须与 GC 生命周期绑定 | 若无法用 SafeHandle → 显式 finally 释放 + 单元测试覆盖 |

## 7.5 回到源码：每个小问的落点

```csharp
private void Loop()
{
    TryRaiseThreadPriority();                     // 低阶 4：为抖动争取空间
    var sw = Stopwatch.StartNew();

    var t0 = sw.Elapsed;                          // ★ 低阶 1：绝对时间基准
    long n = 1;

    if (_fireImmediately)
    {
        if (!TrySendOnce()) return;
        if (DecreaseAndMaybeFinish()) return;
        t0 = sw.Elapsed;                          // 首发时刻重新对齐基准
        n = 1;
    }

    while (!token.IsCancellationRequested)
    {
        TimeSpan period;
        lock (_gate) period = _period;            // 低阶 5：支持运行时改周期

        var target = t0 + TimeSpan.FromTicks(period.Ticks * n);   // ★ 绝对目标
        _sPreWait(ref _ctx, sw, target, token);                    // 低阶 5：分级等待

        var sendStart = sw.Elapsed;
        if (TrySendOnce())
        {
            RecordJitter(sendStart - target);      // 低阶 4：抖动统计
            if (DecreaseAndMaybeFinish()) break;
        }

        // ★ 低阶 3：跳拍，保持绝对对齐
        n = Math.Max(n + 1, (long)Math.Floor((sw.Elapsed - t0).Ticks / (double)period.Ticks) + 1);
    }
    _running = false;
}

// 低阶 4：无锁极值更新（避免统计本身成为竞争点）
[MethodImpl(MethodImplOptions.AggressiveInlining)]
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

// 低阶 5：分级策略（源码中的 PrecisionTier）
private enum PrecisionTier : byte { Ultra, Tight, Normal, Coarse }

// 低阶 6：Windows 高精度可等待定时器（失败则回退）
using var timer = CreateWaitableTimerEx(IntPtr.Zero, null,
    CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ACCESS);

// 低阶 7：明确边界
if (options.Period < TimeSpan.FromMilliseconds(2))
    CanKitLogger.LogWarning("SoftwarePeriodicTx: period < 2 ms may be unstable on general-purpose OS schedulers.");
```

## 7.6 结构提取：这一步可迁移到哪里

### 模式 17：任何「周期性」问题，先问「对齐相对还是绝对」

```
实现定时/轮询/心跳/采样：
  第一问：我的「第 n 次」是怎么算出来的？
    上一轮结束 + 周期 → 会累积误差
    基准 + 周期 × n   → 不累积
```

**适用场景**：定时任务、动画帧、采样、心跳、重试退避、限流令牌补充。

**这条的普适性极高**——只要看到「累计偏差随时间增大」，先查参照系。

### 模式 18：落后时**跳拍**，不要**补发**

```
一次执行超时，落后了多拍：
  先问「补上这一拍，代表的是哪个时刻？」
    若代表「过去」→ 补发无意义，且制造瞬时负载
    若代表「现在」→ 说明它本该是新鲜的，那就属于「跳拍 + 立即发一帧」
```

**适用场景**：消息轮询、定时刷新、帧同步、实时控制。

### 模式 19：把「不精确」变成「可量化」

```
某个指标你只知道「不够好」，但说不出差多少：
  加上 min/max/avg/last 四个统计量，并暴露成 API。
```

**适用场景**：延迟、抖动、丢包率、命中率、排队长度。

> 这条收益极大且成本极低：**四个数字，把「玄学」变成「工程」。**

### 模式 20：按**量级**分级，而不是一套参数走天下

```
同一个功能在不同量级下表现差异巨大（相差 100 倍以上）：
  不要调参调到「勉强兼顾」，而是**显式分级**，每级一套策略。
```

**识别信号**：你的配置项里出现了「这个值在小数据量下要设 A，大数据量下要设 B」。

## 7.7 迁移练习

**练习 1（参照系）**：找出你项目里所有「按固定间隔做某事」的代码，逐个检查它的计时方式：

| 位置 | 计时方式 | 会累积误差吗 | 应改成 |
| --- | --- | --- | --- |
| | 上一轮 + interval / 基准 + n × interval | | |

**练习 2（跳拍）**：找一处「落后了就追」的逻辑（批量补处理、补偿发送、追赶索引），问：

> 追上的数据代表的是过去还是现在？追的时候会不会制造瞬时峰值？

**练习 3（量化）**：把一个你现在只能「感觉不准」的指标，加上 min/max/avg 三个统计并打印。

**练习 4（分级）**：找出一个「参数在小/大负载下要设不同值」的地方，考虑显式分级。

## 本章小结

- 软件定时失准的根因**不是 `Sleep` 不准**，而是**参照系选错**（相对时间）。
- 换成**绝对时间基准 `t0 + period × n`** 后，单次误差不再传递。
- 落后多拍时选择**跳拍而非补发**：迟到的历史值有害且会制造负载峰值。
- 抖动必须**可量化**——`min/max/avg/last` 四个数字把玄学变成工程。
- 不同量级需要**不同策略**（分级），而不是一套参数勉强兼顾。
- 高精度定时要用**平台机制 + 优雅回退 + `SafeHandle`**。
- 存在物理上限时（<2ms 软件定时），**显式警告**比假装支持更有价值。

## 延伸阅读

- 下一道题：怎么让「连接设备」这件事变得可以粘贴、可以日志、可以测试？→ [第 8 章 题五 · 一个字符串要打开所有硬件](08-forced-endpoint.md)。
- 想看这道题的完整代码：第一版《CanKit 深入解析》第 10 章。

---

[← 上一章：题三 · 慢消费者](06-forced-backpressure.md) | [返回目录](README.md) | [下一章：题五 · 一个字符串打开所有硬件 →](08-forced-endpoint.md)


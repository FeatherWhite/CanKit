# 第 10 章 题七 · 错误必须有等级

> 前面几章一直在「让事情成功」。这一章处理反面：**怎么让失败变得可理解、可决策。**

## 10.1 这道题是被什么逼出来的

**场景**：一个通信库会遭遇三类**性质完全不同**的错误：

| 类别 | 例子 | 特点 |
| --- | --- | --- |
| **A. 同步调用错误** | 参数非法、通道已释放、功能不支持 | 调用者在栈上，能立刻处理 |
| **B. 后台循环错误** | 轮询线程里 `read()` 抛 IO 异常 | **调用者不在栈上**，异常无处可去 |
| **C. 硬件/总线错误** | 位错误、CRC 错误、总线关闭（Bus Off） | **不是代码错**，是物理世界的事实 |

**约束**：

| # | 约束 | 为什么不能让步 |
| --- | --- | --- |
| C1 | 三类错误都要能被业务感知 | 否则排查只能靠猜 |
| C2 | 用户必须能区分「该重试 / 该报警 / 该重启」 | 三者动作完全不同 |
| C3 | 后台异常**必须能传到前台** | 否则用户永远不知道后台死了 |
| C4 | 错误上报**自身不能成为新的错误源** | 否则错误处理会引发二次崩溃 |
| C5 | 容忍度必须**可配置** | 生产与调试、实时与离线，标准完全不同 |

**被逼到墙角的那一刻**是 C1 与 C2 的冲突：

> C1 要求「所有错误都要报」；
> C2 要求「用户要能立刻判断该做什么」。
>
> **如果所有错误都长一个样（都是一个 `Exception`），用户凭什么判断？**

## 10.2 直觉答案：三种都不行

### 方案 A：一律抛异常

```csharp
// 后台循环里
while (true) { var f = Read(); ... }    // 一旦抛，线程死亡
```

**问题**：后台线程不受调用者管辖。异常抛出去**没人接**，结果是：

- 线程静默死亡（任务停止接收）；
- 或者在 .NET 中变成未观察异常，可能拖垮进程。

**更糟的是**：用户完全不知道后台已经不工作了。

### 方案 B：一律 `catch` + 记日志

```csharp
try { var f = Read(); ... }
catch (Exception ex) { logger.Warn(ex); }     // 然后继续循环
```

**问题**：**静默失败**。

设备已经拔掉了，日志里每毫秒一条 warn，而业务侧看起来「一切正常」——直到发现数据早就停了。

### 方案 C：一个统一的错误事件

```csharp
bus.ErrorOccurred += (s, ex) => { /* 我要做什么？ */ };
```

**问题**：有了事件，但**没有等级**。用户拿到一个 `Exception`，仍然要自己判断：

- 这是瞬时错误还是永久故障？
- 我应该重试，还是应该重连，还是应该报警？
- 我能不能忽略它？

**三个方案失败的共同原因**：

> 它们把「错误」当成了**一种东西**，而错误天然是**多维的**。

**动作一：翻译**

不要问「这个错误严不严重」，而要问：**「错误可以从哪几个互相独立的维度刻画？」**

| 维度 | 取值 | 决定什么 |
| --- | --- | --- |
| **① 同步性** | 同步（在调用栈上）/ 异步（不在） | 用**异常**还是**事件**传播 |
| **② 致命性** | 可恢复 / 需重启 / 已失效 | 用户**该做什么** |
| **③ 归属** | 调用者错 / 环境错 / 硬件错 | **谁能修**，以及错误码分类 |

**翻译的收益**：一旦确认是「三个正交维度」，整个设计就从「设计一种错误」变成了「**设计三个维度的组合**」。

> ✅ 可验证：任取一个错误，能在三个维度上给出取值
> ✅ 缩空间：把模糊的「错误分类」降为三个确定轴的取值
> ✅ 不靠灵感：正交分解

## 10.3 降阶链

### 低阶问题 1：三个维度分别决定什么？

| 维度 | 取值 | 决定 |
| --- | --- | --- |
| 同步性 | 同步 / 异步 | **传播机制**：异常 or 事件 |
| 致命性 | 可恢复 / 需处置 / 已失效 | **用户的动作** |
| 归属 | 调用者 / 环境 / 硬件 | **错误码分类**，以及「谁能修」 |

**这条把「设计错误处理」拆成了三个独立的小设计**。逐个做，比一次性想出整套方案容易得多。

> ✅ 可验证：每个错误都能在这三轴上定位
> ✅ 缩空间：确定「异常 + 事件 + 错误码」三者并存，而不是二选一
> ✅ 不靠灵感：正交分解

### 低阶问题 2：严重程度用什么表达？

用**枚举**，不用 `bool`：

```csharp
public enum CanExceptionSeverity
{
    Debug   = 0,
    Info    = 1,
    Warning = 2,
    Error   = 3,
    Fault   = 4,      // 致命：通道已不可用
}
```

**为什么不是 `bool isFatal`**（与第 4 章同一个理由）：

> 等级是会**增加**的。今天的「Error / Fatal」二分，明天可能需要区分「可重试的 Error」与「不可重试的 Error」。
> 用 `bool` 的成本是 O(所有判断点)，用枚举是 O(1)。

> ✅ 可验证：新增一个等级时，编译期能提示所有未覆盖的 switch
> ✅ 缩空间：确定严重度表示
> ✅ 不靠灵感：复用第 4 章的模式 5

### 低阶问题 3：等级如何映射到「动作」？（整章的核心）

先列出**所有可能的动作**：

| # | 动作 | 谁来执行 |
| --- | --- | --- |
| a | 记日志 | 内核 |
| b | 触发「后台异常」事件 | 内核 → 用户 |
| c | 让挂起的异步等待者失败 | 内核（见第 6 章的异常脉冲） |
| d | 判定为「故障」并停止后台循环 | 内核 |
| e | 什么都不做（忽略） | — |

**关键追问**：这些动作应该由「错误类型」硬编码决定，还是由「等级」决定？

试试硬编码：

```csharp
if (ex is IOException) { log; fault(); }          // ← 类型硬编码
else if (ex is TimeoutException) { log; }         // ← 每种类型都要写一遍
else if (ex is OperationCanceledException) { }    // ← 忽略
// ... 用户遇到新类型怎么办？
```

**问题**：

- 每种异常类型都要在一个巨大的 `if-else` 里出现；
- 用户遇到未覆盖的类型，行为未定义；
- 无法按「场景」调整（生产要安静，调试要啰嗦）。

**降阶为「阈值」**：

```csharp
public sealed class CanExceptionPolicy
{
    public CanExceptionSeverity LogThreshold               { get; init; } = CanExceptionSeverity.Error;
    public CanExceptionSeverity BackgroundEventThreshold   { get; init; } = CanExceptionSeverity.Debug;
    public CanExceptionSeverity FaultThreshold             { get; init; } = CanExceptionSeverity.Fault;
    public CanExceptionSeverity AsyncReceiverFailThreshold { get; init; } = CanExceptionSeverity.Fault;
    public bool IgnoreOperationCanceledException           { get; init; } = true;
    public Func<Exception, CanExceptionSource, CanExceptionSeverity>? Classifier { get; init; }
}
```

于是判断变成：

```csharp
var sev = severity ?? (Classifier?.Invoke(ex, source) ?? Classify(ex, source));

if (sev >= _policy.LogThreshold)                { /* a 记日志 */ }
if (sev >= _policy.AsyncReceiverFailThreshold)  { /* c 唤醒等待者 */ }
if (sev >= _policy.FaultThreshold)              { /* d 判定故障（只一次） */ }
if (sev >= _policy.BackgroundEventThreshold)    { /* b 触发事件 */ }
```

**这一步的收益（量化）**：

| | 硬编码 | 阈值方案 |
| --- | --- | --- |
| 加一种异常类型 | 改 1 处判断链 | **0 处**（由 Classifier 归类） |
| 换一种场景容忍度 | 改代码 | **改配置**（给一组阈值） |
| 用户自定义 | 不可能 | 提供 `Classifier` |

> 这是整章**最重要的一步**：**把「策略」从控制流里挪到数据里。**

> ✅ 可验证：同一异常在不同阈值配置下触发不同动作
> ✅ 缩空间：确定「阈值 + 分类器」结构
> ✅ 不靠灵感：追问「这个判断会不会经常改」

### 低阶问题 4：严重度由谁定？

分两层：

1. **默认分类器**（内核提供）：按异常类型给默认等级；
2. **用户分类器**（可选）：完全覆盖。

```csharp
internal CanExceptionSeverity Classify(Exception exception, CanExceptionSource source)
{
    if (exception is OperationCanceledException) return CanExceptionSeverity.Info;
    if (exception is CanBusDisposedException && source == CanExceptionSource.BackgroundLoop)
        return CanExceptionSeverity.Info;              // 释放是预期内的
    if (exception is CanKitException) return CanExceptionSeverity.Error;
    return CanExceptionSeverity.Error;
}
```

**默认分类器的取舍**：

| 情况 | 默认等级 | 理由 |
| --- | --- | --- |
| 取消 | `Info` | 通常是预期行为 |
| 「总线已释放」发生在后台循环里 | `Info` | 这是正常的关闭流程 |
| 库自身的异常（`CanKitException`） | `Error` | 有明确语义，可控 |
| 其它未知异常 | `Error` | 保守（比 `Fault` 更安全） |

**注意最后一条**：未知异常默认给 `Error` 而不是 `Fault`。

> 理由：**误判为 Fault 会停止后台循环**，代价是「通道彻底不可用」；
> 误判为 Error 只是「多记一条日志」。
> **不确定时，选择代价小的一侧。**

> ✅ 可验证：给定异常 → 期望等级
> ✅ 缩空间：确定默认归类规则
> ✅ 不靠灵感：按「误判代价」反向选择

### 低阶问题 5：上报路径自身怎么保证不抛？（C4）

**规则：每一个出口都单独 `try/catch`。**

```csharp
try
{
    if (effectiveSeverity >= _policy.LogThreshold)
    {
        if (effectiveSeverity >= CanExceptionSeverity.Error)
            CanKitLogger.LogError(logMessage, exception);
        else
            CanKitLogger.LogWarning(logMessage, exception);
    }
}
catch
{
    // best-effort logging only        ← 日志失败也不能影响主流程
}
```

**为什么这条不能省**：

> 错误上报发生在**最脆弱的时刻**（设备刚出事、内存紧张、磁盘满了）。
> 如果上报路径抛异常，就会在错误之上叠加错误——这叫**二次故障**（error cascade），
> 排查难度是原始故障的十倍。

一句话概括：

> **错误处理代码必须比业务代码更「耐揍」。**

> ✅ 可验证：把日志处理器换成「会抛异常的假日志器」，业务流程不受影响
> ✅ 缩空间：确定上报路径的写法
> ✅ 不靠灵感：追问「这段代码失败会怎样」

### 低阶问题 6：故障要不要只报一次？

**要。** 因为故障发生后，后台循环会**连续快速失败**：

```
t=0ms    设备被拔出 → 第一次失败 → 触发 Fault 事件
t=1ms    循环继续 → 第二次失败 → 触发 Fault 事件
t=2ms    循环继续 → 第三次失败 → 触发 Fault 事件
...      事件风暴
```

用户的重连逻辑会被打爆。

**解法**：用一个标志位保证「只报一次」：

```csharp
private int _faulted;

if (shouldFault && Interlocked.Exchange(ref _faulted, 1) == 0)   // ← 原子且只通过一次
{
    try { _raiseFault(exception); } catch { }
    try { _stopBackground(); } catch { }                          // 顺手停止循环
}
```

**`Interlocked.Exchange(ref _faulted, 1) == 0` 的含义**：

> 原子地「设为 1 并返回旧值」。只有旧值为 0（第一次）时表达式才为 true。
> 于是**多线程并发下也只有一次**能进入分支。

**同时它还顺手做了「停止后台循环」**——因为故障状态下继续循环没有意义。

> ✅ 可验证：连续 100 次故障只触发 1 次 `FaultOccurred`
> ✅ 缩空间：确定去重机制
> ✅ 不靠灵感：追问「失败会不会重复发生」

### 低阶问题 7：取消异常怎么处理？

`OperationCanceledException` 有一个特殊性：

> 它**既是异常，又是预期行为**。

在关停流程里，取消异常是**正常的**；若把它当 Error，日志会被淹没。

**默认忽略，但可配置**：

```csharp
if (_policy.IgnoreOperationCanceledException && exception is OperationCanceledException)
    return;      // 完全跳过：不记日志、不触发事件
```

**为什么不「永远忽略」**：

因为有些场景**需要**观察取消行为（例如排查「任务为什么提前结束了」）。把该项设为 `false`，就能看到全部取消事件。

> 这条的普适结构：**当「预期行为」与「异常行为」共用同一个类型信号时，把「是否视为异常」做成可配置项。**

> ✅ 可验证：默认不记录取消；配置后可记录
> ✅ 缩空间：确定取消的处理策略
> ✅ 不靠灵感：追问「这个异常什么时候是正常的」

### 低阶问题 8：硬件错误怎么表达？

回到 10.1 的类别 C——**位错误、CRC 错误、总线关闭**。

**它和异常有一个本质区别**：

> 异常表达的是「**代码没按预期工作**」；
> 硬件错误表达的是「**物理世界发生了某件事**」——它甚至可能**没有任何代码出错**。

所以**不要**把它做成异常，而做成**信息结构**：

```csharp
public interface ICanErrorInfo
{
    FrameErrorType Type { get; init; }                       // 位错误/CRC/ACK/总线关闭…
    CanControllerStatus ControllerStatus { get; init; }      // RxOverflow / TxWarning / Passive…
    CanProtocolViolationType ProtocolViolation { get; init; }// Bit / Form / Stuff …
    FrameErrorLocation ProtocolViolationLocation { get; init; }
    CanTransceiverStatus TransceiverStatus { get; init; }    // CANH 短路到 GND 之类
    CanErrorCounters? ErrorCounters { get; init; }           // TEC / REC
    uint RawErrorCode { get; init; }                         // 原始错误码（保底）
    CanFrame? Frame { get; init; }                           // 关联的原始帧
}
```

**字段的两条设计原则**：

1. **细分到可定位**：不只是「总线错误」，而是「**位错误，发生在 ACK 槽**」——后者能直接指向线束或终端电阻问题。
2. **保底 `RawErrorCode`**：各厂商细节不同，统一抽象必有遗漏；留一个原始码（配合 `Custom` 字典），避免「抽象不完整导致信息丢失」。

**顺带一个实用工具**：把 TEC/REC 两个计数器翻译成状态枚举——

```csharp
public static CanControllerStatus ToControllerStatus(int rec, int tec,
    int warningLimit = 96, int passiveLimit = 128)
{
    var s = CanControllerStatus.None;
    if (rec >= passiveLimit) s |= CanControllerStatus.RxPassive;
    else if (rec >= warningLimit) s |= CanControllerStatus.RxWarning;
    if (tec >= passiveLimit) s |= CanControllerStatus.TxPassive;
    else if (tec >= warningLimit) s |= CanControllerStatus.TxWarning;
    if (rec < warningLimit && tec < warningLimit) s |= CanControllerStatus.Active;
    return s;
}
```

它把第 1 章讲过的 CAN 错误状态机**数值化**了——于是「Error Passive」不再是教材里的名词，而是一个可以判断的枚举。

> ✅ 可验证：错误帧能填满结构中的可定位字段（在支持的适配器上）
> ✅ 缩空间：确定硬件错误的表达形态
> ✅ 不靠灵感：区分「代码错」与「世界的事件」

## 10.4 信号表

| ① 信号（你看到的） | ② 调用什么 | ③ 为什么是它（连接） | ④ 不奏效时怎么降阶 |
| --- | --- | --- | --- |
| **后台线程抛异常，前台毫不知情** | **异常脉冲 + 后台事件**（第 6 章） | 把「异常」变成一种**可投递的信号** | 若错误可恢复 → 只记录，不中断等待者 |
| 所有错误长得一样，用户无法决策 | **三轴分解**（同步性 × 致命性 × 归属） | 不同维度需要**不同的传播机制**（异常/事件/信息结构） | 若错误种类很少 → 简化为两三个等级即可 |
| 判断逻辑散落各处，改容忍度要改代码 | **阈值 + 可插拔分类器** | 策略应放在**数据**里，而不是**控制流**里 | 若策略几乎不变 → 硬编码也可接受 |
| 未知异常该给什么等级？ | **取「误判代价小」的一侧** | 误判为 Fault 会停掉通道；误判为 Error 只是多条日志 | 若必须精确 → 要求用户提供 `Classifier` |
| 错误上报本身抛异常 | **每个出口单独 try/catch** | 上报发生在最脆弱的时刻，二次故障代价极高 | 若上报必然抛 → 换成更简单的上报通道（如计数器） |
| 故障后**事件风暴** | **`Interlocked` 去重 + 停止循环** | 失败会连续发生，必须只报一次 | 若需要重复通知 → 改为「状态变化」事件而非「每次失败」 |
| 取消异常淹没日志 | **可配置的忽略开关** | 同一类型可能既是预期行为又是异常 | 若取消永远算异常 → 去掉开关 |
| 硬件错误被当成异常抛给用户 | **信息结构（不是异常）** | 物理世界的事实 ≠ 代码的错误 | 若用户需要中断式处理 → 额外提供事件/回调 |

## 10.5 回到源码：每个小问的落点

```csharp
// 低阶 3 + 4 + 5 + 6：分派器（一次 Report，四个出口，全部自保）
public void Report(Exception exception, CanExceptionSource source,
    CanExceptionSeverity? severity = null, string? message = null)
{
    if (exception == null) throw new ArgumentNullException(nameof(exception));

    // 低阶 7：取消默认忽略
    if (_policy.IgnoreOperationCanceledException && exception is OperationCanceledException)
        return;

    // 低阶 4：分类（用户 Classifier 优先）
    var effectiveSeverity = severity
        ?? (_policy.Classifier?.Invoke(exception, source) ?? _policy.Classify(exception, source));
    var logMessage = message ?? $"{_component} exception ({source}, {effectiveSeverity}).";

    // ① 日志（低阶 5：自保）
    try
    {
        if (effectiveSeverity >= _policy.LogThreshold)
        {
            if (effectiveSeverity >= CanExceptionSeverity.Error) CanKitLogger.LogError(logMessage, exception);
            else CanKitLogger.LogWarning(logMessage, exception);
        }
    }
    catch { /* best-effort logging only */ }

    var shouldNotify    = effectiveSeverity >= _policy.BackgroundEventThreshold;
    var shouldFailAsync = effectiveSeverity >= _policy.AsyncReceiverFailThreshold;
    var shouldFault     = effectiveSeverity >= _policy.FaultThreshold;

    // ② 让异步等待者失败（第 6 章的异常脉冲）
    if (shouldFailAsync) { try { _failAsyncReceivers(exception); } catch { /*ignore*/ } }

    // ③ 故障：原子去重，只一次（低阶 6）
    if (shouldFault && Interlocked.Exchange(ref _faulted, 1) == 0)
    {
        try { _raiseFault(exception); } catch { /*ignore*/ }
        try { _stopBackground(); } catch { /*ignore*/ }
    }

    // ④ 后台事件
    if (shouldNotify) { try { _raiseBackground(exception); } catch { /*ignore*/ } }
}

// 低阶 2 + 4：默认分类器
internal CanExceptionSeverity Classify(Exception exception, CanExceptionSource source)
{
    if (exception is OperationCanceledException) return CanExceptionSeverity.Info;
    if (exception is CanBusDisposedException && source == CanExceptionSource.BackgroundLoop)
        return CanExceptionSeverity.Info;
    if (exception is CanKitException) return CanExceptionSeverity.Error;
    return CanExceptionSeverity.Error;
}

// 低阶 8：硬件错误用信息结构（而非异常）
public event EventHandler<ICanErrorInfo> ErrorFrameReceived;
```

**事件模型的三件套**（第 4 章已列出，这里补上「各管什么」）：

| 事件 | 语义 | 典型用途 |
| --- | --- | --- |
| `FrameObserved` | 收到正常帧 | 业务处理 |
| `ErrorFrameReceived` | 控制器检测到**硬件错误** | 线束诊断、总线健康监控 |
| `BackgroundExceptionOccurred` | 后台循环的**非致命**异常 | 记录、告警 |
| `FaultOccurred` | **致命**故障，通道可能已不可用 | 重连、降级、上报 |

## 10.6 结构提取：这一步可迁移到哪里

### 模式 29：错误的正交分解

```
设计错误处理时，不要先问「有几种错误」，而先问：
  ① 它在哪条线程上发生？（被调用者能感知吗）
  ② 它严重到什么程度？（用户该做什么）
  ③ 它是谁的责任？（谁能修）
三个答案定了，传播机制（异常/事件/信息结构）与分类（错误码）就都定了。
```

**适用场景**：任何「多来源、多严重度」的错误体系（网络、存储、设备、权限）。

### 模式 30：把策略从控制流挪到数据

```
你写了一段「如果 X 就做 A，否则做 B」的判断，且它可能因场景而变：
  把它改成「给一组阈值」，然后统一判断 sev >= threshold。
  收益：加类型不改代码；换场景只改配置；用户可自定义。
```

**识别信号**：你在代码注释里写过「这里可以根据需要调整」。

### 模式 31：错误上报路径必须自保

```
准备在 catch 块里调用某个上报函数（日志/监控/通知）：
  问：如果它抛异常会怎样？
    会叠加二次故障 → 给它包上 try/catch，并考虑换成"计数器"这类不会失败的通道。
```

### 模式 32：「只发生一次」的原子去重

```
某个动作在「持续故障」期间会被反复触发：
  用 Interlocked.Exchange(ref flag, 1) == 0 保证只执行一次；
  并顺手把「停止持续失败」的动作放进同一个分支。
```

**识别信号**：事件风暴、日志刷屏、重连被反复打爆。

### 模式 33：区分「代码错」与「世界的事件」

```
你收到一个「坏事发生了」的信号：
  问：是代码没按预期工作，还是物理世界发生了某件事？
    前者 → 异常（有堆栈、有责任人）
    后者 → 信息结构（有类型、有位置、有指标）
```

**适用场景**：硬件错误、网络抖动、时钟跳变、外部依赖超时。

## 10.7 迁移练习

**练习 1（三轴）**：列出你项目里 8 个典型错误，逐个填三轴：

| 错误 | 同步/异步 | 致命性 | 归属 | 现在的传播方式 | 合理吗 |
| --- | --- | --- | --- | --- | --- |

**练习 2（策略外移）**：找出你项目里一个「异常类型 → 处理动作」的判断链，估算：

> 加一种类型要改几处？改容忍度要改几处？

**练习 3（自保审计）**：检查你项目里所有日志/埋点/通知调用，是否有「它抛异常会毁掉主流程」的风险。

**练习 4（事件风暴）**：找出一个「持续故障时会反复触发」的动作，加上去重。

## 本章小结

- 错误天然是**多维的**：同步性 × 致命性 × 归属。三者分别决定**传播机制**、**用户动作**、**错误码**。
- 严重程度用**枚举**（可扩展），不用 `bool`。
- 核心手法是**把策略从控制流挪到数据**：`阈值 + 可插拔分类器`。
- 未知错误取「**误判代价小的一侧**」：宁记日志，不误杀通道。
- 错误上报路径**必须自保**——二次故障的排查成本远高于原始故障。
- 故障用 `Interlocked` 去重，**只报一次**，并顺手停止循环。
- 取消是「预期行为」，默认忽略但**可配置**。
- 硬件错误是「**世界的事件**」而非「代码的错」，用**信息结构**表达。

## 延伸阅读

- 下一道题：怎么把一套复杂的协议，稳稳地架在一个极简的地基上？→ [第 11 章 题八 · 协议要能架在极简地基上](11-forced-isotp.md)。
- 想看这道题的完整代码：第一版《CanKit 深入解析》第 12 章。

---

[← 上一章：题六 · 能力不该写在纸上](09-forced-capability.md) | [返回目录](README.md) | [下一章：题八 · 协议要能架在极简地基上 →](11-forced-isotp.md)




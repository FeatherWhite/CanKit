# 第 5 章 题二 · 适配器不该认识内核

> 第 4 章解决「一个类型内部的差异怎么编码」。这一章解决**两个程序集之间**的差异怎么编码。

## 5.1 这道题是被什么逼出来的

**场景**：库要支持 7 家厂商的 CAN 硬件——PCAN、Kvaser、SocketCAN、ZLG、Vector、ControlCAN、Virtual。每一家的 SDK 完全不同，接口、句柄、错误码、结构体全都不一样。

**约束**：

| # | 约束 | 为什么不能让步 |
| --- | --- | --- |
| C1 | 加第 8 家厂商时，**不改内核** | 否则内核变成「所有人共用的改动点」，每次都要回归全部厂商 |
| C2 | 内核**不引用**任何厂商程序集 | 否则用户只想用 A 家，却被强制拖上 B、C、D 家的依赖 |
| C3 | 用户**不写代码**就能注册适配器 | 否则「可插拔」只是口号 |
| C4 | 内核的单元测试**不加载**任何原生库 | 否则 CI 需要 7 种驱动 |

**被逼到墙角的那一刻**是 C1 与 C2 的合谋：

> 想让 C1 成立，内核必须能「调用一个它写成时还不存在的实现」。
> 想让 C2 成立，内核不能 `using` 那些实现。
>
> **在「不能引用类型」的前提下，调用一个未知实现——怎么办？**

## 5.2 直觉答案：一个巨大的 `switch`

最直接的做法，是在门面里按字符串分发：

```csharp
// 直觉方案
public static ICanBus Open(string endpoint, Action<Config>? configure = null)
{
    var ep = Parse(endpoint);
    switch (ep.Scheme)
    {
        case "pcan":     return PcanEndpoint.Open(ep, configure);
        case "kvaser":   return KvaserEndpoint.Open(ep, configure);
        case "socketcan":return SocketCanEndpoint.Open(ep, configure);
        case "zlg":      return ZlgEndpoint.Open(ep, configure);
        // ... 每加一家，改这里 + 加 using
    }
}
```

**三个致命问题，逐条说清：**

### 问题一：依赖方向反了

为了写上面这段 `switch`，内核必须 `using CanKit.Adapter.PCAN;` 等等。

于是依赖图变成：

```
      CanKit.Core  ──引用──▶  CanKit.Adapter.PCAN  ──引用──▶  Peak.Can.Basic
                   ──引用──▶  CanKit.Adapter.Kvaser ──引用──▶  Kvaser.CanLib
                   ──引用──▶  ...
```

**这个箭头方向是错的**：本该是「适配器依赖内核」，现在成了「内核依赖适配器」。结果是：

- 内核无法单独测试（要拖上 7 个厂商 SDK）；
- 用户只想用 SocketCAN，却被迫引用 PCAN 的 NuGet 包；
- 任何一家厂商的 SDK 不兼容，**整个内核无法编译**。

### 问题二：改动点无法消去

`switch` 的存在意味着：**总有一个文件，在每次新增厂商时都要被修改。**

这不是「麻烦」的问题，而是**它使 C1 永久不可能成立**——无论重构多少次，那个 switch 永远在。

> 识别这类信号的标志：**「每加一个东西，都要改同一个文件」**。
> 这种文件的正确数量是 **0 个**。

### 问题三：`switch` 里的每个分支都是一次「编译期绑定」

即使把 `switch` 改成字典：

```csharp
var map = new Dictionary<string, Func<...>>
{
    ["pcan"] = PcanEndpoint.Open,      // 仍然需要 using
    ["kvaser"] = KvaserEndpoint.Open,  // 仍然需要 using
};
```

**问题没解决**：字典只是把 `switch` 换成了查表，但**表的初始化代码仍然在内核里**，仍然要引用类型。

> **关键洞察**：真正的约束不是「不要 `switch`」，而是「**内核不能写出实现的名字**」。
> 只要内核里出现了适配器的**类型名**，依赖就是反的——无论你用什么语法糖包它。

## 5.3 降阶链

### 低阶问题 1：内核**到底**需要知道适配器的什么？

不要问「适配器有什么」，要问「**内核用它做什么**」。列出来：

| 内核要做的事 | 输入 | 输出 |
| --- | --- | --- |
| 打开通道 | endpoint + 配置回调 | `ICanBus` |
| 枚举可用端点 | scheme | 一串 `BusEndpointInfo` |
| 查询能力 | endpoint + 配置回调 | `Capability` |

**观察这三行的共同点**：它们全是「**输入 → 输出**」，没有一行需要知道「实现是哪个类」。

> **结论**：内核需要的是**函数**，不是**类型**。
> ✅ 可验证：把三件事写成签名，检查签名里有没有出现具体类型
> ✅ 缩空间：排除「内核必须知道类型」这个前提
> ✅ 不靠灵感：列功能清单

### 低阶问题 2：那内核能不能只持有函数？

能。把「打开」定义成一个委托类型：

```csharp
public delegate ICanBus OpenHandler(CanEndpoint ep, Action<IBusInitOptionsConfigurator>? configure);
```

内核的表里存的就是它：

```csharp
private readonly Dictionary<string, OpenHandler> _handlers =
    new(StringComparer.OrdinalIgnoreCase);          // scheme -> 打开函数
```

**这一步是整道题的分水岭。**

一旦内核只持有 `Func<...>` / `delegate`，它的源代码里就**再也不会出现任何适配器的类型名**——依赖方向自动纠正。

> 这就是依赖倒置的真正含义：**不是「面向接口编程」这句口号，而是「把类型换成函数」。**
> ✅ 可验证：在内核源码里搜 `using CanKit.Adapter`，应为 0 处
> ✅ 缩空间：确定「存委托」这一根本策略
> ✅ 不靠灵感：签名替换

### 低阶问题 3：内核怎么知道「有哪些适配器」？

既然不能引用，就只能**在运行时发现**。

三个子问：

**3a. 发现的对象是什么？** → 是「一段注册声明」，不是一个类型。

**3b. 怎么标记「这是一段注册声明」？** 两种方式：

| 方式 | 优点 | 缺点 |
| --- | --- | --- |
| 命名约定（如 `*Register` 结尾） | 零成本 | 约定会被破坏；难以携带参数（scheme、顺序）；写错了很难诊断 |
| **特性（Attribute）** | 显式契约；可带参数；可禁用；可排序 | 需要一点反射成本 |

选**特性**：`[CanRegistryEntry(CanRegistryEntryKind.Adapter, "PCAN")]`。

> 关键理由：**约定是隐式的，特性是显式的**。显式的契约才能被工具检查、被文档引用、被错误信息命中。
> ✅ 可验证：反射扫描能列出全部注册类
> ✅ 缩空间：确定「特性 + 反射」这条路
> ✅ 不靠灵感：对比两种标记方式的可维护性

**3c. 扫什么范围？** → 已加载的程序集。

### 低阶问题 4：反射扫不到「没被加载」的程序集怎么办？

这是一个**真实的坑**，必须先想到：

> 用户代码只 `using CanKit.Core`，从未显式引用 `CanKit.Adapter.PCAN`。
> .NET 按需加载 → PCAN 程序集**根本没被加载** → 反射扫不到 → 用户报「找不到 pcan 端点」。

`Assembly.Load` 才行——但内核查不到名字，因为名字在适配器里。**死循环？**

**破解点**：注意一件被忽略的事实——

> **「谁引用了谁」这件事，在编译期是完全已知的。**

编译 `MyApp` 时，MSBuild 清楚地知道它引用了 `CanKit.Core` 与 `CanKit.Adapter.PCAN`。那么：

**把这份「编译期已知的信息」序列化到运行期即可。**

具体做法：编译期生成一个常量清单，运行时按清单主动加载：

```csharp
// 编译期生成（CanKit.Core.Internal.AdapterPreloadList）
internal static class AdapterPreloadList
{
    public static readonly string[] Assemblies =
    {
        "CanKit.Adapter.PCAN", "CanKit.Adapter.Kvaser", /* ... */
    };
}

// 运行时使用（在注册表构建之前）
foreach (var name in AdapterPreloadList.Assemblies)
    try { Assembly.Load(new AssemblyName(name)); } catch { /* 该厂商未随应用发布 */ }
```

> ✅ 可验证：只引用 Core + PCAN 的应用，能枚举到 pcan 端点
> ✅ 缩空间：排除「必须手工注册」这条违反 C3 的路
> ✅ 不靠灵感：注意「编译期已知」这个事实

### 低阶问题 5：「声明我有什么」与「怎么注册」该不该耦合？

**直觉做法**：让每个适配器自己写注册代码。

```csharp
// 适配器里
CanRegistry.Instance.RegisterProvider(new PcanProvider());
CanRegistry.Instance.RegisterEndpoint("pcan", PcanEndpoint.Open);
```

**三个问题**：

1. 注册逻辑散落在 7 个适配器里；
2. 内核想改注册方式（加日志、加校验、加顺序）→ **要改 7 处**；
3. 适配器必须引用内核 → **依赖方向又反了**（适配器本应只依赖抽象）。

**降阶后的做法**：把「数据」与「算法」分开。

| 角色 | 由谁提供 | 内容 |
| --- | --- | --- |
| **Register（数据）** | 适配器 | 只声明「我实现了哪些接口 / 我提供什么」 |
| **Entry（算法）** | 内核 | 「怎么注册」的逻辑，按接口类型分派 |

于是形成一张**矩阵**：

```
              RegisterFactories   RegisterProviders   RegisterEndpoints
PcanRegister        ✓                   ✓                   ✓
KvaserRegister      ✓                   ✓                   ✓
ZlgRegister         ✓                   ✓                   ✓
```

**收益量化**：

| 动作 | 直觉方案 | 矩阵方案 |
| --- | --- | --- |
| 加一家厂商 | 改 1 处适配器代码 | 不改内核，只加一个 Register 类 |
| 加一个「注册维度」 | 改 7 处适配器 | **加 1 个 Entry** |
| 改注册方式（如加日志） | 改 7 处 | **改 1 个 Entry** |

> 这就是「**N×M 问题**」的标准解法：把两个维度各自独立，让新增只需动其中一维。
> ✅ 可验证：适配器里搜 `Registry`，应只有特性与接口实现，没有注册调用
> ✅ 缩空间：确定「数据/算法分离」的结构
> ✅ 不靠灵感：对「加一个维度要改几处」计数

### 低阶问题 6：注册时某个适配器抛异常怎么办？

**分两类，处理相反：**

| 情况 | 处理 | 为什么 |
| --- | --- | --- |
| 单个适配器**实例化/注册失败** | **fail soft**：记日志，继续注册其它 | 一个不兼容的适配器，不该让整个库不可用 |
| **重复的 scheme**（两个适配器都声明 `pcan`） | **fail hard**：立刻抛异常 | 这是配置错误，静默会导致「随机打开到错的那家」——极难排查 |

```csharp
foreach (var (order, entry, desc) in entries.OrderBy(e => e.Order))
{
    try { entry.Register(registerName, register); }
    catch (Exception ex) { CanKitLogger.LogWarning($"... {desc}", ex); }   // fail soft
}

// 但重复 scheme 直接抛
if (_adapters.ContainsKey(scheme))
    throw new InvalidOperationException($"Duplicate scheme '{scheme}'.");
```

**这条的普适结构**：

> **「环境不确定」的部分要 fail soft（记录并继续）；「配置确定」的部分要 fail hard（立刻失败）。**

适配器是否存在，取决于部署环境 → soft；两个适配器抢同一个名字，是开发者写错了 → hard。

> ✅ 可验证：塞一个会抛异常的假适配器，其余适配器仍能注册
> ✅ 缩空间：确定异常策略的两分法
> ✅ 不靠灵感：按「谁该负责」分类

### 低阶问题 7：并发下读表安全吗？

三个具体隐患，逐个处理：

| 隐患 | 现象 | 处理 |
| --- | --- | --- |
| 字典被并发读写 | `InvalidOperationException: Collection was modified` | **单锁**保护全部字典 |
| 遍历时被修改 | 枚举中途崩溃 | 在锁内**取快照**（`ToArray()`），锁外遍历 |
| 打开设备耗时长 | 持锁期间其它线程全部阻塞 | **锁内查表，锁外调用** |

```csharp
public bool TryOpenEndPoint(string endpoint, Action<...>? configure, out ICanBus? bus)
{
    var ep = CanEndpoint.Parse(endpoint);

    OpenHandler? h;
    lock (_sync)                                   // ← 锁内：只查表
    {
        if (!_handlers.TryGetValue(ep.Scheme, out h)) { bus = null; return false; }
    }

    bus = h(ep, configure);                        // ← 锁外：可能耗时数百毫秒
    return true;
}
```

再加一个**惰性单例**，保证注册只跑一次：

```csharp
private static readonly Lazy<CanRegistry> _registry =
    new(BuildRegistry, LazyThreadSafetyMode.ExecutionAndPublication);
```

**为什么是 `ExecutionAndPublication`**：它保证多线程同时首次访问时，构建函数只执行一次，且其它线程等到构建完成才拿到实例。

> ✅ 可验证：并发调用 `Open` / `Enumerate` 不崩（CanKit 有专门的并发测试）
> ✅ 缩空间：确定锁的粒度与位置
> ✅ 不靠灵感：列出并发的三个隐患

## 5.4 信号表

| ① 信号（你看到的） | ② 调用什么 | ③ 为什么是它（连接） | ④ 不奏效时怎么降阶 |
| --- | --- | --- | --- |
| **每加一个实现，都要改同一个文件** | **把「类型」换成「函数」** | 内核真正需要的是「一个入口」，不是「一个类型」 | 若入口签名不稳定 → 先抽一个最小接口，等稳定后再退化为函数 |
| 内核里出现了实现的**类型名** | 同上（这是最硬的判据） | 只要源码里出现名字，依赖方向就是反的——语法糖包不住 | 若必须引用（如工厂注册表） → 把引用移到**组合根**（应用侧） |
| 「谁引用了谁」编译期已知、运行期不知道 | **编译期生成清单，运行期主动加载** | 用「序列化编译期信息」弥补运行期的无知 | 若代码生成不可用 → 提供显式 `Preload(params string[])` API |
| 需要标记「这是一段插件声明」 | **特性 + 反射（显式契约）** | 约定是隐式的，特性是显式的；显式才能被工具检查 | 若反射成本敏感 → 缓存扫描结果，只扫一次 |
| N 个数据 × M 种处理方式 | **数据/算法分离（矩阵）** | 让两个维度各自独立，新增只动一维 | 若维度会失控膨胀 → 改为配置驱动（外部清单） |
| 组件来自**不确定的部署环境** | **fail soft（记录并继续）** | 环境不确定性不该阻断整个系统 | 若失败会引发连锁故障 → 改为局部隔离 + 显式禁用 |
| 两个组件抢同一个名字 | **fail hard（立刻抛异常）** | 这是**开发者写错了**，静默会导致随机行为 | 若确需共存 → 引入命名空间或优先级显式声明 |
| 一个表被并发读、偶尔写；写操作还耗时 | **单锁 + 快照遍历 + 锁外调用** | 遍历不能持锁；耗时操作不能持锁 | 若无写操作（只读表） → 换不可变结构，完全免锁 |

## 5.5 回到源码：每个小问的落点

```csharp
// 低阶 1 + 2：内核只持有「函数」
public bool TryOpenEndPoint(string endpoint, Action<IBusInitOptionsConfigurator>? configure, out ICanBus? bus)
{
    var ep = CanEndpoint.Parse(endpoint);
    Func<CanEndpoint, Action<IBusInitOptionsConfigurator>?, ICanBus>? h;
    lock (_sync)                                 // 低阶 7：锁内查表
    {
        if (!_handlers.TryGetValue(ep.Scheme, out h)) { bus = null; return false; }
    }
    bus = h(ep, configure);                      // 低阶 7：锁外调用
    return true;
}

// 低阶 3：特性 + 反射发现
[CanRegistryEntry(CanRegistryEntryKind.Adapter, "PCAN")]
internal sealed class PcanCoreRegister : ICanRegisterFactory, ICanRegisterProviders, IRawRegisterEndpoint
{
    public (string FactoryId, ICanFactory Factory) Factory => ("PCAN", new PcanFactory());   // 低阶 5：只声明数据
    public IEnumerable<ICanModelProvider> Providers => [new PcanProvider()];
    public RawEndpointRegistration Endpoint
        => new("pcan", PcanEndpoint.Open, PcanEndpoint.Prepare)
        {
            Alias = ["pcanbasic", "peak"],
            Enumerate = PcanEndpoint.Enumerate
        };
}

// 低阶 3 + 7：惰性单例，只构建一次
private static readonly Lazy<CanRegistry> _registry =
    new(BuildRegistry, LazyThreadSafetyMode.ExecutionAndPublication);

private readonly object _sync = new();   // 唯一一把锁，保护全部字典

// 低阶 4：预加载清单（编译期生成）
var genType = Entry().GetType("CanKit.Core.Internal.AdapterPreloadList", false);
if (genType?.GetField("Assemblies", ...)?.GetValue(null) is string[] names)
    foreach (var n in names) try { SafeLoad(new AssemblyName(n)); } catch { }

// 低阶 5：内核自己的 Entry 是「算法」
[CanRegistryEntry(CanRegistryEntryKind.Adapter, "Factories", Order = -100)]
internal sealed class RegisterFactoriesEntry : ICanRegistryEntry
{
    public void Register(string name, ICanRegister register)
    {
        if (register is not ICanRegisterFactory fr) return;      // 按接口分派
        var (id, factory) = fr.Factory;
        try { CanRegistry.Instance!.RegisterFactory(id, factory); }
        catch (Exception ex) { CanKitLogger.LogWarning($"...", ex); }   // 低阶 6：fail soft
    }
}

// 低阶 7：快照遍历
KeyValuePair<string, Func<IEnumerable<BusEndpointInfo>>>[] enumerators;
lock (_sync) enumerators = _enumerators.ToArray();    // 锁内快照
foreach (var e in enumerators) { /* 锁外遍历 */ }
```

## 5.6 结构提取：这一步可迁移到哪里

### 模式 7：依赖倒置的操作定义

> **把类型换成函数。**

判断依赖是否真的倒置了，只需一条检查：

```
在内核源码里搜索实现方的命名空间 / 类型名。
  搜不到 → 倒置成功
  搜得到 → 无论用什么语法糖，依赖仍是反的
```

**适用场景**：插件系统、驱动框架、序列化器选择、策略注入、测试替身。

### 模式 8：N×M 问题的标准解法

```
发现「N 种东西」×「M 种处理」导致改动点时 N×M：
  拆成「数据（N 个声明）」×「算法（M 个处理）」
  于是：加一种东西 → 加 1 个数据类；加一种处理 → 加 1 个算法类
```

**适用场景**：多后端 × 多能力、多协议 × 多编码、多存储 × 多操作。

### 模式 9：用「编译期已知」弥补「运行期无知」

```
运行期需要一份「编译期才知道」的清单：
  不要手工维护它；
  让构建过程生成一个常量（代码生成 / MSBuild 任务），运行时读取。
```

**适用场景**：插件清单、DI 容器（源生成）、AOT 反射裁剪、国际化资源清单。

### 模式 10：fail soft / fail hard 的两分法

```
一批组件注册/初始化失败：
  问「是谁的责任」：
    环境不确定（依赖缺失、版本不符）→ fail soft：记录，继续
    开发者写错（重名、错类型）      → fail hard：立刻抛
```

这条的收益很大：它把「要不要吞掉异常」这个常年争论的问题，变成了一个**可判定的问题**。

### 模式 11：锁的边界 = 「不可并发的部分」

```
一批共享数据被并发访问：
  ① 查表（快）  → 锁内
  ② 遍历（怕被改）→ 锁内取快照，锁外遍历
  ③ 真正的工作（慢）→ 锁外
```

**一句话**：**锁保护「引用完整性」，不保护「业务时长」。**

## 5.7 迁移练习

**练习 1（识别）**：你的项目里有没有「每加一个 X，就要改同一个文件」的地方？把那个文件找出来，数一数它被改过几次（看 git 历史）。

> 如果被改过 3 次以上，它就是一个依赖倒置的候选点。

**练习 2（检查）**：打开你项目的核心模块，搜索所有 `using` 里出现的**具体实现命名空间**。凡是核心代码引用了具体实现的地方，都是反向依赖。

**练习 3（矩阵）**：找一组「N 种 × M 种」的代码（例如「N 种消息 × M 种序列化」），画出矩阵，数一数每加一种要改多少处。

**练习 4（分类）**：把你项目里所有 `catch` 块列出来，逐个判定：这次失败是「环境不确定」还是「配置写错了」？

> 若是前者却写了 fail hard → 你的系统太脆；
> 若是后者却写了 fail soft → 你的系统会静默出错。

## 本章小结

- 这道题的硬约束是「**内核不能写出实现的名字**」。识别它的标志：每加一个实现就要改同一个文件。
- 直觉方案（`switch` / 字典）都失败，因为**表的初始化代码仍在内核里**。
- 降阶的关键一步是**把类型换成函数**——这才是依赖倒置的操作定义。
- 「反射扫不到未加载程序集」的破解点是：**「谁引用了谁」在编译期已知**，把它序列化到运行期。
- 注册逻辑拆成「**数据（Register）× 算法（Entry）**」，把 N×M 问题降为 N+M。
- 异常策略按「**谁的责任**」二分：环境不确定 → fail soft；配置写错 → fail hard。
- 锁只保护「引用完整性」：锁内查表、锁外调用、快照遍历。

## 延伸阅读

- 下一道题：当生产者比消费者快十倍，数据往哪里放？→ [第 6 章 题三 · 慢消费者不该拖垮硬件](06-forced-backpressure.md)。
- 想看这道题的完整代码：第一版《CanKit 深入解析》第 6、8 章。

---

[← 上一章：题一 · 统一的帧](04-forced-frame.md) | [返回目录](README.md) | [下一章：题三 · 慢消费者 →](06-forced-backpressure.md)



# 第 9 章 题六 · 能力不该写在纸上

> 上一章解决「怎么连」。这一章解决「连上之前，怎么知道它能干什么」。

## 9.1 这道题是被什么逼出来的

**场景**：同一型号的 CAN 设备，能力可能完全不同：

- 同一款 PCAN，老批次不支持 CAN FD，新批次支持；
- 同一款 Kvaser，有的带硬件周期发送，有的不带；
- 同一款 ZLG，不同固件对硬件过滤规则的数量限制不同；
- 同一个 SocketCAN 接口，`vcan` 与真实 `can0` 的能力也不同。

**约束**：

| # | 约束 | 为什么不能让步 |
| --- | --- | --- |
| C1 | **打开之前**就要能知道能力 | 否则用户无法决定「该按 FD 配置还是按经典配置」 |
| C2 | 能力必须**随硬件变化** | 写死的能力表，三个月后必然过期 |
| C3 | 探测失败**不能阻塞使用** | 驱动没装、权限不足、远程会话——都是常态 |
| C4 | 探测**不能有破坏性副作用** | 不能因为「查一下能力」就把设备重置了 |
| C5 | 配置期**不能因为能力不符就抛异常** | 用户可能在配置阶段就调用链式 API |

**被逼到墙角的那一刻**是 C1 与 C2 的冲突：

> C1 说：能力必须在打开前已知。
> C2 说：能力只有硬件知道。
>
> **在「不能打开」的前提下，从硬件那里拿信息——这可能吗？**

## 9.2 直觉答案：写在静态声明里

最自然的做法是先声明一份能力表：

```csharp
public sealed class PcanProvider : ICanModelProvider
{
    public CanFeature StaticFeatures => CanFeature.CanClassic
                                      | CanFeature.CanFd          // ← 写死了
                                      | CanFeature.RangeFilter
                                      | CanFeature.ErrorFrame
                                      | CanFeature.ListenOnly
                                      | CanFeature.Echo;
}
```

**三条路都不通：**

| 写法 | 后果 |
| --- | --- |
| **写全**（乐观） | 用户按声明配置 CAN FD → 硬件不支持 → 运行期报出难以理解的驱动错误 |
| **写小**（悲观） | 明明支持的功能用不了；用户会以为「这个库不行」 |
| **写死某个型号** | 换个批次就不对；维护者被迫不断更新这张表 |

**三条路失败的共同原因**：

> 它们在用「**代码里的常量**」去表达「**硬件的事实**」。
>
> 而硬件的事实，只能在运行时、从硬件那里拿到。

**动作一：翻译**

问一句：**「能力」是关于什么的「事实」？**

| 事实类型 | 由谁决定 | 例子 |
| --- | --- | --- |
| **代码事实** | 源码 | 「这个类实现了 `ITransceiver`」 |
| **环境事实** | 部署环境 + 硬件 | 「这块板子支持 CAN FD」 |

**能力属于「环境事实」。**

而环境事实有一个根本性质：

> **它不能在编译期被完全确定，只能在运行期被探测——或者被合理地声明为上界。**

这一翻译直接决定了后面整条链的形状。

## 9.3 降阶链

### 低阶问题 1：环境事实可以从哪几个来源得到？

列出所有可能来源，并标注成本：

| 来源 | 成本 | 准确性 | 副作用 |
| --- | --- | --- | --- |
| **① 代码里的静态声明** | 零 | 低（可能过时/高估） | 无 |
| **② 向驱动查询** | 低（一次原生调用） | 高 | **会加载原生库** |
| **③ 试探性实测**（真的发一帧看行不行） | 高 | 最高 | **会动硬件** |

**为什么不直接用③**：实测的副作用太大（可能改变总线状态、可能触发对端逻辑）。**能力查询不该有业务后果。**

**为什么不只用②**：②可能在环境不完整时失败（驱动缺失）。

> ✅ 可验证：三个来源的成本/准确性/副作用可以列表对比
> ✅ 缩空间：确定「只用 ① 和 ②」，排除 ③
> ✅ 不靠灵感：列清单 + 标注属性

### 低阶问题 2：① 和 ② 怎么组合？

直觉是「② 优先，失败用 ①」。但这里有个更细的问题：

> 如果 ② 说「不支持 FD」，而 ① 说「支持」，听谁的？→ 听 ②（更准）。
> 如果 ② 说「支持」，① 说「不支持」，听谁的？→ 还是听 ②，但① 显然写错了。

**结论**：② 是**权威**，① 是**兜底**。

那么 ① 该怎么写？→ **写成「上界」**（可能出现的最全集合）。

```
StaticFeatures  = 该设备族「理论上」支持的全部能力   ← 上界
实际能力         = StaticFeatures 经 ② 裁剪后的结果
```

> ✅ 可验证：② 成功时结果 ⊆ ①；② 失败时结果 = ①
> ✅ 缩空间：确定「上界 + 裁剪」的两层结构
> ✅ 不靠灵感：追问「谁更权威」

### 低阶问题 3：为什么 ① 要写成「上界」而不是「典型值」？

这是一个很容易被忽略、但影响很大的选择。关键在 **C5（配置期不能抛异常）**：

```csharp
using var bus = CanBus.Open("pcan://PCAN_USBBUS1", cfg =>
{
    cfg.Fd(1_000_000, 2_000_000)         // ← 如果配置器在这里就校验「设备支持 FD 吗」
        .SetProtocolMode(CanProtocolMode.CanFd);   //    那么不支持 FD 的硬件会在这里抛异常
});
```

**问题**：配置阶段**还没有探测过**（探测发生在 `Open` 内部），所以配置器无法知道真实能力。

于是有两条路：

| 方案 | 配置期行为 | 用户体验 |
| --- | --- | --- |
| 用「典型值」校验 | 不支持 FD 的硬件在配置期就抛 | 用户看到「配置无效」，但不知道是因为硬件 |
| **用「上界」校验** | 一律放行 | 用户能配置；若硬件不支持，在**打开时**得到清晰错误 |

**选上界**。理由：

> **在信息不足的阶段，宁可不校验，也不要误报。**
> 误报（说「配置无效」但其实是硬件不支持）会把用户引向错误的方向。

CanKit 的源码注释把这条说得非常清楚：

> *一般是最大功能集合，在运行时进行限制，防止 Configurator 阶段抛出异常。*

> ✅ 可验证：用不支持 FD 的设备配置 FD，配置期不抛，打开时给出可读错误
> ✅ 缩空间：确定静态声明的**语义**（上界，而非典型值）
> ✅ 不靠灵感：追问「这个阶段有足够信息吗」

### 低阶问题 4：探测放在哪个阶段做？

回顾第 8 章的两段式：`Prepare`（不占资源）与 `Open`（占资源）。

探测应该放在 **`Prepare` / `QueryCapabilities`** 里，因为用户的目的就是「**打开前**知道能力」。

```csharp
public static Capability QueryCapabilities(string endpoint, Action<IBusInitOptionsConfigurator>? configure = null)
{
    if (!BusEndpointEntry.TryPrepare(endpoint, configure, out var prepared) || prepared == null)
        throw new CanFactoryException(...);

    if (prepared.Provider is ICanCapabilityProvider sniffer)          // ② 优先
        return sniffer.QueryCapabilities(prepared.BusOptions);

    return new Capability(prepared.Provider.StaticFeatures);          // ① 兜底
}
```

> ✅ 可验证：`QueryCapabilities` 不产生设备句柄
> ✅ 缩空间：确定探测的位置
> ✅ 不靠灵感：由「用户目的」反推阶段

### 低阶问题 5：探测失败怎么办？（C3）

**必须 fail soft**——但要**有痕迹**。

```csharp
internal static Capability QueryCapabilities(PcanChannel handle, CanFeature originFeatures)
{
    if (Api.GetValue(handle, PcanParameter.ChannelFeatures, out uint feature) == PcanStatus.OK)
    {
        var feats = (PcanDeviceFeatures)feature;
        CanFeature dyn = originFeatures;
        if ((feats & PcanDeviceFeatures.FlexibleDataRate) == 0)
            dyn &= ~CanFeature.CanFd;           // 裁剪：硬件不支持 → 去掉该能力
        originFeatures = dyn;
    }
    else
    {
        CanKitLogger.LogWarning($"PCAN: PcanBus get channel features failed. Channel={handle}");
    }                                            // ← fail soft：记录，但继续
    return new(originFeatures);
}
```

**为什么「记录」这一步不能省**：

> fail soft 的代价是「可能高估能力」。如果不记录，高估就变成了**静默**的——
> 用户会遇到「配置时允许、使用时失败」的落差，却不知道原因。

> ✅ 可验证：模拟探测失败，能力退回静态值且日志中有警告
> ✅ 缩空间：确定失败路径的行为
> ✅ 不靠灵感：追问「失败会被谁发现」

### 低阶问题 6：探测结果要不要缓存？

**要。** 理由：

- 探测会加载原生库、调用驱动——有成本；
- 同一进程内，同一通道的能力**在一次运行中不会变**；
- 若不缓存，用户在循环里调 `QueryCapabilities` 就会反复付出成本。

但缓存有一个陷阱：**缓存键是什么？**

```csharp
// 缓存键 = 通道标识（而不是 endpoint 字符串）
// 因为 "pcan://PCAN_USBBUS1" 与 "pcan://?ch=PCAN_USBBUS1" 是同一通道
```

> 这条的普适结构：**缓存的键必须是「领域的身份」，而不是「输入的文本」。**

> ✅ 可验证：同一通道的不同写法命中同一份缓存
> ✅ 缩空间：确定缓存键
> ✅ 不靠灵感：追问「什么变了才需要重算」

### 低阶问题 7：探测的副作用要不要公开？（C4）

**要，而且必须写进文档。**

因为 `QueryCapabilities` 的实现里会调用 `Api.GetValue(...)`，这会**触发原生库加载**。

后果是：**在没装驱动的机器上，连「查询能力」都会失败。**

这不是 bug，而是**必须被声明的事实**：

> ⚠️ `Prepare` / `QueryCapabilities` 阶段**可能加载原生库**。
> 如果你需要在「完全不接触驱动」的前提下做纯解析，请只用 `CanEndpoint.Parse`。

这条的普适结构：

> **当你的「只读操作」带有副作用时，必须显式声明——否则用户会基于错误的心智模型设计系统。**

> ✅ 可验证：文档中明确写出副作用
> ✅ 缩空间：确定文档必须包含的内容
> ✅ 不靠灵感：审查「这个函数真的只读吗」

## 9.4 信号表

| ① 信号（你看到的） | ② 调用什么 | ③ 为什么是它（连接） | ④ 不奏效时怎么降阶 |
| --- | --- | --- | --- |
| 同一份「能力表」在不同硬件上都不对 | **先区分「代码事实」与「环境事实」** | 环境事实无法在编译期确定，只能运行期获取或声明为上界 | 若环境完全无法感知 → 只能靠文档 + 用户显式声明 |
| 需要在「使用前」知道环境信息 | **Prepare / Query 阶段探测** | 把「询问」与「占用」分离（见第 8 章） | 若探测必然占资源 → 提供「惰性探测」（首次使用时） |
| 探测可能失败（驱动缺失/权限） | **fail soft + 记录警告** | 环境不确定不该阻断使用 | 若失败会导致错误决策 → 提高日志级别或抛出可捕获的「能力未知」 |
| 静态声明与真实能力不一致 | **静态=上界，运行时裁剪** | 上界用于「信息不足的阶段」放行，真实值用于「信息充足的阶段」校验 | 若上界过于乐观 → 收紧上界（牺牲功能换取确定性） |
| 配置阶段抛「功能不支持」把用户搞懵 | **配置期宽松（用上界），运行期严格（用实值）** | 在信息不足的阶段，宁可不校验也不要误报 | 若必须配置期校验 → 把真实能力提前探测（接受探测副作用） |
| 同一信息被反复查询 | **缓存，键为「领域身份」而非输入文本** | 缓存的键必须是「什么变了才需要重算」的那个东西 | 若身份难以归一 → 缓存原始输入并接受冗余 |
| 「只读」操作其实有副作用 | **显式在文档与命名中声明** | 用户会基于你的 API 名假设它的成本与副作用 | 若无法声明清楚 → 拆成两个 API（纯解析 vs 需要探测） |

## 9.5 回到源码：每个小问的落点

```csharp
// 低阶 2 + 3：静态 = 上界（注释写清了意图）
public interface ICanModelProvider
{
    DeviceType DeviceType { get; }

    /// <summary>
    /// 支持的功能集合。
    /// 一般是最大功能集合，在运行时进行限制，防止 Configurator 阶段抛出异常。
    /// </summary>
    CanFeature StaticFeatures { get; }

    ICanFactory Factory { get; }
    (IDeviceOptions, IDeviceInitOptionsConfigurator) GetDeviceOptions();
    (IBusOptions, IBusInitOptionsConfigurator) GetChannelOptions();
}

// 低阶 2：上界的具体内容（PCAN 的 StaticFeatures）
public CanFeature StaticFeatures => CanFeature.CanClassic |
                                    CanFeature.CanFd |            // 上界：包含 FD
                                    CanFeature.RangeFilter |
                                    CanFeature.ErrorFrame |
                                    CanFeature.ListenOnly |
                                    CanFeature.Echo;

// 低阶 4：探测接口（实现方自愿提供）
public interface ICanCapabilityProvider
{
    Capability QueryCapabilities(IBusOptions busOptions);
}

// 低阶 4：门面优先用探测，失败退回静态
if (prepared.Provider is ICanCapabilityProvider sniffer)
    return sniffer.QueryCapabilities(prepared.BusOptions);
return new Capability(prepared.Provider.StaticFeatures);

// 低阶 5：裁剪 + fail soft
if (Api.GetValue(handle, PcanParameter.ChannelFeatures, out uint feature) == PcanStatus.OK)
{
    if ((feats & PcanDeviceFeatures.FlexibleDataRate) == 0)
        dyn &= ~CanFeature.CanFd;                      // 裁剪
}
else
{
    CanKitLogger.LogWarning($"PCAN: PcanBus get channel features failed. Channel={handle}");
}                                                       // fail soft + 痕迹

// 低阶 2：能力报告的两种内容（内置位标志 + 厂商自定义键值）
public sealed class Capability
{
    public CanFeature Features { get; }                              // 内置
    public IReadOnlyDictionary<string, object?> Custom { get; }      // 厂商特有（如规则条数）
}
```

**注意最后一段的设计**：`Capability` 除了内置位标志，还留了一个 `Custom` 字典。

这是为了容纳**无法用统一位标志表达**的厂商特性（例如「这个型号最多支持几条过滤规则」）。它和 endpoint 的 `Custom(key, value)` 是同一思路：

> **统一接口覆盖 90%，剩下 10% 用一个「逃生舱」承载，而不是污染公共接口。**

## 9.6 结构提取：这一步可迁移到哪里

### 模式 25：先区分「代码事实」与「环境事实」

```
你要在代码里表达一条信息：
  问：这条信息由谁决定？
    源码决定  → 代码事实 → 可以写死、可以编译期校验
    环境决定  → 环境事实 → 必须运行期获取，或声明为上界
```

**适用场景**：设备能力、数据库版本、操作系统特性、许可证权限、可选依赖是否存在。

> 这条能避免一整类 bug：「代码里写着支持，实际环境不支持」。

### 模式 26：上界声明 + 运行时裁剪

```
环境事实无法在编译期确定，但接口在编译期就要定义：
  静态声明 = 上界（可能的最全集合），用于「信息不足的阶段」放行
  运行期值 = 上界经裁剪后的结果，用于「信息充足的阶段」决策
```

**收益**：把「配置期误报」这个高频痛点直接消除。

**判据**：如果你在配置期抛过「不支持某功能」的异常，而你其实还没探测过——那就是误报。

### 模式 27：「只读操作」的副作用必须显式

```
准备把一个函数命名为 GetXxx / QueryXxx / TryPrepare：
  问：它真的没有副作用吗？
    有 → 要么改名（如 EnsureXxx / ProbeXxx），要么在文档首行声明
         （例如「本方法可能加载原生库」）
```

**为什么重要**：用户会**仅凭名字**推断 API 的成本。错误的心智模型会导致错误的架构决策（例如「我可以在启动时批量查询 100 个通道的能力」）。

### 模式 28：缓存的键是「领域身份」，不是「输入文本」

```
准备给某个查询加缓存：
  问：什么变了，结果才会变？
    用它做键，而不是用「用户传入的字符串」。
  例：缓存键是「通道」，不是 "pcan://PCAN_USBBUS1" 这行文本。
```

**识别信号**：同一个东西有多种写法（别名、大小写、参数顺序）时，用文本做键必然命中率低。

## 9.7 迁移练习

**练习 1（事实分类）**：列出你项目里 10 条「写死的配置/常量」，逐条判断它是「代码事实」还是「环境事实」。凡是环境事实却被写死的，都是潜在 bug。

**练习 2（误报排查）**：搜索你项目里所有「配置/初始化阶段」抛出的「不支持」类异常，问：

> 抛出这个异常时，我真的已经探测过环境了吗？

**练习 3（上界）**：为你的一个多实现系统，写出每个实现的 `StaticFeatures` 上界，并标注哪些是「可能过时」的。

**练习 4（副作用审计）**：列出你项目里所有以 `Get` / `Query` / `Is` 开头的方法，逐个问：

> 它真的没有副作用吗？（网络请求？文件 IO？缓存写入？日志？）

## 本章小结

- 能力的本质是**环境事实**，而环境事实**不能在编译期确定**——这是整章的地基。
- 三个来源各有代价：静态（零成本、可能过时）、驱动查询（准确、会加载库）、实测（最准、会动硬件）。
- **静态声明写成「上界」**，运行时裁剪到真实值——这样才能避免「配置期误报」。
- 探测放在 `Prepare` 阶段，让「询问能力」不必「占用设备」。
- 探测失败要 **fail soft + 记录痕迹**，否则「高估能力」会变成静默错误。
- 缓存键必须是**领域身份**（通道），而不是输入文本（endpoint 字符串）。
- 「只读操作」若有副作用（加载原生库），**必须在名字与文档中显式声明**。
- 无法统一的厂商特性，用 `Custom` 字典做**逃生舱**，而不是污染公共接口。

## 延伸阅读

- 下一道题：当错误来自三个完全不同的方向，「捕获并记录」远远不够，怎么办？→ [第 10 章 题七 · 错误必须有等级](10-forced-diagnostics.md)。
- 想看这道题的完整代码：第一版《CanKit 深入解析》第 8 章。

---

[← 上一章：题五 · 一个字符串打开所有硬件](08-forced-endpoint.md) | [返回目录](README.md) | [下一章：题七 · 错误必须有等级 →](10-forced-diagnostics.md)



# 第 13 章 题十 · 没有硬件怎么证明它对

> 前面九章做了十个设计决策。这一章是**收口**：你凭什么说自己是对的？

## 13.1 这道题是被什么逼出来的

**场景**：这些设计要证明自己是正确的——帧模型、注册表、背压、周期发送、异常脉冲、ISO-TP 调度……

但现实是：

- CI 服务器上**没有 CAN 硬件**；
- 也**没有厂商驱动**；
- 更没有**总线**。

**约束**：

| # | 约束 | 为什么不能让步 |
| --- | --- | --- |
| C1 | 核心逻辑必须**不依赖硬件**即可验证 | 否则 CI 形同虚设 |
| C2 | 不能只测「能编译」 | 那证明不了任何设计 |
| C3 | 一致性要能**跨 7 家厂商**验证 | 「换适配器不换行为」是核心承诺 |
| C4 | **拒绝假绿灯** | 「没测」必须显示为没测，而不是通过 |
| C5 | 每个修复都要留下**回归** | 否则同一个坑会踩第二次 |

**被逼到墙角的那一刻**是 C1 与 C3 的合谋：

> C1 说：测试不能碰硬件。
> C3 说：要验证七家的行为一致。
>
> **那么：怎么在「不碰任何硬件」的前提下，验证「七家行为一致」？**

## 13.2 直觉答案：三种都不行

### 方案 A：不测，靠手工验证

**问题**：架构会迅速退化。因为「并发安全」「生命周期」「背压丢帧」这些**恰恰是手工最难验证的**——它们只在特定时序下暴露。

### 方案 B：只测纯逻辑

```csharp
[Fact] void Classic_Frame_Rejects_9_Bytes() => Assert.Throws<...>(() => CanFrame.Classic(0x1, new byte[9]));
[Fact] void Dlc_Maps_Correctly() => Assert.Equal(12, CanFrame.DlcToLen(9));
```

**这些确实该测**，但覆盖面很窄。最危险的几类问题全在测试范围之外：

- 注册表的并发读写；
- 管道丢帧时是否归还内存；
- 后台异常是否真的唤醒了挂起的等待者；
- 原生库加载失败是否给出了可读错误。

### 方案 C：造一个万能 mock

写一个「什么都返回成功」的假适配器。

**问题**：它验证不了**共性差异**。真实的七家适配器在过滤、周期发送、超时语义上都不一样——用一个万能 mock 测出来的「一致」，是**假设出来的一致**，不是**验证出来的一致**。

**三个方案的共同缺陷**：

> 它们都在试图「绕过硬件」，但**没有先问清楚：哪些部分与硬件无关，哪些部分与硬件有关？**

**动作一：翻译**

把「测试」这件事按**与硬件的距离**分层：

| 层 | 内容 | 与硬件的关系 |
| --- | --- | --- |
| **L1 纯逻辑** | 帧模型、DLC 转换、位时序求解、过滤器谓词、异常分类 | **完全无关** |
| **L2 边界替身** | 总线收发闭环、背压、注册表、生命周期 | **需要"一个"总线，但不必是真硬件** |
| **L3 硬件相关** | 端点枚举、厂商能力、真实时序 | **必须真硬件** |

**翻译的收益**：

> 把「怎么测」这个笼统的问题，换成「**每一层用什么手段**」这个可以逐个回答的问题。
>
> 而且立刻能看出：**L2 是最大的那块，也是最容易被忽略的那块。**

## 13.3 降阶链

### 低阶问题 1：L1（纯逻辑）用什么手段？

**普通单元测试，不需要任何特殊机制。**

```csharp
[Fact]
public void Classic_Frame_Rejects_More_Than_8_Bytes()
    => Assert.Throws<ArgumentOutOfRangeException>(() => CanFrame.Classic(0x1, new byte[9]));

[Theory]
[InlineData(9, 12)] [InlineData(10, 16)] [InlineData(13, 32)] [InlineData(15, 64)]
public void Dlc_Maps_Fd_Lengths(byte dlc, int len)
{
    Assert.Equal(len, CanFrame.DlcToLen(dlc));
    Assert.Equal(dlc, CanFrame.LenToDlc(len));
}
```

**这一层的价值**：它把「设计决策」变成了**可执行的文档**。

- 为什么是 `readonly record struct`？→ 因为有测试在验证值的相等语义；
- 为什么帧型用枚举？→ 因为有测试在验证 `CanXl` 的取值；
- 为什么 DLC 是非线性的？→ 因为有 `[Theory]` 覆盖全部 16 个档位。

> ✅ 可验证：测试全绿
> ✅ 缩空间：确定 L1 的手段
> ✅ 不靠灵感：分层后自然得出

### 低阶问题 2：L2（边界替身）用什么手段？

这是最大的一块。有两个可用工具，**它们来自前面章节的成果**：

| 工具 | 来源 | 能验证什么 |
| --- | --- | --- |
| **内存适配器**（`MemoryHub` / `VirtualBus`） | 第 4 章的设计 | 收发闭环、Echo、过滤、释放、多通道隔离 |
| **编译期替换的假后端**（`#if FAKE`） | 第 12 章的设计 | 真实适配器的收发器逻辑（编解码、批量） |

**关键洞察**：

> L2 的可测试性**不是测试阶段才获得的**，而是**设计阶段就决定的**。
>
> 如果第 4 章没有把「总线」抽象成接口，如果第 12 章没有把「原生层」做成可替换——
> 那么在写测试时，你会被迫回头重构生产代码。

**判断一个架构的可测试性，不需要看测试代码，只要问一句**：

> **「我要替换掉最不可控的那部分，需要改多少生产代码？」**
> 答案是「零」→ 设计合格；答案是「要抽接口、要改签名」→ 设计不合格。

> ✅ 可验证：新增一个假后端不需要改任何生产代码
> ✅ 缩空间：确定 L2 的手段
> ✅ 不靠灵感：把这个可测试性问题当作设计审查项

### 低阶问题 3：L3（硬件相关）怎么处理？

**不要假装能测**。做法是**显式标记**：

```csharp
// 需要真实硬件的用例，在无硬件环境下应被"跳过"，而不是"通过"
```

并且要在两个方向上都不撒谎：

| 情况 | 正确行为 |
| --- | --- |
| 配置了适配器但加载失败 | **失败**（而不是跳过）——这是真的出错 |
| 没有配置适配器 | **显式跳过**，并说明原因 |

**这条的普适结构**：

> 「跳过」与「通过」必须在**报告里可见地区分**。
> 因为「静默通过」会掩盖「从未运行」——这是最危险的测试状态。

> ✅ 可验证：无适配器时报告里出现 skip 条目
> ✅ 缩空间：确定 L3 的策略
> ✅ 不靠灵感：追问「这个用例真的跑了吗」

### 低阶问题 4：怎么跨适配器验证「行为一致」？

用**测试矩阵**：同一套断言，跑遍所有实现。

```csharp
public static partial class TestMatrix
{
    public static IEnumerable<object> Pairs() => SkipWhenEmpty(PairRows());

    internal static IEnumerable<object[]> PairRows()
    {
        foreach (var endpoint in TestCaseProvider.Provider.EndpointPairs)
            yield return [endpoint.epA, endpoint.epB, $"{endpoint.epA}->{endpoint.epB}", endpoint.isFd];
    }
}
```

于是「收发闭环」这一条断言，会以 **`TheoryData`** 的形式，为每一对端点各跑一遍：

```
virtual://alpha/0 -> virtual://alpha/1
pcan://PCAN_USBBUS1 -> pcan://PCAN_USBBUS2
socketcan://vcan0 -> socketcan://vcan1
kvaser://0 -> kvaser://1
...
```

**矩阵的四个维度**（对应四类承诺）：

| 矩阵 | 维度 | 验证的承诺 |
| --- | --- | --- |
| `TestMatrix` | 端点对 | 「收发闭环在所有适配器上都成立」 |
| `FilterMatrix` | 规则 × 帧 × 期望结果 | 「过滤语义一致」 |
| `PeriodicMatrix` | 周期 × 次数 × 偏差容忍 | 「周期发送次数与精度一致」 |
| `TransceiverMatrix` | 帧形态 × 收发器 | 「编解码一致」 |

**这是「一致性」从口号变成**可执行断言**的唯一方式。**

> ✅ 可验证：增删一个端点对，测试数量自动变化
> ✅ 缩空间：确定一致性验证机制
> ✅ 不靠灵感：把「承诺」翻译成「维度」

### 低阶问题 5：硬件专属的信息由谁提供？

矩阵需要一个输入：**「这个适配器的端点对是什么？它的波特率是多少？哪些过滤用例有意义？」**

**三种放置方式**：

| 放哪里 | 问题 |
| --- | --- |
| 写在测试工程里 | 测试工程要认识 7 家适配器 → 又要 `using` 全部厂商 → 违反第 5 章的依赖方向 |
| 写在配置文件中 | 每种适配器的结构不同，无法统一 schema |
| **由适配器自己提供** | ✅ 通过接口实现 |

于是定义一个接口，让每个适配器工程实现它：

```csharp
public interface ITestDataProvider
{
    // 端点对（用于收发闭环测试）
    IEnumerable<(string epA, string epB, bool isFd)> EndpointPairs { get; }

    // 过滤用例（filters.Count == 0 表示不适用）
    IEnumerable<(FilterMask[] filters, FilterFrame[] frames, int exceptResult)> MaskFilterCases { get; }

    // 周期发送用例
    IEnumerable<(CanFrame frame, TimeSpan period, int count)> PeriodicCountCases { get; }
    IEnumerable<(CanFrame frame, TimeSpan period, float deviation)> PeriodicPeriodCases { get; }

    // 该硬件的比特率
    (int aBit, int dBit)? BaudRate { get; }

    // 总线初始化钩子
    Action<IBusInitOptionsConfigurator>? TestBusInitFunc { get; }

    public record FilterMask(int AccCode, int AccMask, int Ide);
    public record FilterFrame(int Id, int Ide);
}
```

**收益（量化）**：

| | 测试工程集中维护 | 适配器各自提供 |
| --- | --- | --- |
| 测试工程的依赖 | 需引用 7 家 | **只依赖抽象** |
| 新增适配器要改哪 | 测试工程 + 适配器 | **只改适配器** |
| 硬件知识的归属 | 分散在测试里 | **与适配器同处一地** |

**这条的普适结构**：

> **把「实现专属的数据」放在实现旁边，而不是放在使用者旁边。**

**识别信号**：你的测试代码里出现了具体实现的名字。

> ✅ 可验证：新增适配器只加一个 `TestDataProvider.cs`
> ✅ 缩空间：确定测试数据的归属
> ✅ 不靠灵感：数一下「新增适配器要改几个工程」

### 低阶问题 6：怎么避免「假绿灯」？

看 `SkipWhenEmpty` 的实现，这是一个很值得学习的细节：

```csharp
internal static IEnumerable<object> SkipWhenEmpty(IEnumerable<object[]> rows)
{
    var any = false;
    foreach (var row in rows) { any = true; yield return row; }

    // ★ 无数据时，生成一条"跳过"用例，而不是返回空
    if (!any && TestCaseProvider.MissingAdapterSkipReason is { } reason)
        yield return new TheoryDataRow().WithSkip(reason);
}
```

**为什么不能直接返回空**：

> 在 xUnit 里，`Theory` 的数据为空 → **用例被静默地"通过"**（因为没有任何断言被执行）。
> 结果：CI 全绿，但**什么都没测**。

**更微妙的一点**：`MissingAdapterSkipReason` 只在「**完全是没配置**」时才被赋值。

```csharp
/// <summary>
/// Set only when CANKIT_TEST_ADAPTERS is unset.
/// A configured adapter that fails to load keeps this null so empty theory data stays a failure.
/// </summary>
public static string? MissingAdapterSkipReason { get; }
```

**这段注释解释了一个精细的区分**：

| 情况 | 行为 | 理由 |
| --- | --- | --- |
| 环境变量没设 → 没有适配器 | 跳过（并说明） | 这是「环境不具备」，不是错误 |
| 环境变量设了，但程序集加载失败 | **保持为空 → 用例失败** | 这是**真的出错了**，不能算跳过 |

> **这就是「拒绝假绿灯」的完整实现**：
> 区分「没配置所以没测」与「配置了但坏了」——前者跳过，后者失败。
> 如果两者都跳过，那么**真正的问题会被伪装成「环境没准备好」而永远不被发现**。

> ✅ 可验证：不设环境变量 → skip；设了但写错 → fail
> ✅ 缩空间：确定「假绿灯」的防御机制
> ✅ 不靠灵感：追问「这条用例到底跑没跑」

### 低阶问题 7：为什么测试宿主必须先预加载程序集？

这是第 5 章那个问题的**第二次出现**：

```csharp
static TestCaseProvider()
{
    Provider = new EmptyTestDataProvider();

    // 厂商适配器必须在 CanRegistry 的惰性单例构建之前加载，
    // 否则它们的端点在测试宿主里根本不会被注册。
    SafeLoad(new AssemblyName("CanKit.Adapter.Kvaser"));
    SafeLoad(new AssemblyName("CanKit.Adapter.PCAN"));
    SafeLoad(new AssemblyName("CanKit.Adapter.Vector"));
    SafeLoad(new AssemblyName("CanKit.Adapter.ControlCAN"));
    SafeLoad(new AssemblyName("CanKit.Adapter.ZLG"));
    // ...
}
```

**为什么这不重复劳动**：测试宿主是一个**普通应用**，它同样面临「程序集按需加载」的问题。

**但这里有一个重要的细节**：注释里说「加载这些程序集在每个平台都是无害的，因为原生驱动只在**真正打开端点**时才会被触碰」——这正是第 12 章「探测放在首次使用」带来的**红利**。

> **一个设计决策的正确性，会在意想不到的地方带来便利。**
> 如果第 12 章把探测放在静态构造里，那么这里的预加载就会在 Linux CI 上直接崩溃。

> ✅ 可验证：在 Linux 上预加载全部适配器程序集不会崩溃
> ✅ 缩空间：确认「预加载清单」机制在测试宿主同样适用
> ✅ 不靠灵感：识别「同一个问题的第二次出现」

## 13.4 信号表

| ① 信号（你看到的） | ② 调用什么 | ③ 为什么是它（连接） | ④ 不奏效时怎么降阶 |
| --- | --- | --- | --- |
| CI 上没有硬件，核心逻辑无法验证 | **按「与硬件的距离」分三层** | 不同层需要完全不同的手段；混在一起谈就会卡住 | 若某层确实无法替代 → 显式标记为「需硬件」，绝不伪装 |
| 「换适配器行为不一致」的承诺无法验证 | **测试矩阵**（同一断言 × N 个实现） | 一致性必须变成**可执行断言**，否则只是口号 | 若维度太多 → 抽最关键的两三个维度 |
| 测试工程被迫引用全部厂商 | **测试数据由实现方提供** | 实现专属的数据应放在实现旁边 | 若接口太重 → 先用可选接口，逐步补齐 |
| 新增适配器要改测试工程 | 同上 | 数一下「新增要改几个工程」，目标是最小 | 若必须改 → 用约定 + 反射降低耦合 |
| CI 全绿但什么都没测 | **无数据时生成显式 skip** | 空 Theory 数据会被静默判为「通过」 | 若框架不支持 skip → 生成一条必然失败的用例 |
| 配置了适配器但加载失败 | **失败，而不是跳过** | 「没配置」与「配置了但坏了」是两回事 | 若无法区分 → 至少把原因写入报告 |
| 测试里又要重复「预加载程序集」 | **识别为第 5 章同一问题的第二次出现** | 同一个根因会在多处显形；复用同一解法 | 若宿主环境不同 → 提供统一的 `Preload()` 帮助方法 |
| 一个修复上线后又复发 | **为每个修复补一条回归** | CHANGELOG 的每条 Fixed 都应有一条对应测试 | 若难以构造复现 → 至少记录「已知无法自动回归」 |

## 13.5 回到源码：每个小问的落点

```csharp
// 低阶 1：L1 纯逻辑测试（帧、DLC、过滤器）
[Theory]
[InlineData(9, 12)] [InlineData(10, 16)] [InlineData(13, 32)]
public void Dlc_Maps_Fd_Lengths(byte dlc, int len)
{
    Assert.Equal(len, CanFrame.DlcToLen(dlc));
    Assert.Equal(dlc, CanFrame.LenToDlc(len));
}

[Fact]
public void Mask_Filter_Matches()
{
    var rule = new MiniFilterRule(MiniFilterKind.Mask, A: 0x123, B: 0x7FF);
    Assert.True(rule.Match(MiniFrame.Classic(0x123, new byte[] { 1 })));
    Assert.False(rule.Match(MiniFrame.Classic(0x124, new byte[] { 1 })));
}

// 低阶 3 + 6：拒绝假绿灯
internal static IEnumerable<object> SkipWhenEmpty(IEnumerable<object[]> rows)
{
    var any = false;
    foreach (var row in rows) { any = true; yield return row; }

    if (!any && TestCaseProvider.MissingAdapterSkipReason is { } reason)
        yield return new TheoryDataRow().WithSkip(reason);
}

// 低阶 6：只在"真的没配置"时才允许跳过
/// <summary>
/// Set only when CANKIT_TEST_ADAPTERS is unset.
/// A configured adapter that fails to load keeps this null so empty theory data stays a failure.
/// </summary>
public static string? MissingAdapterSkipReason { get; }

// 低阶 4：矩阵入口
public static IEnumerable<object> Pairs() => SkipWhenEmpty(PairRows());

// 低阶 5：硬件数据由适配器提供
public class TestCaseProvider : IDisposable
{
    static TestCaseProvider()
    {
        Provider = new EmptyTestDataProvider();

        // 低阶 7：必须在 CanRegistry 惰性单例构建前加载程序集
        SafeLoad(new AssemblyName("CanKit.Adapter.Kvaser"));
        SafeLoad(new AssemblyName("CanKit.Adapter.PCAN"));
        SafeLoad(new AssemblyName("CanKit.Adapter.Vector"));
        SafeLoad(new AssemblyName("CanKit.Adapter.ControlCAN"));
        SafeLoad(new AssemblyName("CanKit.Adapter.ZLG"));

        var env = Environment.GetEnvironmentVariable("CANKIT_TEST_ADAPTERS");
        if (env is null)
        {
            MissingAdapterSkipReason = "No test adapter configured (CANKIT_TEST_ADAPTERS).";
            return;                                    // ← 只有这种情况才允许 skip
        }

        if (SafeLoad(new AssemblyName(env)))
        {
            var type = Type.GetType($"{env}.Tests.TestDataProvider, {env}", true, true);
            Provider = (ITestDataProvider)Activator.CreateInstance(type!, [])!;
        }
    }
}
```

## 13.6 结构提取：这一步可迁移到哪里

### 模式 42：按「与不可控部分的距离」分层测试

```
要测试一个依赖外部世界的系统：
  先分层，而不是先写测试：
    L1 纯逻辑      → 单元测试（无 IO）
    L2 需要替身    → 用可替换边界（内存实现 / 编译期替换）
    L3 必须真实环境 → 显式标记，且区分"跳过"与"通过"
```

**判据**：在写第一行测试前，先回答「这个用例属于哪一层」。

### 模式 43：把承诺翻译成测试维度

```
你对外承诺「行为一致 / 兼容 / 可互换」：
  找出承诺里的「N 个实现」与「M 项行为」；
  用矩阵（Theory × 数据行）把每一个组合都跑一遍。
  承诺越具体，维度越容易找。
```

### 模式 44：实现专属的数据放在实现旁边

```
你的测试/工具需要「每种实现特有的数据」：
  不要把它集中写在使用者那里——使用者会因此依赖全部实现。
  改为：定义接口，让每个实现自己提供。
```

### 模式 45：把「跳过」与「通过」严格区分

```
一个用例可能没跑（环境不具备）：
  ① 绝不能让「没跑」显示成「通过」——空数据集的 Theory 最容易踩这个坑
  ② 同时区分「没配置」与「配置了但坏了」：
       没配置 → skip
       坏了   → fail
```

**为什么重要**：把「坏了」伪装成「跳过」，等于给 CI 装了一个永久绿灯。

## 13.7 迁移练习

**练习 1（分层盘点）**：把你项目里的测试按 L1/L2/L3 分类。

| 层 | 用例数 | 占比 |
| --- | --- | --- |
| L1 | | |
| L2 | | |
| L3 | | |

> 如果 L2 占比很低，说明你的可测试性建设不足——而不是「不值得测」。

**练习 2（可测试性审查）**：对你的核心模块问那一句：

> **「我要替换掉最不可控的那部分，需要改多少生产代码？」**

**练习 3（矩阵）**：找出你的一个「多实现 × 多行为」承诺，把它写成一个矩阵的维度表。

**练习 4（假绿灯排查）**：检查你的测试里是否存在「数据集为空就静默通过」的可能。特别是 `[Theory]` + 动态数据。

**练习 5（回归覆盖）**：拿出你的 CHANGELOG（或提交记录），检查每条「修复」是否有对应测试。

## 本章小结

- 测试的第一问不是「怎么写测试」，而是「**按与硬件的距离分层**」。
- 三层的策略不同：L1 单元测试、L2 边界替身、L3 显式标记。
- **可测试性是设计出来的**：判据是「替换不可控部分需要改多少生产代码」。
- **测试矩阵**是「一致性承诺」转化为「可执行断言」的唯一方式。
- **硬件专属数据应放在适配器旁边**（`ITestDataProvider`），否则测试工程会反向依赖全部实现。
- **拒绝假绿灯**：空数据集的 `Theory` 会被静默判为通过——必须生成显式 skip。
- 严格区分「没配置」（跳过）与「配置了但坏了」（失败）。
- 第 5 章的「程序集预加载」问题在这里**第二次出现**——同一根因会在多处显形。
- 第 12 章「探测放在首次使用」的设计，让测试宿主能安全预加载全部适配器——**好设计的红利会出现在意想不到的地方**。

## 延伸阅读

- 十个案例到此结束。把它们沉淀成清单：[第 14 章 模式库](14-pattern-library.md)。
- 想看这道题的完整代码：第一版《CanKit 深入解析》第 25 章。

---

[← 上一章：题九 · 原生互操作总在位数上翻车](12-forced-native.md) | [返回目录](README.md) | [下一章：模式库 →](14-pattern-library.md)



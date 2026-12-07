# 第 25 章 测试与质量保障

> 一个多厂商、多平台、多协议的库，如何保证质量？CanKit 的答案是：**Fake 后端 + 测试矩阵 + 外部适配器注入**。

## 25.1 测试策略概览

CanKit 的测试有四个层次：

```
① 单元测试        纯逻辑（帧模型、位时序、过滤器、注册表并发）
② 矩阵测试        跨适配器的一致性（收发、过滤、周期、收发器）
③ 集成测试        真实/Fake 后端上的端到端链路
④ CI 工作流       按适配器分列的持续集成
```

`tests/CanKit.Tests` 是主测试工程，目录结构清晰地对应这几层：

```
tests/CanKit.Tests/
├── TestCaseProvider.cs        # 测试环境与适配器注入
├── VendorAdapterPreload.cs    # 预加载厂商适配器
├── Matrix/                    # 测试矩阵
│   ├── TestMatrix.cs
│   ├── FilterMatrix.cs
│   ├── PeriodicMatrix.cs
│   └── TransceiverMatrix.cs
├── TestCases/                 # 具体测试用例
└── Utils/                     # EmptyTestDataProvider / TestHelpers
```

## 25.2 核心武器：Fake 后端

第 23 章讲过，每个适配器都有 `#if FAKE` 的 Fake 原生实现。测试时，Fake 后端让「发送 → 硬件 → 接收」的闭环在**进程内**完成，因此可以：

- 在没有真实硬件的 CI 上运行；
- 复现特定时序/错误场景；
- 快速迭代，不必插拔设备。

## 25.3 测试矩阵：跨适配器一致性

「矩阵」是 CanKit 测试的核心概念——**同一套断言，跑遍所有适配器**。

### 25.3.1 TestMatrix

```csharp
public static partial class TestMatrix
{
    internal static IEnumerable<object> SkipWhenEmpty(IEnumerable<object[]> rows)
    {
        var any = false;
        foreach (var row in rows) { any = true; yield return row; }
        // 无数据时生成一条「跳过」用例，而不是静默通过
        if (!any && TestCaseProvider.MissingAdapterSkipReason is { } reason)
            yield return new TheoryDataRow().WithSkip(reason);
    }

    public static IEnumerable<object> Pairs() => SkipWhenEmpty(PairRows());

    internal static IEnumerable<object[]> PairRows()
    {
        foreach (var endpoint in TestCaseProvider.Provider.EndpointPairs)
            yield return [endpoint.epA, endpoint.epB, $"{endpoint.epA}->{endpoint.epB}", endpoint.isFd];
    }
}
```

它把「端点对（epA → epB）」作为 xUnit 的 `TheoryData`，于是每条收发用例都会在所有端点对上执行。`SkipWhenEmpty` 的处理也很讲究：**没有适配器时生成一条显式的「跳过」用例**，而不是让整个测试「静默通过」——这让 CI 上的「假绿灯」无处遁形。

### 25.3.2 其他矩阵

| 矩阵 | 维度 |
| --- | --- |
| `TestMatrix` | 端点对（收发闭环） |
| `FilterMatrix` | 掩码/范围过滤用例（规则 × 帧 × 期望结果） |
| `PeriodicMatrix` | 周期发送（周期 × 次数 × 偏差容忍） |
| `TransceiverMatrix` | 收发器（经典/FD × 各种帧形态） |

## 25.4 ITestDataProvider：适配器提供测试数据

每个适配器工程内都实现了 `ITestDataProvider`（例如 `Pcan/Tests/TestDataProvider.cs`），向测试框架提供**该硬件专属**的测试数据：

```csharp
public interface ITestDataProvider
{
    // 端点对（用于收发闭环测试）
    IEnumerable<(string epA, string epB, bool isFd)> EndpointPairs { get; }

    // 过滤用例：filters.Count == 0 表示忽略
    IEnumerable<(FilterMask[] filters, FilterFrame[] frames, int exceptResult)> MaskFilterCases { get; }

    // 周期发送用例
    IEnumerable<(CanFrame frame, TimeSpan period, int count)> PeriodicCountCases { get; }
    IEnumerable<(CanFrame frame, TimeSpan period, float deviation)> PeriodicPeriodCases { get; }

    // 该硬件的比特率
    (int aBit, int dBit)? BaudRate { get; }

    // 总线初始化钩子
    Action<IBusInitOptionsConfigurator>? TestBusInitFunc { get; }

    // 辅助记录类型
    public record FilterRange(int Min, int Max, int Ide);
    public record FilterFrame(int Id, int Ide);
    public record FilterMask(int AccCode, int AccMask, int Ide);
}
```

这样设计的好处：**测试逻辑在核心测试工程，硬件细节在适配器工程**。核心不必知道 PCAN 支持哪些 ID，只需问 Provider。

## 25.5 TestCaseProvider：适配器注入

测试运行前需要一个「当前测哪个适配器」的开关。CanKit 用环境变量 `CANKIT_TEST_ADAPTERS` 指定：

```csharp
public class TestCaseProvider : IDisposable
{
    static TestCaseProvider()
    {
        Provider = new EmptyTestDataProvider();

        // 必须先加载厂商适配器，否则 CanRegistry 惰性单例构建时扫不到它们的端点
        SafeLoad(new AssemblyName("CanKit.Adapter.Kvaser"));
        SafeLoad(new AssemblyName("CanKit.Adapter.PCAN"));
        SafeLoad(new AssemblyName("CanKit.Adapter.Vector"));
        SafeLoad(new AssemblyName("CanKit.Adapter.ControlCAN"));
        SafeLoad(new AssemblyName("CanKit.Adapter.ZLG"));

        var env = Environment.GetEnvironmentVariable("CANKIT_TEST_ADAPTERS");
        if (env is null)
        {
            MissingAdapterSkipReason = "No test adapter configured (CANKIT_TEST_ADAPTERS).";
            return;
        }

        if (SafeLoad(new AssemblyName(env)))
        {
            var type = Type.GetType($"{env}.Tests.TestDataProvider, {env}", true, true);
            Provider = (ITestDataProvider)Activator.CreateInstance(type!, [])!;
            AbitRate = Provider.BaudRate?.aBit ?? 1_000_000;
            DbitRate = Provider.BaudRate?.dBit ?? 8_000_000;
        }
    }
}
```

运行方式示例：

```bash
# Windows 下选择被测适配器
set CANKIT_TEST_ADAPTERS=CanKit.Adapter.PCAN
dotnet test tests/CanKit.Tests
```

> 注释里特别提醒：*Vendor adapters must be loaded before CanRegistry's lazy singleton builds, otherwise their endpoints are never registered in this test host.* —— 这与第 6 章的「程序集预加载」是完全相同的问题。

## 25.6 具体测试用例

`TestCases/` 下的用例按主题组织，覆盖了容易被忽视的边界：

| 用例 | 关注点 |
| --- | --- |
| `CanFrameTests` | 帧创建、DLC 转换、标志位 |
| `FilterTests` | 掩码/范围过滤与软件回退 |
| `PeriodicTests` | 周期发送次数与周期偏差 |
| `TransceiverTests` | 收发器编解码 |
| `DiagnosticsTests` | 异常策略与事件分发 |
| `CanRegistryConcurrencyTests` | 注册/解析/枚举的并发安全 |
| `CanBusBackgroundExceptionOccurredTests` | 后台异常事件与异步传播 |
| `AdapterPlatformGuardTests` | 平台守卫（不支持的平台应早失败） |
| `NativeLibraryLoadTests` | 原生库加载失败的错误包装 |
| `SocketCanNativeAbiTests` | SocketCAN 原生 ABI 布局 |
| `SocketCanCapabilityTests` | 能力回退到静态声明 |
| `SocketCanTransmitRegressionTests` | 发送回归 |
| `SocketCanBcmOwnershipTests` | BCM 周期发送的内存/资源所有权 |
| `ZlgFakeNativeReceiveTests` | ZLG Fake 接收（含无限等待） |

注意其中大量是**回归测试**：每个 CHANGELOG 的 "Fixed" 条目，背后几乎都有一条对应的测试。

## 25.7 CI 工作流

`.github/workflows/` 下按适配器分列了 CI 工作流（从 README 的徽章可见）：

- `vector-ci.yml`
- `kvaser-ci.yml`
- `pcan-ci.yml`
- `socketcan-ci.yml`
- `controlcan-ci.yml`
- `zlg-ci.yml`
- `virtual-ci.yml`

这种「**按适配器分列**」的设计让每个厂商的 CI 可以独立运行、独立失败——某个厂商 SDK 的临时问题不会拖垮整条流水线。`eng/` 目录还包含 `package-smoke`（包冒烟测试）与 `release-notes`（发布说明）。

## 25.8 质量文化

从这些测试设计中，可以提炼出 CanKit 的质量理念：

1. **无硬件也可测**：Fake 后端让 CI 不依赖物理设备；
2. **一致性优先**：测试矩阵保证「换适配器不换行为」；
3. **拒绝假绿灯**：无适配器时显式 Skip，而非静默 Pass；
4. **回归驱动**：每个修复都配回归测试；
5. **并发与生命周期被重点覆盖**：注册表并发、BCM 所有权、后台异常传播都有专门用例。

## 本章小结

- 测试分四层：单元、矩阵、集成、CI。
- Fake 后端让无硬件测试成为可能。
- 测试矩阵用「端点对 / 过滤 / 周期 / 收发器」等维度跑遍所有适配器。
- `ITestDataProvider` 把硬件细节下沉到适配器工程。
- `CANKIT_TEST_ADAPTERS` 选择被测适配器；无适配器时显式 Skip。
- CI 按适配器分列，回归测试覆盖每个修复项。

## 延伸阅读

- [第 23 章 原生互操作与 Fake 后端](23-native-interop.md)
- [第 6 章 注册表与自动发现](06-registry.md) —— 程序集预加载问题。
- 源码：`tests/CanKit.Tests/`。

---

[← 上一章：性能与内存优化](24-performance-memory.md) | [返回目录](README.md) | [下一章：实战案例巡礼 →](26-practice-cases.md)


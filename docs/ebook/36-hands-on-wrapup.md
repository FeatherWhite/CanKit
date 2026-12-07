# 第 36 章 收官：接入真实硬件与验收

> **目标**：把 MiniCan 从「内存环回」升级为可对接真实 SDK 的框架，并完成全量验收。
> **验收**：原生绑定模板可套用；Fake 后端可测；Demo 与测试全绿；能说清 MiniCan 与 CanKit 的映射。

## 36.1 接入真实硬件的五步

第 13、23 章讲过 CanKit 适配器的做法。对应到 MiniCan，接入一个新硬件只需五步：

```
① 原生绑定     Native/MySdkNative.cs      声明 [DllImport] 与结构体
② 平台守卫     MySdkPlatformGuard.cs      校验 OS + 探测 DLL 是否可加载
③ 收发器       MySdkClassicTransceiver.cs 帧 <-> 厂商报文
④ 适配器       MySdkAdapter.cs            IMiniAdapter（Open/Prepare）
⑤ Fake 后端    Native/MySdkNative.Fake.cs #if FAKE 的无硬件实现
```

**最省力的起点是复制 `MiniCan.Adapter.Memory` 工程**，然后：

1. 把 `MemoryHub` 换成真正的设备句柄管理（多通道共享设备时用引用计数，见第 18 章 Vector）；
2. 把 `MemoryTransceiver` 的「交给 Hub」换成「写原生 API」；
3. 把 `MemoryBus` 的「推送式投递」改成「后台泵主动读」（M6 已给出模板）。

## 36.2 原生绑定模板

以一个假想的 C SDK 为例，展示 P/Invoke 的关键写法（第 23 章）：

```csharp
using System.Runtime.InteropServices;

namespace MiniCan.Adapter.MySdk.Native;

/// <summary>厂商报文结构：N 字节 ID + 标志 + 长度 + 定长数据区。</summary>
[StructLayout(LayoutKind.Sequential)]
internal unsafe struct MySdkMsg
{
    public uint Id;
    public byte Flags;              // 位标志：1=ext, 2=rtr, 4=brs, 8=esi
    public byte Len;                // 载荷长度
    public fixed byte Data[64];     // CAN FD 最大 64
}

internal static class MySdkNative
{
    private const string Dll = "mysdk";

    [DllImport(Dll, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int my_open(int channel, uint bitrate, uint dataBitrate, int mode);

    [DllImport(Dll, CallingConvention = CallingConvention.Cdecl)]
    internal static extern int my_close(int handle);

    [DllImport(Dll, CallingConvention = CallingConvention.Cdecl)]
    internal static extern unsafe int my_write(int handle, MySdkMsg* msg);

    /// <summary>注意 [Out]：原生填充的数组需要回写到托管内存。</summary>
    [DllImport(Dll, CallingConvention = CallingConvention.Cdecl)]
    internal static extern unsafe int my_read(int handle, [Out] MySdkMsg* buffer, int count, int timeoutMs);

    internal const int OK = 0;
    internal const int BUFFER_FULL = 5;
    internal const int EMPTY = 6;
}
```

### 36.2.1 收发器实现（对照四步法）

```csharp
public sealed unsafe class MySdkTransceiver : IMiniTransceiver
{
    public int Transmit(IMiniBus bus, MiniFrame frame)
    {
        var handle = ((MySdkBus)bus).Handle;
        var msg = stackalloc MySdkMsg[1];                 // ① 栈上分配，零 GC

        // ② 帧 → 厂商字段
        msg->Id = (uint)frame.ID;
        msg->Flags = (byte)((frame.IsExtended ? 1 : 0) | (frame.IsRemote ? 2 : 0)
                          | (frame.BitRateSwitch ? 4 : 0));
        msg->Len = (byte)frame.Length;
        frame.Data.Span.CopyTo(new Span<byte>(msg->Data, frame.Length));   // ③ 写数据

        // ④ 原生调用 + 结果判定
        var st = MySdkNative.my_write(handle, msg);
        if (st == MySdkNative.OK) return 1;
        if (st == MySdkNative.BUFFER_FULL) return 0;      // 驱动满 → 交给上层重试
        MySdkErrors.Throw(st, "my_write");                // 其它错误 → 抛异常
        return 0;
    }

    public int Transmit(IMiniBus bus, IReadOnlyList<MiniFrame> frames)
    {
        int n = 0;
        foreach (var f in frames) n += Transmit(bus, f);
        return n;
    }

    public IEnumerable<MiniReceiveData> Receive(IMiniBus bus, int count, int timeOut)
    {
        var handle = ((MySdkBus)bus).Handle;
        var msgs = new MySdkMsg[Math.Max(1, Math.Min(count, 64))];

        int got;
        fixed (MySdkMsg* p = msgs)
            got = MySdkNative.my_read(handle, p, msgs.Length, timeOut);
        if (got <= 0) yield break;                        // 无数据 / 超时

        for (int i = 0; i < got; i++)
        {
            var m = msgs[i];
            var data = new byte[m.Len];
            for (int j = 0; j < m.Len; j++) data[j] = m.Data[j];

            var kind = m.Flags != 0 && m.Len > 8 ? MiniFrameKind.Fd : MiniFrameKind.Classic;
            var frame = new MiniFrame(/* 见下 */);
            yield return new MiniReceiveData(frame) { ReceiveTimestamp = TimeSpan.Zero };
        }
    }
}
```

> 注意：`MiniFrame` 的构造函数是私有的（M1 的设计）。给**适配器**留一个内部工厂更合适，这也是 CanKit 的做法——它提供了接受 `IMemoryOwner` 的 `CanFrame.Classic/Fd` 重载（第 5 章）。给 MiniCan 补一个：

```csharp
// MiniFrame 里新增（internal，仅供适配器使用）
internal static MiniFrame FromDevice(MiniFrameKind kind, int rawId, byte[] data, MiniFrameFlags flags)
    => new(kind, rawId, data, flags);
```

并把 `MiniCan.Abstractions` 的 `InternalsVisibleTo` 指向适配器，或直接把它标为 `public static`。

## 36.3 平台守卫与可诊断错误

原生库缺失/位数不符是最常见的入门障碍。写一个守卫，把「平台不支持」变成早失败、可读的异常（第 12、23 章）：

```csharp
using System.Runtime.InteropServices;

namespace MiniCan.Adapter.MySdk;

internal static class MySdkPlatformGuard
{
    private static bool _checked;

    public static void Ensure()
    {
        if (_checked) return;

        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            throw new MiniCanException(MiniErrorCode.ChannelInitializationFailed,
                "MySdk adapter requires Windows.");

        // 探头调用：触发原生库加载，把加载失败转成可读异常
        try
        {
            _ = MySdkNative.my_open(0, 0, 0, 0);
        }
        catch (DllNotFoundException)
        {
            throw new MiniCanException(MiniErrorCode.ChannelInitializationFailed,
                BuildMessage("mysdk.dll", "MySdk runtime"));
        }
        catch (BadImageFormatException)
        {
            throw new MiniCanException(MiniErrorCode.ChannelInitializationFailed,
                BuildMessage("mysdk.dll", "MySdk runtime") +
                (Environment.Is64BitProcess ? " (64-bit process)" : " (32-bit process)"));
        }

        _checked = true;
    }

    private static string BuildMessage(string lib, string runtime)
        => $"Native library '{lib}' could not be loaded. Install the {runtime} and ensure " +
           $"'{lib}' is on the DLL search path for this " +
           $"{(Environment.Is64BitProcess ? "64-bit" : "32-bit")} process.";
}
```

在 `MySdkAdapter.Open` 的第一行调用 `MySdkPlatformGuard.Ensure()` 即可。

> **CanKit 对照**：它把这段逻辑抽成了通用的 `NativeLibraryLoad.IsFailure/FormatMessage`（第 12 章），并对 `DllNotFoundException` / `BadImageFormatException` 统一包装为适配器专属的 `CanNativeCallException`。

## 36.4 Fake 后端：无硬件也能测

用 `#if FAKE` 提供同名同签名的假实现（第 23 章）。这样**收发器代码一行不改**就能在 CI 上跑：

```csharp
// Native/MySdkNative.Fake.cs
#if FAKE
using System.Runtime.InteropServices;

namespace MiniCan.Adapter.MySdk.Native;

internal static unsafe class MySdkNative
{
    private static readonly Dictionary<int, Queue<MySdkMsg>> _rx = new();

    internal static int my_open(int channel, uint bitrate, uint dataBitrate, int mode)
    {
        _rx[channel] = new Queue<MySdkMsg>();
        return channel + 1;                       // 假装返回句柄
    }

    internal static int my_close(int handle) => 0;

    internal static int my_write(int handle, MySdkMsg* msg)
    {
        // 回环：写进「另一个通道」的接收队列
        var target = (handle == 1) ? 0 : 1;
        var copy = *msg;
        _rx[target].Enqueue(copy);
        return 0;                                 // OK
    }

    internal static int my_read(int handle, [Out] MySdkMsg* buffer, int count, int timeoutMs)
    {
        if (!_rx.TryGetValue(handle, out var q) || q.Count == 0) return 0;
        int n = 0;
        while (n < count && q.Count > 0) buffer[n++] = q.Dequeue();
        return n;
    }
}
#endif
```

要点：

- **`#if FAKE`** 让生产构建里这段代码**根本不存在**（零开销），测试构建里无缝替换；
- Fake 与真实实现**必须保持签名一致**——这两份文件要一起改；
- 在 `.csproj` 里用条件编译开启：

```xml
<PropertyGroup Condition="'$(Configuration)'=='Fake'">
  <DefineConstants>$(DefineConstants);FAKE</DefineConstants>
</PropertyGroup>
```

> **CanKit 对照**：PCAN、Kvaser、ZLG、Vector、ControlCAN、SocketCAN 各有一份 `*.Fake.cs`；测试宿主用 `CANKIT_TEST_ADAPTERS` 选择被测适配器（第 25 章）。

## 36.5 改写适配器（把 Memory 换成 MySdk）

`MySdkAdapter` 与 `MemoryAdapter` 只有三处不同：

```csharp
[MiniRegistryEntry("mysdk", Order = 100)]
public sealed class MySdkAdapter : IMiniAdapter
{
    public string Scheme => "mysdk";
    public IReadOnlyList<string> Alias => Array.Empty<string>();
    public IReadOnlyList<IMiniModelProvider> Providers => new IMiniModelProvider[] { new MySdkProvider() };

    public IMiniBus Open(MiniEndpoint ep, Action<IMiniBusInitConfigurator>? configure)
    {
        MySdkPlatformGuard.Ensure();                        // ← 差异 1：平台守卫
        var ctx = Prepare(ep, configure);

        var options = (MiniBusOptions)ctx.BusOptions;
        var handle = MySdkNative.my_open(options.ChannelIndex,
            options.BitRate, options.DataBitRate, (int)options.WorkMode);

        if (handle <= 0)
            throw new MiniCanException(MiniErrorCode.ChannelInitializationFailed,
                $"my_open failed for channel {options.ChannelIndex}.");

        return new MySdkBus(handle, options, new MySdkTransceiver());   // ← 差异 2：持有原生句柄
    }

    public PreparedContext Prepare(MiniEndpoint ep, Action<IMiniBusInitConfigurator>? configure)
    {
        // 与 MemoryAdapter 相同：解析 path/query、填配置器、执行 configure
        var provider = new MySdkProvider();
        var (options, cfg) = provider.CreateChannelOptions();
        cfg.ChannelIndex(ep.TryGet("ch", out var s) && int.TryParse(s, out var c) ? c : 0);
        configure?.Invoke(cfg);
        return new PreparedContext
        {
            Provider = provider, BusOptions = options, BusConfigurator = cfg,
            AllOptions = new List<MiniBusOptions> { options },
        };
    }
}
```

`MySdkBus` = `MemoryBus` 去掉 `MemoryHub`，加上：

1. **原生句柄** `Handle`；
2. **后台接收泵**（M6 的 `StartPump`，调用 `transceiver.Receive`）；
3. `Dispose` 时 `my_close(handle)` + 停止泵。

**差异 3** 就是「谁负责读设备」：Memory 靠发送方线程推送，MySdk 靠后台泵拉取。

## 36.6 全量验收

### 36.6.1 跑一遍示例程序

新建 `samples/MiniCan.Demo/Program.cs`：

```csharp
using MiniCan.Abstractions;
using MiniCan.Core;

// 1) 打开同一会话的两个通道
using var a = MiniBus.Open("mini://demo/ch0", cfg => cfg.BitRate(500_000));
using var b = MiniBus.Open("mini://demo/ch1", cfg => cfg
    .AsyncBuffer(1024)
    .Filter(new MiniFilterRule(MiniFilterKind.Range, 0x100, 0x1FF)));

// 2) 推模式
b.FrameObserved += (_, e) => Console.WriteLine($"EVT 0x{e.Frame.ID:X} len={e.Frame.Length}");

// 3) 周期发送 5 帧
using var tx = a.TransmitPeriodic(
    MiniFrame.Classic(0x123, new byte[] { 0xAA, 0xBB }),
    TimeSpan.FromMilliseconds(20), repeat: 5);

var done = new TaskCompletionSource();
tx.Completed += (_, _) => done.TrySetResult();

// 4) 拉模式
var list = b.Receive(10, timeOut: 500);
Console.WriteLine($"POLL count={list.Count}");

await done.Task;
Console.WriteLine("done");
```

预期：

```
EVT 0x123 len=2
EVT 0x123 len=2
...
POLL count=5
done
```

### 36.6.2 跑一遍全部测试

```bash
dotnet test tests/MiniCan.Tests
```

应全部通过（含 M1 帧测试、M2 过滤器、M3 注册表、M4 端点、M5 适配器、M6 管道、M7 周期/过滤/诊断）。

## 36.7 回顾：MiniCan ↔ CanKit 对照

把七个里程碑的成果与 CanKit 对应起来：

| MiniCan 组件 | 里程碑 | CanKit 对应 | 本书章节 |
| --- | --- | --- | --- |
| `MiniFrame`（+ DLC 转换） | M1 | `CanFrame` / `CanFrameView` | 5 |
| `IMiniBus` / `IMiniTransceiver` | M2 | `ICanBus` / `ITransceiver` | 4 |
| `MiniBusOptions` / 配置器 | M2 | `IBusOptions` / `IBusInitOptionsConfigurator` | 4、7 |
| `MiniCanException` + 错误码 | M2 | `CanKitException` + `CanKitErrorCode` | 12 |
| `[MiniRegistryEntry]` + `MiniRegistry` | M3 | `[CanRegistryEntry]` + `CanRegistry` | 6 |
| `MiniAdapterPreload` | M3 | `AdapterPreloadList` | 6 |
| `MiniEndpoint` / `MiniBus` | M4 | `CanEndpoint` / `CanBus` | 7 |
| `IMiniAdapter` / `IMiniModelProvider` | M3 | `ICanRegister*` / `ICanModelProvider` | 8 |
| `MemoryBus` / `MemoryHub` | M5 | `VirtualBus` / `VirtualBusHub` | 20 |
| `FramePipe<T>` | M6 | `AsyncFramePipe<T>` | 9 |
| `PeriodicTx` | M7 | `SoftwarePeriodicTx` | 10 |
| `FilterCompiler` | M7 | `IFilterRule.Build` + 软件回退 | 4、13 |
| `MiniExceptionPolicy/Dispatcher` | M7 | `CanExceptionPolicy` / `CanBusExceptionDispatcher` | 12 |
| 平台守卫 / Fake 后端 | M8 | `NativeLibraryLoad` / `*.Fake.cs` | 12、23 |

### 36.7.1 你真正学到的五件事

1. **抽象边界怎么划**：什么进 API（使用者调用）、什么进适配器（厂商实现）；
2. **依赖怎么倒置**：注册表 + 特性 + 反射，让内核不认识任何具体适配器；
3. **热路径怎么保命**：值类型帧、非阻塞发布、有界缓冲；
4. **异步怎么收敛**：`Channel` + 取消令牌 + 异常脉冲；
5. **差异怎么表达**：能力标志、软件回退、行为矩阵——**不假装统一**。

## 36.8 下一步还能做什么

MiniCan 刻意留白的地方，正是你的练习清单：

| 挑战 | 提示 | 参考 |
| --- | --- | --- |
| 加端点枚举 `Enumerate()` | 适配器返回 `BusEndpointInfo` 列表 | 第 7 章 |
| 加 `IBufferAllocator` 池化载荷 | `ArrayPool<byte>` + `IMemoryOwner` | 第 24 章 |
| 加 `IOwnership` 生命周期绑定 | 门面里 `AttachOwner` | 第 7 章 |
| 加位时序求解 | 枚举 `Ntq`、整除校验、误差最小化 | 第 11 章 |
| 加错误帧 `ICanErrorInfo` | TEC/REC + 违规类型/位置 | 第 12 章 |
| 加 ISO-TP 传输层 | SF/FF/CF/FC + 状态机 | 第 21、22 章 |
| 加 `QueuedCanBus` 发送队列 | `Channel` + 指数回退 | 第 9 章 |
| 加测试矩阵 | 用 `ITestDataProvider` 跑遍适配器 | 第 25 章 |
| 多目标框架 | `netstandard2.0` + `net8.0` + `net10.0` | 第 2 章 |

## 36.9 写在最后

你现在手里有一个可运行的、麻雀虽小五脏俱全的多后端 CAN 通信库。更重要的是，你已经**亲手经历过 CanKit 的每一个关键决策**——为什么用 `readonly record struct`、为什么注册表要惰性单例、为什么发布不能阻塞、为什么周期发送要跳拍、为什么错误上报必须 try/catch 兜底。

再看 CanKit 的源码时，你看到的将不再是「一堆类和接口」，而是一连串**有理由的选择**。这就是本实战篇的目标。

> 「架构不是把系统画成框框图，而是在每一个分叉路口，都知道为什么选这一条。」

## 本章小结

- 接入真实硬件只需五步：原生绑定、平台守卫、收发器、适配器、Fake 后端。
- P/Invoke 的关键是结构体布局、`fixed` 缓冲、`[Out]` 编组与「写满即停」。
- `#if FAKE` 让生产零开销、测试无硬件。
- 改写适配器时，Memory → MySdk 的差异只在三处：平台守卫、原生句柄、谁负责读设备。
- MiniCan 与 CanKit 逐组件对应，留白处即是进阶练习。

## 延伸阅读

- [第 13 章 适配器共性模式](13-adapter-patterns.md)、[第 23 章 原生互操作与 Fake 后端](23-native-interop.md)、[第 27 章 编写自定义适配器](27-custom-adapter.md)。
- 回到 [第 3 章 整体架构与分层](03-architecture.md)，重读一遍分层图。

---

[← 上一章：里程碑 7 周期发送、过滤与诊断](35-hands-on-periodic-filter-diag.md) | [返回目录](README.md) | [附录 A Endpoint 参考手册 →](a-endpoint-reference.md)



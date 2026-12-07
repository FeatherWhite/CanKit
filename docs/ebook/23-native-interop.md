# 第 23 章 原生互操作与 Fake 后端

> CanKit 的每一个厂商适配器，本质都是「用 C# 把某个 C 语言 SDK 包起来」。本章讲清楚 P/Invoke 的细节，以及 CanKit 如何在**没有硬件**的环境下测试。

## 23.1 P/Invoke：与 C SDK 对话

CanKit 用 `[DllImport]` 声明厂商函数，用 `[StructLayout]` 描述厂商结构体。以 PCAN 的 `TpcanMsg` 为例：

```csharp
[StructLayout(LayoutKind.Sequential)]
public unsafe struct TpcanMsg
{
    public uint ID;
    [MarshalAs(UnmanagedType.U1)]
    public TPCANMessageType MSGTYPE;
    public byte LEN;
    public fixed byte DATA[16];      // 定长内联数组
}
```

三个关键点：

1. **`LayoutKind.Sequential`**：字段按声明顺序排布，与 C 结构体一致。
2. **`MarshalAs(UnmanagedType.U1)`**：把枚举按 1 字节编组（对应 C 的 `uint8`）。
3. **`fixed byte DATA[16]`**：C 风格的内联定长数组，位于结构体内部而非引用。

### 23.1.1 时间戳的位运算

PCAN 的时间戳由「毫秒 + 毫秒溢出计数 + 微秒」拼接，需要按位组合：

```csharp
public static TimeSpan ToTimeSpan(this TPCANTimestamp ts)
{
    ulong totalUs = ts.micros + 1000UL * ts.millis + 0x100000000UL * 1000UL * ts.millis_overflow;
    return TimeSpan.FromTicks((long)totalUs * 10);
}
```

`0x100000000UL` 是 32 位毫秒计数的溢出步长。这类细节必须严格按 SDK 文档实现，否则时间戳会出现巨大偏差。

## 23.2 原生库名与位数解析

不同厂商对 32/64 位的处理方式不同：

- **PCAN**：统一叫 `PCANBasic.dll`（`PcanNativeLibraries.cs` 负责定位）；
- **Vector**：区分 `vxlapi.dll`（32 位）与 `vxlapi64.dll`（64 位），运行时按 `Environment.Is64BitProcess` 选择；
- **SocketCAN**：Linux 下是 `libc`、`libsocketcan`（`.so`）；
- **ZLG/ControlCAN**：`zlgcan.dll` / `ControlCAN.dll`。

> README 反复强调：**位数必须匹配进程**。这是原生互操作最常见的坑——本书附录 D 把它列为头号故障排查项。

## 23.3 原生库加载失败的诊断

当库缺失或位数不符时，`DllNotFoundException` / `BadImageFormatException` 会被包装成富含信息的 `CanNativeCallException`（第 12 章）：

```csharp
public static bool IsFailure(Exception exception)
{
    for (var current = exception; current != null; current = current.InnerException)
    {
        if (current is CanNativeCallException { ErrorCode: CanKitErrorCode.NativeLibraryNotFound })
            return false;                                   // 已包装，避免二次包装
        if (current is DllNotFoundException or BadImageFormatException)
            return true;
    }
    return false;
}
```

`FormatMessage` 会生成包含**库名、厂商运行时、进程位数、搜索路径提示**的完整消息。

## 23.4 Fake 后端：没有硬件也能跑

CanKit 为每个原生绑定提供了一份 **Fake 实现**，用 `#if FAKE` 条件编译切换。以 PCAN 为例：

```csharp
// FAKE PcanBasicNative for unit tests
#if FAKE
internal static class PcanBasicNative
{
    public static unsafe TPCANStatus CAN_Write(TPCANHandle channel, TpcanMsg* message)
    {
        var id = message->ID;
        var len = Math.Min(8, (int)message->LEN);
        var data = new byte[len];
        for (int i = 0; i < len; i++) data[i] = message->DATA[i];
        Api.Submit((PcanChannel)channel, id, message->MSGTYPE, data, isFd: false);
        return TPCANStatus.PCAN_ERROR_OK;
    }
    // CAN_WriteFD / CAN_Read / CAN_ReadFD ...
}
#endif
```

它的原理是：**Fake 类与真实类同名同签名**，但内部不调用 DLL，而是写入一个进程内的 `Api`（模拟后端）。这样：

- 收发器代码**完全不用改**，就能在测试中运行；
- 驱动层的「发送 → 接收」闭环被 `Api` 在内存中模拟（例如 PCAN 的收发会互相可见）；
- ZLG、Kvaser、SocketCAN、Vector、ControlCAN 也都各有一份 `*.Fake.cs`。

### 23.4.1 为什么用条件编译而不是接口

理论上可以用「接口 + 依赖注入」替换原生层，但那样会让**生产代码带上虚调用开销与额外抽象**。用 `#if FAKE` 的优势是：

- 生产构建里 Fake 代码**根本不存在**（零开销、零体积）；
- 收发器等业务代码保持**直接、静态、可内联**的调用；
- 测试构建里无缝切换。

这是一种「**编译期策略替换**」，代价是需要在两套实现间保持签名同步——CanKit 用测试来保证这一点（第 25 章）。

## 23.5 平台守卫

`*PlatformGuard.cs` 在打开前做两件事：

1. **OS 校验**：例如 SocketCAN 仅 Linux，PCAN 通常 Windows；
2. **原生库探测**：尝试加载，失败则抛 `CanNativeCallException(NativeLibraryNotFound)`。

它让「平台不支持」表现为一个**清晰、早失败**的异常，而不是运行到一半崩溃。

## 23.6 两个值得记住的编组陷阱

CHANGELOG 记录了 ControlCAN 上的两个真实陷阱（第 19 章）：

1. **`[Out]` 编组**：`VCI_Receive` 的接收数组必须以 `[Out]` 编组，否则原生填充不会复制回托管内存——你可能永远读到初始值。
2. **单次返回值 vs 累计值**：分批调用时，「本次调用的返回值」与「累计写入总数」必须分清，否则第二批会被误判为写满。

这类问题非常隐蔽，往往只有在真实硬件上跑大批量数据时才暴露。CanKit 把它们写入 CHANGELOG，是对后来者的宝贵提醒。

## 本章小结

- 适配器用 P/Invoke（`DllImport` / `StructLayout` / `fixed` / `MarshalAs`）对接厂商 C SDK。
- 位数匹配是原生互操作的首要约束；Vector 等按进程位数自动选库。
- 原生库缺失/位数错误被包装为信息丰富的 `CanNativeCallException`。
- 每个适配器都有 `#if FAKE` 的 Fake 后端，让无硬件测试成为可能，且生产构建零开销。
- 平台守卫把「不支持」变成早失败、可读的异常。
- 编组陷阱（`[Out]`、单次 vs 累计返回值）是实战中最容易踩坑的地方。

## 延伸阅读

- [第 12 章 错误处理与诊断](12-errors-diagnostics.md)
- [第 25 章 测试与质量保障](25-testing-quality.md) —— Fake 后端如何被测试使用。

---

[← 上一章：ISO-TP 实现剖析](22-isotp-internals.md) | [返回目录](README.md) | [下一章：性能与内存优化 →](24-performance-memory.md)

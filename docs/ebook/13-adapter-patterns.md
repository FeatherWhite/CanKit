# 第 13 章 适配器共性模式

> 7 个适配器的代码组织高度一致。掌握这一「模板」，你就能快速读懂任何一个适配器，也能照着写出新的。

## 13.1 适配器目录模板

以 PCAN 为例，一个典型适配器包含以下文件（其他适配器结构基本相同）：

```
CanKit.Adapter.PCAN/
├── Pcan.cs                    # 强类型快捷入口（Pcan.Open）
├── PcanFactory.cs             # ICanFactory 实现
├── PcanProvider.cs            # ICanModelProvider (+ ICanCapabilityProvider)
├── PcanEndpoint.cs            # Endpoint 解析/Open/Prepare/Enumerate
├── PcanBus.cs                 # ICanBus 实现（后台循环、事件、管道）
├── PcanPlatformGuard.cs       # 平台/原生库加载守卫
├── PcanNativeLibraries.cs     # 原生库名解析（x86/x64）
├── Options.cs                 # 选项 + 配置器
├── Registers/PcanCoreRegister.cs        # 注册声明
├── Transceivers/
│   ├── PcanClassicTransceiver.cs        # 经典帧收发
│   └── PcanFdTransceiver.cs             # FD 帧收发
├── Native/PcanNative.cs                 # P/Invoke 声明
├── Native/PcanNative.Fake.cs            # Fake 后端（测试）
├── Diagnostics/PcanErr.cs / PcanException.cs
├── Definitions/PcanDeviceType.cs
├── Utils/PcanUtils.cs / PcanPeriodicTx.cs
├── buildTransitive/*.props / ILLink.Descriptors.xml
└── README.md
```

其他适配器的差异只在于文件前缀（Kvaser/SocketCan/Zlg/Vector/ControlCan/Virtual）与是否需要额外的子目录（如 ZLG 有 7 个 `Providers/*`、SocketCAN 有 `Native/Libc.cs` + `LibSocketCan.cs`）。

## 13.2 「五位一体」的核心组件

每个适配器都要实现这五件「事」：

```
① 注册声明    [CanRegistryEntry] 标注的 ICanRegisterXxx 三合一
② Provider    描述 DeviceType、能力、默认选项、工厂
③ Factory     创建设备 / 总线 / 收发器
④ Transceiver 帧 ↔ 厂商报文
⑤ Bus         后台循环 + 事件 + 管道 + 过滤 + 诊断
```

外加三个「周边」：

```
⑥ Endpoint    静态 Open/Prepare/Enumerate + scheme 解析
⑦ Native      P/Invoke 绑定（+ Fake 后端）
⑧ Options     选项与初始化/运行时配置器
```

## 13.3 收发器的双轨设计

几乎每个适配器都有**两个收发器**：Classic 与 FD。它们在 `CreateTransceivers` 中按 `ProtocolMode` 分派：

```csharp
public ITransceiver CreateTransceivers(IDeviceRTOptionsConfigurator deviceOptions, IBusInitOptionsConfigurator busOptions)
    => busOptions.ProtocolMode switch
    {
        CanProtocolMode.Can20 => new PcanClassicTransceiver(),
        CanProtocolMode.CanFd  => new PcanFdTransceiver(),
        _ => throw new CanFeatureNotSupportedException(CanFeature.CanFd, CanFeature.CanClassic)
    };
```

Classic 收发器通常在实现里**硬校验帧类型**：

```csharp
if (item.FrameKind is not CanFrameType.Can20)
    throw new InvalidOperationException("PCAN classic transceiver requires CanClassicFrame.");
```

这看起来很「多余」，实际是**fail-fast**：一旦上层配置与帧类型不符，立刻报错而不是产生难以排查的通信异常。

## 13.4 收发器的通用骨架

所有收发器都实现同一组方法。以 PCAN Classic 的发送为例，可以概括出「四步法」：

```csharp
public unsafe int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, ReadOnlySpan<CanFrame> frames)
{
    var ch = (PcanBus)bus;                                  // ① 转回具体 Bus 类型，拿到原生句柄
    int sent = 0;
    var pMsg = stackalloc PcanBasicNative.TpcanMsg[1];      // ② 栈上分配厂商报文结构（零 GC）

    foreach (var item in frames)
    {
        // ③ 帧 → 厂商字段映射
        var type = TPCANMessageType.PCAN_MESSAGE_STANDARD;
        if (item.IsExtendedFrame) type |= TPCANMessageType.PCAN_MESSAGE_EXTENDED;
        if (item.IsRemoteFrame)   type |= TPCANMessageType.PCAN_MESSAGE_RTR;
        var dlc = (byte)Math.Min(8, item.Len);

        PcanStatus st;
        fixed (byte* ptr = item.Data.Span)                  // ④ 零拷贝写入 + 原生调用
        {
            Unsafe.CopyBlock(pMsg->DATA, ptr, dlc);
            pMsg->ID = (uint)item.ID;
            pMsg->MSGTYPE = type;
            pMsg->LEN = dlc;
            st = (PcanStatus)PcanBasicNative.CAN_Write((UInt16)ch.Handle, pMsg);
        }

        if (st == PcanStatus.OK) sent++;
        else if (st is PcanStatus.TransmitBufferFull or PcanStatus.TransmitQueueFull) break;  // 驱动满 → 停止
        else PcanUtils.ThrowIfError(st, "Write(Classic)", ...);   // 其他错误 → 抛异常
    }
    return sent;
}
```

关键模式：

1. **`bus` 参数转具体类型**：收发器需要原生句柄（`ch.Handle`）。
2. **`stackalloc` 厂商报文结构**：避免堆分配。
3. **`fixed` + `Unsafe.CopyBlock`**：把托管 `Span<byte>` 零拷贝写入原生结构。
4. **「写满即停」**：驱动缓冲满时不抛异常，而是 `break` 并返回已发送数——这让上层可以重试。

接收则相反，用 `yield return` 惰性产出：逐帧读、无数据即 `break`、错误码交给 `ThrowIfError`，并用 `bus.Options.BufferAllocator.Rent(...)` 从池租借载荷（第 5 章内存所有权的落地处）。

## 13.5 Endpoint 静态类的三段式

每家适配器的 Endpoint 类都提供三段式静态方法：

```csharp
internal static class PcanEndpoint
{
    public static PreparedBusContext Prepare(CanEndpoint ep, Action<IBusInitOptionsConfigurator>? configure) { ... }
    public static ICanBus Open(CanEndpoint ep, Action<IBusInitOptionsConfigurator>? configure) { ... }
    public static IEnumerable<BusEndpointInfo> Enumerate() { ... }
}
```

`Prepare` 负责「从 endpoint 提取参数 → 填配置器 → 打包 PreparedBusContext」；`Open` 在 Prepare 基础上真正打开；`Enumerate` 调厂商 SDK 找设备。

以 PCAN 的 `Prepare` 为例，它支持从 **path** 或 **query** 取通道名：

```csharp
public static PreparedBusContext Prepare(CanEndpoint ep, Action<IBusInitOptionsConfigurator>? configure)
{
    string ch = ep.Path;
    if (string.IsNullOrWhiteSpace(ch))
    {
        if (ep.TryGet("ch", out var v) || ep.TryGet("channel", out v) || ep.TryGet("bus", out v))
            ch = v!;                                  // 支持 ?ch= / ?channel= / ?bus=
    }
    var provider = CanRegistry.Registry.Resolve(PcanDeviceType.PCANBasic);
    var (devOpt, devCfg) = provider.GetDeviceOptions();
    var (chOpt, chCfg) = provider.GetChannelOptions();
    chCfg.UseChannelName(ch);
    configure?.Invoke(chCfg);
    return new PreparedBusContext(provider, devOpt, devCfg, chOpt, chCfg);
}
```

## 13.6 平台守卫

依赖原生库的适配器都有 `*PlatformGuard.cs`，在打开前校验平台并给出友好错误。它的职责是：

- 判断当前 OS 是否支持（如 SocketCAN 仅 Linux、PCAN/Kvaser/ZLG/Vector/ControlCAN 通常 Windows）；
- 尝试加载原生库，若失败则抛 `CanNativeCallException`（`NativeLibraryNotFound`）并附带可操作提示（第 12 章 `NativeLibraryLoad`）。

## 13.7 各适配器速览

| 适配器 | 平台 | 经典 | FD | 硬件过滤 | 硬件周期 | 备注 |
| --- | --- | :-: | :-: | --- | --- | --- |
| PCAN | Win | ✅ | 视硬件 | 范围 | 软件 | PCAN-Basic |
| Kvaser | Win/Linux | ✅ | 视硬件 | 掩码 | 对象缓冲 | canlib |
| SocketCAN | Linux | ✅ | ✅ | 掩码 | BCM | 内核原生 |
| ZLG | Win | ✅ | ✅ | 掩码/范围 | 内置循环 | 支持云设备 |
| Vector | Win | ✅ | ✅ | 掩码 | 软件 | vxlapi |
| ControlCAN | Win | ✅ | ❌ | 掩码 | 软件 | 广成/创芯/周立功 |
| Virtual | 全平台 | 模拟 | 模拟 | 软件 | 软件 | 无硬件测试 |

（详细差异见附录 C。）

## 本章小结

- 7 个适配器共享同一套目录模板与「五位一体」组件。
- 收发器分 Classic / FD 两轨，按 `ProtocolMode` 分派；发送走「转换→栈分配→fixed→原生调用」四步法。
- 接收用 `yield return` 惰性产出，载荷从 `IBufferAllocator` 租借。
- Endpoint 静态类提供 `Prepare/Open/Enumerate` 三段式。
- 平台守卫在打开前校验 OS 与原生库，抛出可操作的异常。

## 延伸阅读

- [第 8 章 SPI 扩展接口](08-spi-interfaces.md)
- [第 27 章 编写自定义适配器](27-custom-adapter.md)
- 各适配器章节：14–20。

---

[← 上一章：错误处理与诊断](12-errors-diagnostics.md) | [返回目录](README.md) | [下一章：PCAN 适配器 →](14-pcan.md)


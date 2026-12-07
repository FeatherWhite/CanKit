# 第 17 章 ZLG（周立功）适配器

> 周立功（ZLG）是国内广泛使用的 CAN 设备品牌，旗下 USBCAN/USBCANFD/PCIe 等系列通过 `zlgcan.dll` 提供统一 API。CanKit 的 ZLG 适配器覆盖面最广，还支持云设备。

## 17.1 概览

- **包**：`CanKit.Adapter.ZLG`，依赖 `CanKit.Core`。
- **平台**：Windows（安装 ZLG 驱动 / `zlgcan.dll`）。
- **scheme**：`zlg`。
- **特点**：支持经典 CAN 与 CAN FD、多种设备型号、**ZlgCloud 云设备**。

> 重要提示（来自 README）：**强烈建议将应用编译为 x86**。对部分老设备（如 USBCAN1/2），未编译为 x86 可能导致设备无法正常启动。

## 17.2 Endpoint 格式

```
zlg://USBCANFD-200U?index=0#ch1
zlg://ZCAN_USBCANFD_200U?index=0#ch1
zlg://ZLG.ZCAN_USBCANFD_200U?index=0#ch1
```

- **path**：设备型号（如 `USBCANFD-200U`）。
- **`index`**：设备索引（从 0 开始）。
- **`#chX`**：通道索引（如 `#ch0`、`#ch1`）。

设备型号的多种写法由 `ZlgProvider` 解析（支持省略前缀、带 `ZCAN_` / `ZLG.` 前缀等）。

## 17.3 快速上手

```csharp
using CanKit.Core;
using CanKit.Core.Definitions;

// 打开 USBCANFD-200U，设备索引 0，通道 1；CAN FD 500k/2M
using var bus = CanBus.Open(
    "zlg://USBCANFD-200U?index=0#ch1",
    cfg => cfg.Fd(500_000, 2_000_000));

var tx = CanFrame.Classic(0x123, new byte[] { 1, 2, 3 });
bus.Transmit(tx);

foreach (var rx in bus.Receive(1, 100))
{
    var f = rx.CanFrame;
    Console.WriteLine($"RX id=0x{f.ID:X}, dlc={f.Dlc}");
}
```

## 17.4 多 Provider 体系

ZLG 一族下设备型号众多，能力各异。为此适配器定义了**七个 Provider**，实现 `ICanModelProviderGroup`（第 8 章）：

```
Providers/
├── ZlgCanProvider.cs        # 通用/基类
├── USBCANProvider.cs        # USBCAN 系列
├── USBCANEProvider.cs       # USBCAN-E 系列
├── USBCANFDProvider.cs      # USBCANFD 系列
├── PCIECANFDProvider.cs     # PCIe CANFD 系列
├── CANDTUProvider.cs        # CANDTU 系列
└── ZlgCloudProvider.cs      # ZlgCloud 云设备
```

这体现了「同厂商多设备类型」时的标准做法：用一个 ProviderGroup 按 `DeviceType` 分派到具体 Provider。

## 17.5 ZlgCloud 云设备

ZLG 支持把远程设备接入云端。CanKit 提供连接与发现：

```csharp
ZlgServerInfo serverInfo = new()
{
    AuthServer = "cans.zlgcloud.com",
    AuthPort = 443,
    Mqtt = "cans.zlgcloud.com",
    MqttPort = 443
};
zcloud = ZlgCan.ConnectServer(serverInfo, UserName, Password);
```

连接后即可通过 `BusEndpointEntry.Enumerate("zlg")` 发现云设备。

CHANGELOG 记录了对云连接的修复：*ZLG cloud connection no longer recurses through its asynchronous entry point, cloud names use ANSI native marshalling, and bus initialization tolerates unsupported reset operations.*（云连接不再异步递归、云名用 ANSI 编组、总线初始化容忍不支持的复位操作。）

## 17.6 关键实现

### 17.6.1 设备复用器

`ZlgDeviceMultiplexer.cs` 管理同一物理设备上多通道的复用——多个 `ZlgCanBus` 指向同一 `ZlgCanDevice`，共享底层设备句柄。

### 17.6.2 三种收发器

ZLG 有 `ZlgCanClassicTransceiver`、`ZlgCanFdTransceiver` 与 `ZlgCanMergeTransceiver`（合并收发，处理某些型号的混合报文格式）。

### 17.6.3 硬件周期发送

ZLG 支持内置循环发送特性。`ZlgPeriodicTx.cs` 封装了硬件周期发送；CHANGELOG 记录了 *ControlCAN and ZLG periodic transmission return reserved auto-send indexes when construction fails*（构造失败时返回保留的自动发送索引）。

### 17.6.4 过滤与轮询间隔

ZLG 每通道通常只允许**一种规则类型**（掩码或范围）。范围过滤需软件回退。轮询间隔可调：

```csharp
cfg.Custom("PollingInterval", 10);   // 毫秒
```

### 17.6.5 自动探测硬件上限

CHANGELOG 的 `0.4.0`：*ZLG: Automatic detection of the hardware auto-send/throughput limit to prevent oversend scenarios.* 即自动探测硬件自动发送/吞吐上限，避免超发。

## 17.7 支持的设备（未完全测试）

- USBCAN-I/I+、USBCAN-I-MINI
- USBCAN-II/II+、MiniPCIeCAN-II
- PCI-9820、PCI-9820I
- PCI-5010-U、PCI-5020-U、USBCAN-E-U、USBCAN-2E-U、USBCAN-4E-U、USBCAN-8E-U
- USBCANDTU-100UR、CANDTU-200UR
- USBCANFD-100U/200U/400U/800U、USBCANFD-MINI
- PCIE-CANFD-100U/200U-EX/400U、M/2CANFD、MiniPCIeCANFD

## 17.8 特殊能力与限制

| 能力 | 支持情况 |
| --- | --- |
| 经典 CAN | ✅ |
| CAN FD | ✅ |
| 掩码过滤 | ✅ |
| 范围过滤 | 需软件回退 |
| 硬件周期 | ✅ |
| 云设备 | ✅ |
| 经典 CAN Echo（2.0 模式） | 已修复（0.5.5） |

## 本章小结

- ZLG 适配器覆盖面最广，支持多型号与云设备；建议编译为 x86。
- Endpoint 形如 `zlg://型号?index=0#ch1`，型号写法灵活。
- 用七个 Provider 覆盖全系设备型号。
- 支持硬件周期发送、掩码过滤；轮询间隔可通过 `Custom` 调整。

## 延伸阅读

- 源码：`src/adapters/CanKit.Adapter.ZLG/`。
- [第 8 章 SPI 扩展接口](08-spi-interfaces.md) —— ProviderGroup。

---

[← 上一章：SocketCAN 适配器](16-socketcan.md) | [返回目录](README.md) | [下一章：Vector 适配器 →](18-vector.md)

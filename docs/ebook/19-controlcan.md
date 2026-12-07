# 第 19 章 ControlCAN 适配器

> ControlCAN 是一套被多家国内厂商（广成 GCAN、创芯 CHX、周立功等）广泛采用的 C API。CanKit 的 ControlCAN 适配器通过 `ControlCAN.dll` 统一接入这些设备。

## 19.1 概览

- **包**：`CanKit.Adapter.ControlCAN`，依赖 `CanKit.Core`。
- **平台**：Windows（安装厂商提供的 `ControlCAN.dll`）。
- **scheme**：`controlcan`。
- **特点**：**仅支持经典 CAN**（不支持 CAN FD）。

> 位数提醒：进程位数需与 DLL 匹配（x86/x64）。部分老设备只提供 32 位库，若不确定，请以 x86 为目标。

## 19.2 Endpoint 格式

```
controlcan://USBCAN2?index=0#ch1
controlcan://VCI_USBCAN2?index=0#ch1
controlcan://?type=USBCAN2&index=0#ch1
```

- **`type`**：映射到 ControlCAN 的设备类型；省略时默认 `USBCAN2`。
- **`index`**：设备索引（从 0 开始）。
- **`#chX`**：通道索引（如 `#ch0`、`#ch1`）。

## 19.3 快速上手

```csharp
using CanKit.Core;
using CanKit.Core.Definitions;

// 以 500 kbps 打开 USBCAN2 设备索引 0 的通道 1
using var bus = CanBus.Open("controlcan://USBCAN2?index=0#ch1",
    cfg => cfg.Baud(500_000));

bus.Transmit(CanFrame.Classic(0x321, new byte[] { 0xAA, 0xBB }));

foreach (var rx in bus.Receive(1, 100))
{
    var f = rx.CanFrame;
    Console.WriteLine($"RX 0x{f.ID:X} dlc={f.Dlc}");
}
```

## 19.4 关键实现

### 19.4.1 设备复用器

`ControlCanDeviceMultiplexer.cs` 管理同一物理设备上多通道的复用，与 ZLG 的做法一致。

### 19.4.2 批量发送的边界修复

CHANGELOG 记录了一个典型的分批发送缺陷（`Unreleased`）：

> *ControlCAN batch `Transmit` compared the running write total to `BATCH_COUNT` (64), so a second full native batch aborted the rest of the payload (128 frames sent, remainder dropped). The short-write check now uses this `VCI_Transmit` call's return value.*

含义：ControlCAN 原生 API 单次最多发送 `BATCH_COUNT`（64）帧。旧实现错误地把「累计写入总数」与 64 比较，导致第二批（第 65 帧起）被误判为「写满」而中断。修复后改为**用本次 `VCI_Transmit` 的返回值**判断是否短写。这提醒我们：分批调用原生 API 时，「单次返回值」与「累计值」必须分清。

### 19.4.3 接收数组的编组

同一处 CHANGELOG 还修复了接收：*`VCI_Receive` marshals the receive array as `[Out]` so native fills copy back into managed memory.* —— 若不加 `[Out]`，P/Invoke 默认可能不复写数组，导致读到的永远是初始值。

### 19.4.4 掩码过滤与软件回退

ControlCAN 硬件过滤是**基于掩码**的。范围过滤需启用软件回退：

```csharp
using var bus = CanBus.Open("controlcan://USBCAN2?index=0#ch0", cfg =>
    cfg.SoftwareFeaturesFallBack(CanFeature.RangeFilter)
       .RangeFilter(0x100, 0x200));
```

### 19.4.5 错误计数与轮询

- `ErrorCounters()` 通过 `VCI_ReadErrInfo` 读取；可用性与准确性因设备/驱动而异。
- 轮询间隔可调：`cfg.Custom("PollingInterval", 10)`（毫秒）。

## 19.5 特殊能力与限制

| 能力 | 支持情况 |
| --- | --- |
| 经典 CAN | ✅ |
| CAN FD | ❌（不支持） |
| 掩码过滤 | ✅ |
| 范围过滤 | 需软件回退 |
| 错误计数 | 视设备（`VCI_ReadErrInfo`） |
| 总线利用率 | ❌ |
| 硬件周期 | 软件回退 |

## 本章小结

- ControlCAN 适配器覆盖广成/创芯/周立功等使用 ControlCAN API 的设备，**仅支持经典 CAN**。
- Endpoint 形如 `controlcan://USBCAN2?index=0#ch1`，`type` 默认 `USBCAN2`。
- 批量发送按 `BATCH_COUNT`（64）分批，且必须用「单次返回值」判断短写。
- 接收数组需以 `[Out]` 编组才能正确回写托管内存。
- 硬件过滤为掩码式，范围过滤需软件回退。

## 延伸阅读

- 源码：`src/adapters/CanKit.Adapter.ControlCAN/`。
- [第 23 章 原生互操作与 Fake 后端](23-native-interop.md) —— P/Invoke 编组细节。

---

[← 上一章：Vector 适配器](18-vector.md) | [返回目录](README.md) | [下一章：Virtual 虚拟适配器 →](20-virtual.md)

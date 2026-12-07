# 第 16 章 SocketCAN 适配器

> SocketCAN 是 Linux 内核提供的 CAN 子系统，把 CAN 设备抽象成网络接口（如 `can0`）。这是 Linux 上最「原生」、性能最好的方式。CanKit 的 SocketCAN 适配器直接操作内核 socket。

## 16.1 概览

- **包**：`CanKit.Adapter.SocketCAN`，依赖 `CanKit.Core`。
- **平台**：**仅 Linux**（`can`、`vcan`、`vxcan`）。
- **原生依赖**：`libc`（socket 系统调用）+ `libsocketcan`（netlink 配置）。
- **scheme**：`socketcan`。
- **DeviceType**：Linux/SocketCAN。

## 16.2 Endpoint 格式

```
socketcan://can0                        # 打开已配置的 can0
socketcan://vcan0                       # 虚拟 CAN 接口
socketcan://can0#netlink                # 启用基于 netlink 的接口配置
socketcan://can0?rcvbuf=1048576         # 设置接收缓冲区大小
```

- **`#netlink`**：启用 libsocketcan/netlink 配置（如设置比特率、启动接口）。
- **`?rcvbuf=<bytes>`**：通过 `setsockopt(SO_RCVBUF)` 调整内核接收缓冲。

## 16.3 环境准备

SocketCAN 需要先在内核层创建并配置接口：

```bash
# 创建虚拟 CAN 接口
sudo ip link add dev vcan0 type vcan
sudo ip link set vcan0 up

# 或配置真实 CAN 接口的比特率
sudo ip link set can0 type can bitrate 500000
sudo ip link set can0 up
```

若不使用 `#netlink`，CanKit 假设接口已由外部（如 `ip link`）配置好。

## 16.4 快速上手

```csharp
using CanKit.Core;
using CanKit.Core.Definitions;

using var bus = CanBus.Open("socketcan://can0", cfg =>
    cfg.TimingClassic(500_000)
       .EnableErrorInfo()
       .SetAsyncBufferCapacity(1024));

bus.FrameObserved += (s, rec) =>
    Console.WriteLine($"RX {rec.CanFrame.FrameKind} ID=0x{rec.CanFrame.ID:X}");

bus.Transmit(CanFrame.Classic(0x123, new byte[] { 1, 2, 3 }));
```

## 16.5 关键实现

### 16.5.1 文件描述符即原生句柄

SocketCAN 用 socket 文件描述符（fd）标识通道，因此适配器有：

- `Native/Libc.cs`：封装 `socket` / `bind` / `read` / `write` / `setsockopt` 等 libc 调用；
- `Native/LibSocketCan.cs`：封装 netlink 接口配置；
- `Definitions/FileDescriptorHandle.cs`：把 fd 包装成 `SafeHandle`。

`ICanBus.NativeHandle` 暴露的就是这个 fd。

### 16.5.2 BCM 硬件周期发送

SocketCAN 通过 **BCM（Broadcast Manager）** socket 实现硬件周期发送，对应文件 `Utils/BCMPeriodicTx.cs`。

CHANGELOG 的 `0.5.6` 记录了一次重要修复：

> *SocketCAN BCM periodic transmission now owns its frame memory, releases resources after failed setup, handles finite and infinite remaining counts reliably, and aligns update, query, and delete operations with Linux BCM behavior.*

要点：BCM 周期发送自己管理帧内存、失败时释放资源、可靠处理有限/无限次数，并使更新/查询/删除操作符合 Linux BCM 语义。

### 16.5.3 内核掩码过滤

SocketCAN 用 `can_raw` 过滤器（`struct can_filter { can_id, can_mask }`）实现**掩码过滤**：

```csharp
using var bus = CanBus.Open("socketcan://can0", cfg =>
    cfg.AccMask(0x123, 0x7FF, CanFilterIDType.Standard));
```

范围过滤需软件回退。

### 16.5.4 收发超时都受支持

相比 PCAN/Kvaser（只支持 RX 超时），SocketCAN 对 TX/RX 超时都有较好支持（用 `select`/`poll` 或 socket 超时选项实现）。附录 C 中标注：**SocketCAN 对 TX/RX 超时均支持，其余厂商通常只支持 RX 超时**。

## 16.6 特殊能力与限制

| 能力 | 支持情况 |
| --- | --- |
| 经典 CAN | ✅ |
| CAN FD | ✅ |
| 掩码过滤 | ✅（内核 `can_raw`） |
| 范围过滤 | 需软件回退 |
| 硬件周期 | ✅（BCM） |
| 收发超时 | ✅（TX/RX 都支持） |
| 错误帧 | ✅ |
| 回退能力 | 接口无控制器模式信息时退回静态能力 |

CHANGELOG 还记录了：*SocketCAN now falls back to static capabilities when an existing interface does not expose CAN controller mode information.* 即当已存在接口不暴露控制器模式信息时，退回静态能力声明，避免误报。

## 本章小结

- SocketCAN 适配器**仅支持 Linux**，直接操作内核 socket（fd 即原生句柄）。
- Endpoint 支持 `#netlink`（自动配置接口）与 `?rcvbuf=`（接收缓冲）。
- 用 BCM socket 实现硬件周期发送；内核 `can_raw` 提供掩码过滤。
- 是少数**同时支持 TX/RX 超时**的适配器。

## 延伸阅读

- [第 10 章 周期发送与高精度定时](10-periodic-timing.md) —— BCM。
- [附录 C 行为差异对照表](c-behavior-matrix.md)
- 源码：`src/adapters/CanKit.Adapter.SocketCAN/`。

---

[← 上一章：Kvaser 适配器](15-kvaser.md) | [返回目录](README.md) | [下一章：ZLG 适配器 →](17-zlg.md)

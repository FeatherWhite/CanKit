# 附录 C 行为差异对照表

> 「统一接口」不等于「完全一致的行为」。本附录如实汇总各适配器的差异——这是 CanKit 一贯强调的诚实态度。

## C.1 功能支持矩阵

| 能力 | PCAN | Kvaser | SocketCAN | ZLG | Vector | ControlCAN | Virtual |
| --- | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| 经典 CAN | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| CAN FD | 视硬件 | 视硬件 | ✅ | ✅ | ✅ | ❌ | 模拟 |
| 掩码过滤 | ❌* | ✅ | ✅ | ✅ | ✅ | ✅ | 软件 |
| 范围过滤 | ✅ | 需回退 | 需回退 | 需回退 | 需回退 | 需回退 | 软件 |
| 硬件周期发送 | 软件 | ✅ | ✅(BCM) | ✅ | 软件 | 软件 | 软件 |
| 错误帧 | ✅ | ✅ | ✅ | ✅ | ✅ | 视设备 | 注入 |
| 错误计数 | ✅ | ✅ | ✅ | ✅ | 需请求 | 视设备 | ✅ |
| 总线利用率 | ❌ | 需请求 | ✅ | ✅ | ❌ | ❌ | ✅ |
| 只听模式 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 回环（Echo） | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| TX 超时 | ❌ | ❌ | ✅ | ❌ | ❌ | ❌ | ✅ |

> *PCAN 主要提供范围过滤；掩码类需求可能需要软件回退。
> 「需回退」表示硬件不直接支持，可通过 `SoftwareFeaturesFallBack(...)` 启用软件实现。

## C.2 超时语义

README 明确指出：

> **超时语义：SocketCAN 对 TX/RX 超时均支持；其余均只支持 RX 超时。**

- `timeOut = -1`：无限等待
- `timeOut = 0`：不等待，立即返回
- `timeOut > 0`：毫秒

但**并非所有硬件都遵循**——PCAN/Kvaser 等对发送超时通常无效（写驱动缓冲即返回）。

## C.3 过滤能力

| 适配器 | 硬件过滤类型 | 备注 |
| --- | --- | --- |
| PCAN | 范围 | 混合类型可能需软件回退 |
| Kvaser | 掩码（`canAccept`） | 范围需回退 |
| SocketCAN | 掩码（内核 `can_raw`） | 标准/扩展均支持 |
| ZLG | 掩码或范围（每通道一种） | 部分型号限制规则数 |
| Vector | 掩码 | 范围需回退 |
| ControlCAN | 掩码 | 范围需回退 |
| Virtual | 仅软件 | — |

启用软件回退：

```csharp
cfg.SoftwareFeaturesFallBack(CanFeature.Filters)
   .RangeFilter(0x100, 0x1FF, CanFilterIDType.Standard);
```

## C.4 周期发送

| 适配器 | 实现 |
| --- | --- |
| Kvaser | 对象缓冲（硬件） |
| ZLG | 内置循环发送 |
| SocketCAN | BCM |
| PCAN / Vector / ControlCAN / Virtual | 软件回退 |

## C.5 需要「先请求后读取」的能力

某些设备的诊断数据不是随时可读的：

- **Kvaser 总线利用率**：先 `RequestBusUsage()` 等约 250ms，或用 `BusUsageAsync()`。
- **Vector 总线状态 / 错误计数**：先 `RequestBusState()` 等约 200ms，再读 `BusState` / `ErrorCounters()`。

## C.6 平台与位数

| 适配器 | 平台 | 原生库 | 位数注意 |
| --- | --- | --- | --- |
| PCAN | Windows | `PCANBasic.dll` | 必须匹配进程 |
| Kvaser | Windows/Linux | `canlib` | — |
| SocketCAN | **仅 Linux** | `libc` / `libsocketcan` | — |
| ZLG | Windows | `zlgcan.dll` | **建议 x86** |
| Vector | Windows | `vxlapi.dll` / `vxlapi64.dll` | 自动解析 |
| ControlCAN | Windows | `ControlCAN.dll` | 必须匹配，老设备常为 32 位 |
| Virtual | 全平台 | 无 | — |

## C.7 已知限制速查

- **PCAN**：TX 超时无效；不支持总线利用率。
- **Kvaser**：总线利用率需先请求；范围过滤需回退。
- **SocketCAN**：仅 Linux；范围过滤需回退。
- **ZLG**：老设备需 x86；每通道通常一种过滤规则。
- **Vector**：不支持总线利用率；无配置权限时时序可能不生效。
- **ControlCAN**：**不支持 CAN FD**；不支持总线利用率；错误计数准确性视设备。
- **Virtual**：时序与错误帧为模拟。

## C.8 如何自行验证

```csharp
using CanKit.Core;

foreach (var ep in CanKit.Core.Endpoints.BusEndpointEntry.Enumerate())
{
    var caps = CanBus.QueryCapabilities(ep.Endpoint);
    Console.WriteLine($"{ep.Endpoint}: {caps.Features}");
}
```

能力查询是**运行时**的，因此比本表更权威——设备型号与固件不同，结果可能不同。

---

[← 附录 B API 速查表](b-api-cheatsheet.md) | [返回目录](README.md) | [附录 D 常见问题与故障排查 →](d-faq-troubleshooting.md)

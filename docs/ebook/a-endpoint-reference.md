# 附录 A Endpoint 参考手册

> Endpoint 是 CanKit 最常用的「入口标识」。本附录汇总语法与各适配器的写法。

## A.1 通用语法

```
scheme://path?key=value&key2=value2#fragment
```

| 部分 | 含义 | 示例 |
| --- | --- | --- |
| `scheme` | 适配器名（可带别名） | `socketcan`、`pcan`、`virtual` |
| `path` | 设备名 / 会话名 / 通道 | `can0`、`PCAN_USBBUS1`、`alpha/0` |
| `query` | 键值对参数（大小写不敏感） | `index=0`、`ch=1`、`rcvbuf=1048576` |
| `fragment` | 适配器特有模式 | `#netlink`、`#ch1` |

解析由 `CanEndpoint.Parse` 完成，它把 `Uri.Host` 并入 `Path`，因此 `socketcan://can0` 的 path 是 `can0`。

## A.2 各适配器 Endpoint 汇总

### PCAN（scheme: `pcan`，别名 `pcanbasic`、`peak`）

```
pcan://PCAN_USBBUS1
pcan://?ch=PCAN_PCIBUS1
pcan://?channel=PCAN_LANBUS3
pcan://?bus=PCAN_USBBUS2
pcan:PCAN_USBBUS2
```

通道名支持多种写法：`PCAN_USBBUS1` / `USBBUS1` / `USB1`（→ Usb01），`PCI2`，`LAN3`，数字索引，`PCAN_NONEBUS` / `NONE` / `0`。

### Kvaser（scheme: `kvaser`）

```
kvaser://0
kvaser://?ch=1
```

### SocketCAN（scheme: `socketcan`，仅 Linux）

```
socketcan://can0
socketcan://vcan0
socketcan://can0#netlink          # 启用 netlink 配置（libsocketcan）
socketcan://can0?rcvbuf=1048576   # 设置接收缓冲
```

### ZLG（scheme: `zlg`）

```
zlg://USBCANFD-200U?index=0#ch1
zlg://ZCAN_USBCANFD_200U?index=0#ch1
zlg://ZLG.ZCAN_USBCANFD_200U?index=0#ch1
```

- `index`：设备索引（从 0 开始）
- `#chX`：通道索引
- 型号写法可省略前缀

### Vector（scheme: `vector`）

```
vector://CanKit/0          # appName=CanKit, channel=0
vector://virtual/0         # FAKE 构建（成对）
vector://virtual/1
```

### ControlCAN（scheme: `controlcan`）

```
controlcan://USBCAN2?index=0#ch1
controlcan://VCI_USBCAN2?index=0#ch1
controlcan://?type=USBCAN2&index=0#ch1
```

- `type` 默认 `USBCAN2`
- `index`：设备索引
- `#chX`：通道索引

### Virtual（scheme: `virtual`）

```
virtual://alpha/0
virtual://alpha/1
virtual://beta/0
```

- `sessionId`：会话名；同会话互通
- `channelId`：通道号（≥ 0）

## A.3 枚举与能力查询

```csharp
using CanKit.Core.Endpoints;

// 枚举全部
foreach (var ep in BusEndpointEntry.Enumerate())
    Console.WriteLine($"{ep.Endpoint}  {ep.Title}");

// 只枚举某几个 scheme
foreach (var ep in BusEndpointEntry.Enumerate("pcan", "kvaser"))
    Console.WriteLine(ep.Endpoint);

// 打开前嗅探能力
var caps = CanBus.QueryCapabilities("kvaser://0");
Console.WriteLine(caps.Features);
```

## A.4 常见错误

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `No endpoint handler registered for 'x'` | scheme 未注册/程序集未加载 | 确认引用了对应适配器包 |
| `NativeLibraryNotFound` | 驱动/DLL 缺失或位数不符 | 安装运行时、匹配位数 |
| 打开成功但收不到帧 | 未配置比特率/接口未 up | 用 `Baud/TimingClassic` 或 `#netlink` |
| 无法启动老设备（ZLG） | 未编译为 x86 | 改为 x86 目标 |

---

[← 返回目录](README.md) | [附录 B API 速查表 →](b-api-cheatsheet.md)

# 附录 D 常见问题与故障排查

> 汇集使用 CanKit 时最常遇到的问题、原因与解决办法。

## D.1 原生库加载失败（头号问题）

**症状**

```
CanNativeCallException: Native library 'PCANBasic.dll' could not be loaded...
```

**原因**

1. 未安装厂商驱动/运行库；
2. DLL 不在搜索路径（PATH 或程序目录）；
3. **进程位数与 DLL 不匹配**（32 位进程加载 64 位 DLL，或反之）。

**排查步骤**

1. 确认已安装对应厂商运行时（PCAN-Basic / Kvaser CANlib / ZLG 驱动 / Vector XL Driver / ControlCAN）；
2. 用 `Environment.Is64BitProcess` 确认进程位数，选择匹配的 DLL；
3. 把 DLL 放到应用输出目录，或加入 PATH；
4. ZLG/ControlCAN 老设备建议**编译为 x86**。

## D.2 找不到端点处理器

**症状**

```
CanFactoryException: No endpoint handler registered for 'pcan://...'
```

**原因**：对应适配器程序集未被加载，注册表扫不到它的 scheme。

**解决**

- 确认项目已 `dotnet add package CanKit.Adapter.XXX`；
- 确认运行时该程序集确实被加载（`CanKit.Core` 会自动预加载引用到的适配器，但若程序集根本没被引用，则不会加载）；
- 必要时手动 `Assembly.Load("CanKit.Adapter.PCAN")` 触发加载。

## D.3 打开成功但收不到帧

**可能原因与对策**

| 原因 | 对策 |
| --- | --- |
| 未设置比特率 | `cfg.Baud(500_000)` |
| SocketCAN 接口未 up | `ip link set can0 up` 或用 `#netlink` |
| 总线无终端电阻 | 检查硬件/启用 `InternalRes` |
| 过滤器过严 | 放宽/清空过滤规则 |
| 只订阅了 `FrameObserved` 却配置了错误模式 | 检查 `SetWorkMode` |
| 经典/FD 模式不匹配 | 两端 `ProtocolMode` 一致 |

**快速自检**

```bash
# 先枚举设备与能力
ListEndpoints --scheme <your-scheme>
# 再用 Sniffer 只读监听
Sniffer --endpoint <ep>
```

## D.4 收不到错误帧

**原因**：未在打开时启用错误信息。

**解决**

```csharp
var bus = CanBus.Open(ep, cfg => cfg.EnableErrorInfo());
bus.ErrorFrameReceived += (s, err) => { };
```

注意：`ErrorFrameReceived` 的订阅在部分实现中要求 `AllowErrorInfo = true`，否则会抛 `CanBusConfigurationException`。

## D.5 异步接收「卡住」或抛异常

**背景**：`ReceiveAsync` / `GetFramesAsync` 会同时等待「新帧」与「后台异常脉冲」（第 9 章）。

**表现**

- 后台循环发生致命异常 → 挂起的异步接收立即抛出该异常；
- 用 `try/catch` 捕获并考虑重连：

```csharp
try
{
    await foreach (var f in bus.GetFramesAsync(ct)) Process(f);
}
catch (Exception ex)
{
    log.Error("receive failed", ex);
    // 重连逻辑
}
```

## D.6 高频发送导致丢帧

**原因**：异步接收缓冲有界，满时 `DropOldest`。

**对策**

1. 提高缓冲容量：`cfg.SetAsyncBufferCapacity(8192)`；
2. 提高消费速度（批量处理、避免在事件回调里做重活）；
3. 挂钩 `onDropped` 统计丢帧；
4. 减少生产者压力（`Thread.Sleep` 节流、批量发送）。

## D.7 周期发送抖动大

**原因**：软件周期发送受 OS 调度影响。

**对策**

1. 周期不要低于 5–10ms；
2. 优先使用支持硬件周期发送的设备（Kvaser/ZLG/SocketCAN BCM）；
3. 用 `GetJitterStats()` 量化；
4. 检查是否开启了 `timeBeginPeriod` 等高精度选项。

## D.8 Vector：时序配置不生效

**原因**（README 明示）：`xlOpenPort` 返回无配置权限。

**对策**：在 `Vector Hardware Manager` 中正确配置 app 映射，并确保应用名与 endpoint 的 `appName` 一致。

## D.9 Kvaser/Vector：诊断数据读到空值

**原因**：这两家的总线利用率/状态需要「先请求，后读取」。

**对策**

```csharp
// Kvaser
kbus.RequestBusUsage();
await Task.Delay(250);
var load = kbus.BusUsage();

// Vector
vbus.RequestBusState();
await Task.Delay(200);
var state = vbus.BusState;
```

## D.10 处理器异常导致的问题

**规则**：事件处理器运行在后台线程，必须**快速且不抛异常**。CanKit 会捕获并上报订阅者异常（`CanExceptionSource.SubscriberCallback`），但不要依赖它来兜底：

```csharp
bus.FrameObserved += (s, rec) =>
{
    try { /* 尽快处理 */ }
    catch (Exception ex) { /* 自行记录，绝不外抛 */ }
};
```

## D.11 诊断信息不够

**对策**

1. 重定向日志：

```csharp
CanKitLogger.Configure(e => myLogger.Write(e.Level, e.ToString()));
```

2. 订阅 `BackgroundExceptionOccurred` 与 `FaultOccurred`；
3. 启用错误帧并检查 `ICanErrorInfo`（TEC/REC、违规位置、收发器状态）；
4. 查看异常上的 `ErrorCode`（`CanKitErrorCode`，按域分段）。

## D.12 快速排查清单

```
[ ] 适配器包已引用？程序集已加载？
[ ] 驱动/运行库已安装？位数匹配？
[ ] 平台正确？（SocketCAN 仅 Linux）
[ ] Endpoint 语法正确？
[ ] 比特率/协议模式两端一致？
[ ] 接口已 up？（SocketCAN）
[ ] 需要错误帧时调用了 EnableErrorInfo()？
[ ] 过滤规则是否过严？
[ ] 缓冲容量是否足够？
[ ] 事件处理器是否抛异常？
```

---

[← 附录 C 行为差异对照表](c-behavior-matrix.md) | [返回目录](README.md) | [附录 E 术语表 →](e-glossary.md)

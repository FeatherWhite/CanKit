using System;
using System.Buffers;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using CanKit.Abstractions.API.Can;
using CanKit.Abstractions.API.Can.Definitions;
using CanKit.Abstractions.API.Common;
using CanKit.Abstractions.API.Common.Definitions;
using CanKit.Adapter.ZLG.Definitions;
using CanKit.Adapter.ZLG.Native;
using CanKit.Adapter.ZLG.Utils;
using CanKit.Core.Definitions;

namespace CanKit.Adapter.ZLG.Transceivers
{
    public sealed class ZlgCanFdTransceiver : ITransceiver
    {
        public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus,
            IEnumerable<CanFrame> frames)
        {
            unsafe
            {
                int sent = 0;
                var echo = bus.Options.WorkMode == ChannelWorkMode.Echo;
                var handle = ((ZlgCanBus)bus).Handle;
                var fdBuf = stackalloc ZLGCAN.ZCAN_TransmitFD_Data[ZLGCAN.BATCH_COUNT];
                var classicBuf = stackalloc ZLGCAN.ZCAN_Transmit_Data[ZLGCAN.BATCH_COUNT];
                int fdIndex = 0;
                int classicIndex = 0;

                void FlushFd()
                {
                    if (fdIndex > 0)
                    {
                        sent += (int)ZLGCAN.ZCAN_TransmitFD(handle, fdBuf, (uint)fdIndex);
                        fdIndex = 0;
                    }
                }

                void FlushClassic()
                {
                    if (classicIndex > 0)
                    {
                        sent += (int)ZLGCAN.ZCAN_Transmit(handle, classicBuf, (uint)classicIndex);
                        classicIndex = 0;
                    }
                }

                foreach (var f in frames)
                {
                    if (f.FrameKind is CanFrameType.Can20)
                    {
                        FlushFd();
                        if (classicIndex == ZLGCAN.BATCH_COUNT)
                            FlushClassic();
                        f.ToTransmitData(bus.Options.TxRetryPolicy, echo, classicBuf, classicIndex++);
                    }
                    else if (f.FrameKind is CanFrameType.CanFd)
                    {
                        FlushClassic();
                        if (fdIndex == ZLGCAN.BATCH_COUNT)
                            FlushFd();
                        f.ToTransmitFdData(bus.Options.TxRetryPolicy, echo, fdBuf, fdIndex++);
                    }
                }
                FlushClassic();
                FlushFd();
                return sent;
            }

        }
        public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus,
            ReadOnlySpan<CanFrame> frames)
        {
            unsafe
            {
                int sent = 0;
                var echo = bus.Options.WorkMode == ChannelWorkMode.Echo;
                var handle = ((ZlgCanBus)bus).Handle;
                var fdBuf = stackalloc ZLGCAN.ZCAN_TransmitFD_Data[ZLGCAN.BATCH_COUNT];
                var classicBuf = stackalloc ZLGCAN.ZCAN_Transmit_Data[ZLGCAN.BATCH_COUNT];
                int fdIndex = 0;
                int classicIndex = 0;

                void FlushFd()
                {
                    if (fdIndex > 0)
                    {
                        sent += (int)ZLGCAN.ZCAN_TransmitFD(handle, fdBuf, (uint)fdIndex);
                        fdIndex = 0;
                    }
                }

                void FlushClassic()
                {
                    if (classicIndex > 0)
                    {
                        sent += (int)ZLGCAN.ZCAN_Transmit(handle, classicBuf, (uint)classicIndex);
                        classicIndex = 0;
                    }
                }

                foreach (var f in frames)
                {
                    if (f.FrameKind is CanFrameType.Can20)
                    {
                        FlushFd();
                        if (classicIndex == ZLGCAN.BATCH_COUNT)
                            FlushClassic();
                        f.ToTransmitData(bus.Options.TxRetryPolicy, echo, classicBuf, classicIndex++);
                    }
                    else if (f.FrameKind is CanFrameType.CanFd)
                    {
                        FlushClassic();
                        if (fdIndex == ZLGCAN.BATCH_COUNT)
                            FlushFd();
                        f.ToTransmitFdData(bus.Options.TxRetryPolicy, echo, fdBuf, fdIndex++);
                    }
                }
                FlushClassic();
                FlushFd();
                return sent;
            }
        }

        public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, in CanFrame frame)
        {
            unsafe
            {
                var echo = bus.Options.WorkMode == ChannelWorkMode.Echo;

                if (frame.FrameKind is CanFrameType.Can20)
                {
                    var transmitData = stackalloc ZLGCAN.ZCAN_Transmit_Data[1];
                    frame.ToTransmitData(bus.Options.TxRetryPolicy, echo, transmitData, 0);
                    return (int)ZLGCAN.ZCAN_Transmit(((ZlgCanBus)bus).Handle, transmitData, 1);
                }

                if (frame.FrameKind is not CanFrameType.CanFd)
                {
                    throw new InvalidOperationException("Zlg Fd transceiver requires CanFdFrame or CanClassicFrame.");
                }

                var transmitFdData = stackalloc ZLGCAN.ZCAN_TransmitFD_Data[1];
                frame.ToTransmitFdData(bus.Options.TxRetryPolicy, echo, transmitFdData, 0);
                return (int)ZLGCAN.ZCAN_TransmitFD(((ZlgCanBus)bus).Handle, transmitFdData, 1);
            }
        }

        public IEnumerable<CanReceiveData> Receive(ICanBus<IBusRTOptionsConfigurator> bus, int count = 1, int timeOut = 0)
        {
            var pool = ArrayPool<ZLGCAN.ZCAN_ReceiveFD_Data>.Shared;
            var buf = pool.Rent(ZLGCAN.BATCH_COUNT);
            if (count < 0) throw new ArgumentOutOfRangeException(nameof(count));
            var stopWatch = new Stopwatch();
            try
            {
                while (count > 0)
                {
                    var remaining = (int)(timeOut - stopWatch.Elapsed.TotalMilliseconds);
                    if (timeOut == -1)
                        remaining = -1;
                    var recCount = ZLGCAN.ZCAN_ReceiveFD(((ZlgCanBus)bus).Handle, buf, (uint)count, remaining);
                    if (recCount == 0)
                        yield break;
                    for (int i = 0; i < recCount; i++)
                    {
                        yield return new CanReceiveData(buf[i].frame.FromReceiveData(bus.Options.BufferAllocator))
                        {
                            // ZLG timestamp is in microseconds
                            ReceiveTimestamp = TimeSpan.FromTicks((long)buf[i].timestamp * 10)
                        };
                    }
                    count -= (int)recCount;
                }
            }
            finally
            {
                pool.Return(buf);
            }
        }
    }
}

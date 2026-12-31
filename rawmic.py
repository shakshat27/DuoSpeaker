"""Record a microphone in WASAPI RAW mode, i.e. before noise suppression and echo
cancellation, which otherwise treat calibration beeps as noise and delete them."""
import ctypes as C, time
from ctypes import wintypes as W

import comtypes
import numpy as np
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

P = C.POINTER


class WAVEFORMATEX(C.Structure):
    _pack_ = 1
    _fields_ = [("tag", W.WORD), ("channels", W.WORD), ("rate", W.DWORD), ("bytes_per_sec", W.DWORD),
                ("align", W.WORD), ("bits", W.WORD), ("extra", W.WORD)]


class ClientProperties(C.Structure):
    _fields_ = [("size", W.UINT), ("offload", W.BOOL), ("category", C.c_int), ("options", C.c_int)]


def _m(name, *args):
    return COMMETHOD([], HRESULT, name, *[(["in"], a) for a in args])


class IAudioClient2(IUnknown):
    _iid_ = GUID("{726778CD-F60A-4EDA-82DE-E47610CD78AA}")
    _methods_ = [
        _m("Initialize", C.c_int, W.DWORD, C.c_longlong, C.c_longlong, C.c_void_p, C.c_void_p),
        _m("GetBufferSize", P(W.UINT)), _m("GetStreamLatency", P(C.c_longlong)),
        _m("GetCurrentPadding", P(W.UINT)), _m("IsFormatSupported", C.c_int, C.c_void_p, C.c_void_p),
        _m("GetMixFormat", P(C.c_void_p)), _m("GetDevicePeriod", C.c_void_p, C.c_void_p),
        _m("Start"), _m("Stop"), _m("Reset"), _m("SetEventHandle", W.HANDLE),
        _m("GetService", P(GUID), P(C.c_void_p)),
        _m("IsOffloadCapable", C.c_int, P(W.BOOL)), _m("SetClientProperties", P(ClientProperties)),
    ]


class IAudioCaptureClient(IUnknown):
    _iid_ = GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _methods_ = [
        _m("GetBuffer", P(C.c_void_p), P(W.UINT), P(W.DWORD), C.c_void_p, C.c_void_p),
        _m("ReleaseBuffer", W.UINT), _m("GetNextPacketSize", P(W.UINT)),
    ]


def record(mm_device, stop, rate=48000):
    """Record until stop() is true. Returns float mono at `rate`, or raises OSError."""
    fmt = C.c_void_p()
    try:
        client = mm_device.Activate(IAudioClient2._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioClient2)
        client.SetClientProperties(C.byref(ClientProperties(C.sizeof(ClientProperties), 0, 0, 1)))
        client.GetMixFormat(C.byref(fmt))
        f = C.cast(fmt, P(WAVEFORMATEX)).contents
        ch, sr, bits = f.channels, f.rate, f.bits
        client.Initialize(0, 0, 5_000_000, 0, fmt, None)  # shared mode, 0.5 s buffer
        ptr = C.c_void_p()
        client.GetService(C.byref(IAudioCaptureClient._iid_), C.byref(ptr))
        cap = C.cast(ptr, P(IAudioCaptureClient))
        out = []
        client.Start()
        try:
            while not stop():
                time.sleep(0.01)
                while True:
                    n = W.UINT()
                    cap.GetNextPacketSize(C.byref(n))
                    if not n.value:
                        break
                    data, flags = C.c_void_p(), W.DWORD()
                    cap.GetBuffer(C.byref(data), C.byref(n), C.byref(flags), None, None)
                    size = n.value * ch * bits // 8
                    out.append(bytes(size) if flags.value & 2 else C.string_at(data, size))
                    cap.ReleaseBuffer(n.value)
        finally:
            client.Stop()
    except comtypes.COMError as e:
        raise OSError(f"raw microphone access failed ({e.hresult & 0xFFFFFFFF:#x})") from e
    finally:
        if fmt:
            C.windll.ole32.CoTaskMemFree(fmt)
    raw = b"".join(out)
    x = np.frombuffer(raw, np.float32) if bits == 32 else np.frombuffer(raw, np.int16) / 32768
    x = x.reshape(-1, ch).astype(np.float64)
    x = x[:, np.argmax((x ** 2).sum(axis=0))]  # loudest capsule
    if sr != rate:
        x = np.interp(np.arange(int(len(x) * rate / sr)) * sr / rate, np.arange(len(x)), x)
    return x

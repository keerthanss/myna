"""Audio capture through WASAPI, the Windows audio engine, using ctypes/comtypes.

Three kinds of source share one capture path:

* ``mic``    - a capture endpoint (microphone, headset, line-in).
* ``system`` - loopback of a render endpoint: everything playing through the
               speakers or headphones, as one mix.
* ``app``    - process loopback: only the audio rendered by one process and its
               children. This is the API OBS's "Application Audio Capture" uses.
               The stream is tapped inside the audio engine before the
               endpoint's volume and mute are applied, so the system volume
               slider, the speaker mute, and other apps' sounds don't reach it.
               It needs Windows 11 (or Windows 10 build 20348 / Server 2022).

Everything is asked for as 16-bit PCM at 48 kHz and the audio engine converts
(AUTOCONVERTPCM), so the rest of the app only ever sees one sample format. For
the two endpoint kinds there is a fallback to the device's own mix format, with
the conversion done here, for drivers that refuse the converted stream.

Only importable on Windows. Every COM object here is created and used on the
recording thread, which joins the multithreaded apartment; nothing crosses
threads except plain Python values (device ids, process ids).
"""

from __future__ import annotations

import sys

if sys.platform != "win32":  # pragma: no cover - guarded by callers
    raise ImportError("WASAPI capture is only available on Windows")

import ctypes
import threading
from ctypes import (
    HRESULT,
    POINTER,
    Structure,
    Union,
    byref,
    c_int,
    c_long,
    c_longlong,
    c_uint32,
    c_uint64,
    c_ushort,
    c_void_p,
    cast,
    sizeof,
    string_at,
    wstring_at,
)
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, UINT, WORD
from dataclasses import dataclass

import comtypes
import numpy as np
from comtypes import CLSCTX_ALL, GUID, STDMETHOD, COMError, COMObject, IUnknown

# --------------------------------------------------------------- constants

E_RENDER = 0
E_CAPTURE = 1
E_CONSOLE = 0
DEVICE_STATE_ACTIVE = 0x1
STGM_READ = 0
VT_LPWSTR = 31
VT_BLOB = 65

AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000

AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY = 0x1
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR = 0x4

AUDCLNT_E_DEVICE_INVALIDATED = 0x88890004
AUDCLNT_E_SERVICE_NOT_RUNNING = 0x88890010
E_ACCESSDENIED = 0x80070005

AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE = 0
VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback"

WAVE_FORMAT_PCM = 0x0001
WAVE_FORMAT_IEEE_FLOAT = 0x0003
WAVE_FORMAT_EXTENSIBLE = 0xFFFE
KSDATAFORMAT_SUBTYPE_PCM = GUID("{00000001-0000-0010-8000-00AA00389B71}")
KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = GUID("{00000003-0000-0010-8000-00AA00389B71}")

REFTIMES_PER_SEC = 10_000_000
# Generous, so a busy moment elsewhere in the app (the GIL, a model loading)
# never lets the engine's buffer overflow and drop audio.
BUFFER_DURATION = REFTIMES_PER_SEC  # 1 s

TARGET_RATE = 48_000
SAMPLE_WIDTH = 2  # bytes; everything is written as 16-bit PCM

# Process loopback arrived in build 20348 (Server 2022); Windows 11 is 22000+.
PROCESS_LOOPBACK_MIN_BUILD = 20348

# ----------------------------------------------------------------- structs


class WAVEFORMATEX(Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", WORD),
        ("nChannels", WORD),
        ("nSamplesPerSec", DWORD),
        ("nAvgBytesPerSec", DWORD),
        ("nBlockAlign", WORD),
        ("wBitsPerSample", WORD),
        ("cbSize", WORD),
    ]


class WAVEFORMATEXTENSIBLE(Structure):
    _pack_ = 1
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", WORD),
        ("dwChannelMask", DWORD),
        ("SubFormat", GUID),
    ]


class PROPERTYKEY(Structure):
    _fields_ = [("fmtid", GUID), ("pid", DWORD)]


class _BLOB(Structure):
    _fields_ = [("cbSize", DWORD), ("pBlobData", c_void_p)]


class _PROPVARIANT_VALUE(Union):
    _fields_ = [
        ("pwszVal", c_void_p),
        ("blob", _BLOB),
        ("_pad", c_void_p * 2),
    ]


class PROPVARIANT(Structure):
    _fields_ = [
        ("vt", c_ushort),
        ("wReserved1", c_ushort),
        ("wReserved2", c_ushort),
        ("wReserved3", c_ushort),
        ("value", _PROPVARIANT_VALUE),
    ]


class AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(Structure):
    _fields_ = [("TargetProcessId", DWORD), ("ProcessLoopbackMode", c_int)]


class AUDIOCLIENT_ACTIVATION_PARAMS(Structure):
    _fields_ = [
        ("ActivationType", c_int),
        ("ProcessLoopbackParams", AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS),
    ]


PKEY_Device_FriendlyName = PROPERTYKEY(
    GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14
)

# -------------------------------------------------------------- interfaces
# Declared with STDMETHOD (raw signatures) rather than COMMETHOD so every call
# is explicit about ownership: out-pointers are passed with byref() and the
# resulting comtypes pointer releases its reference when collected.


class IPropertyStore(IUnknown):
    _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
    _methods_ = [
        STDMETHOD(HRESULT, "GetCount", [POINTER(DWORD)]),
        STDMETHOD(HRESULT, "GetAt", [DWORD, POINTER(PROPERTYKEY)]),
        STDMETHOD(HRESULT, "GetValue", [POINTER(PROPERTYKEY), POINTER(PROPVARIANT)]),
        STDMETHOD(HRESULT, "SetValue", [POINTER(PROPERTYKEY), POINTER(PROPVARIANT)]),
        STDMETHOD(HRESULT, "Commit", []),
    ]


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        STDMETHOD(HRESULT, "Activate", [POINTER(GUID), DWORD, c_void_p, POINTER(c_void_p)]),
        STDMETHOD(HRESULT, "OpenPropertyStore", [DWORD, POINTER(POINTER(IPropertyStore))]),
        STDMETHOD(HRESULT, "GetId", [POINTER(c_void_p)]),
        STDMETHOD(HRESULT, "GetState", [POINTER(DWORD)]),
    ]


class IMMDeviceCollection(IUnknown):
    _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
    _methods_ = [
        STDMETHOD(HRESULT, "GetCount", [POINTER(UINT)]),
        STDMETHOD(HRESULT, "Item", [UINT, POINTER(POINTER(IMMDevice))]),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        STDMETHOD(HRESULT, "EnumAudioEndpoints",
                  [c_int, DWORD, POINTER(POINTER(IMMDeviceCollection))]),
        STDMETHOD(HRESULT, "GetDefaultAudioEndpoint",
                  [c_int, c_int, POINTER(POINTER(IMMDevice))]),
        STDMETHOD(HRESULT, "GetDevice", [LPCWSTR, POINTER(POINTER(IMMDevice))]),
        STDMETHOD(HRESULT, "RegisterEndpointNotificationCallback", [c_void_p]),
        STDMETHOD(HRESULT, "UnregisterEndpointNotificationCallback", [c_void_p]),
    ]


CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")


class IAudioClient(IUnknown):
    _iid_ = GUID("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
    _methods_ = [
        STDMETHOD(HRESULT, "Initialize",
                  [c_int, DWORD, c_longlong, c_longlong, c_void_p, c_void_p]),
        STDMETHOD(HRESULT, "GetBufferSize", [POINTER(c_uint32)]),
        STDMETHOD(HRESULT, "GetStreamLatency", [POINTER(c_longlong)]),
        STDMETHOD(HRESULT, "GetCurrentPadding", [POINTER(c_uint32)]),
        STDMETHOD(HRESULT, "IsFormatSupported", [c_int, c_void_p, POINTER(c_void_p)]),
        STDMETHOD(HRESULT, "GetMixFormat", [POINTER(c_void_p)]),
        STDMETHOD(HRESULT, "GetDevicePeriod", [POINTER(c_longlong), POINTER(c_longlong)]),
        STDMETHOD(HRESULT, "Start", []),
        STDMETHOD(HRESULT, "Stop", []),
        STDMETHOD(HRESULT, "Reset", []),
        STDMETHOD(HRESULT, "SetEventHandle", [HANDLE]),
        STDMETHOD(HRESULT, "GetService", [POINTER(GUID), POINTER(c_void_p)]),
    ]


class IAudioCaptureClient(IUnknown):
    _iid_ = GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _methods_ = [
        STDMETHOD(HRESULT, "GetBuffer", [
            POINTER(c_void_p), POINTER(c_uint32), POINTER(DWORD),
            POINTER(c_uint64), POINTER(c_uint64),
        ]),
        STDMETHOD(HRESULT, "ReleaseBuffer", [c_uint32]),
        STDMETHOD(HRESULT, "GetNextPacketSize", [POINTER(c_uint32)]),
    ]


class IActivateAudioInterfaceAsyncOperation(IUnknown):
    _iid_ = GUID("{72A22D78-CDE4-431D-B8CC-843A71199B6D}")
    _methods_ = [
        STDMETHOD(HRESULT, "GetActivateResult", [POINTER(c_long), POINTER(c_void_p)]),
    ]


class IActivateAudioInterfaceCompletionHandler(IUnknown):
    _iid_ = GUID("{41D949AB-9862-444A-80F6-C261334DA5EB}")
    _methods_ = [
        # The operation pointer is borrowed for the duration of the call; it is
        # declared as a plain pointer so comtypes never Releases it on our behalf.
        STDMETHOD(HRESULT, "ActivateCompleted", [c_void_p]),
    ]


class IAgileObject(IUnknown):
    """Marker interface: the handler may be called from any thread."""

    _iid_ = GUID("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")
    _methods_ = []


class _ActivationHandler(COMObject):
    _com_interfaces_ = [IActivateAudioInterfaceCompletionHandler, IAgileObject]

    def __init__(self) -> None:
        super().__init__()
        self.done = threading.Event()

    def ActivateCompleted(self, this, operation):  # noqa: N802 - COM name
        self.done.set()
        return 0


# ------------------------------------------------------------ win32 helpers

_ole32 = ctypes.WinDLL("ole32")
_ole32.CoTaskMemFree.argtypes = [c_void_p]
_ole32.CoTaskMemFree.restype = None
_ole32.PropVariantClear.argtypes = [POINTER(PROPVARIANT)]
_ole32.PropVariantClear.restype = HRESULT

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateEventW.argtypes = [c_void_p, BOOL, BOOL, LPCWSTR]
_kernel32.CreateEventW.restype = HANDLE
_kernel32.WaitForSingleObject.argtypes = [HANDLE, DWORD]
_kernel32.WaitForSingleObject.restype = DWORD
_kernel32.CloseHandle.argtypes = [HANDLE]
_kernel32.CloseHandle.restype = BOOL
_kernel32.QueryPerformanceCounter.argtypes = [POINTER(c_longlong)]
_kernel32.QueryPerformanceFrequency.argtypes = [POINTER(c_longlong)]

_qpc_freq = c_longlong()
_kernel32.QueryPerformanceFrequency(byref(_qpc_freq))


def qpc_now_100ns() -> int:
    """The performance counter in the 100 ns units WASAPI timestamps use."""
    counter = c_longlong()
    _kernel32.QueryPerformanceCounter(byref(counter))
    return counter.value * REFTIMES_PER_SEC // _qpc_freq.value


def hresult_of(error: BaseException) -> int:
    """The unsigned HRESULT carried by a COMError or OSError, or 0."""
    code = getattr(error, "hresult", None)
    if code is None:
        code = getattr(error, "winerror", None)
    if code is None and error.args and isinstance(error.args[0], int):
        code = error.args[0]
    return (code or 0) & 0xFFFFFFFF


def process_loopback_supported() -> bool:
    try:
        return sys.getwindowsversion().build >= PROCESS_LOOPBACK_MIN_BUILD
    except AttributeError:
        return False


RPC_E_CHANGED_MODE = 0x80010106


def com_initialize() -> bool:
    """Join the multithreaded apartment. Call once on the recording thread.

    Returns whether com_uninitialize() should be called afterwards. If the
    thread already lives in a single-threaded apartment (comtypes puts the
    thread that first imports it in one) that is kept: everything here still
    works there, because the activation handler is agile and nothing waits on
    a message pump.
    """
    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        return True
    except OSError as exc:
        if hresult_of(exc) == RPC_E_CHANGED_MODE:
            return False
        raise


def com_uninitialize() -> None:
    comtypes.CoUninitialize()


# --------------------------------------------------------------- endpoints


@dataclass(frozen=True)
class Endpoint:
    id: str
    name: str
    is_default: bool


def _enumerator() -> "POINTER(IMMDeviceEnumerator)":
    return comtypes.CoCreateInstance(
        CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
    )


def _device_id(device) -> str:
    raw = c_void_p()
    device.GetId(byref(raw))
    try:
        return wstring_at(raw.value)
    finally:
        _ole32.CoTaskMemFree(raw)


def _device_name(device) -> str:
    store = POINTER(IPropertyStore)()
    device.OpenPropertyStore(STGM_READ, byref(store))
    value = PROPVARIANT()
    store.GetValue(byref(PKEY_Device_FriendlyName), byref(value))
    try:
        if value.vt == VT_LPWSTR and value.value.pwszVal:
            return wstring_at(value.value.pwszVal)
        return "Unnamed device"
    finally:
        _ole32.PropVariantClear(byref(value))


def list_endpoints(flow: int) -> list[Endpoint]:
    """Active endpoints for E_CAPTURE (microphones) or E_RENDER (outputs)."""
    enumerator = _enumerator()
    default_id = ""
    try:
        default = POINTER(IMMDevice)()
        enumerator.GetDefaultAudioEndpoint(flow, E_CONSOLE, byref(default))
        default_id = _device_id(default)
    except (COMError, OSError):
        pass  # no device of this kind at all

    collection = POINTER(IMMDeviceCollection)()
    enumerator.EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE, byref(collection))
    count = UINT()
    collection.GetCount(byref(count))
    endpoints: list[Endpoint] = []
    for index in range(count.value):
        device = POINTER(IMMDevice)()
        collection.Item(index, byref(device))
        device_id = _device_id(device)
        try:
            name = _device_name(device)
        except (COMError, OSError):
            name = "Unnamed device"
        endpoints.append(Endpoint(device_id, name, device_id == default_id))
    endpoints.sort(key=lambda e: (not e.is_default, e.name.lower()))
    return endpoints


def _get_device(flow: int, device_id: str):
    enumerator = _enumerator()
    device = POINTER(IMMDevice)()
    if device_id:
        enumerator.GetDevice(device_id, byref(device))
    else:
        enumerator.GetDefaultAudioEndpoint(flow, E_CONSOLE, byref(device))
    return device


def _activate_client(device):
    raw = c_void_p()
    device.Activate(byref(IAudioClient._iid_), CLSCTX_ALL, None, byref(raw))
    return cast(raw, POINTER(IAudioClient))


def _activate_process_loopback(pid: int, timeout: float = 10.0):
    """An IAudioClient that hears only `pid` and the processes it started."""
    params = AUDIOCLIENT_ACTIVATION_PARAMS()
    params.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
    params.ProcessLoopbackParams.TargetProcessId = pid
    params.ProcessLoopbackParams.ProcessLoopbackMode = (
        PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE
    )
    prop = PROPVARIANT()
    prop.vt = VT_BLOB
    prop.value.blob.cbSize = sizeof(params)
    prop.value.blob.pBlobData = ctypes.addressof(params)

    activate = ctypes.WinDLL("mmdevapi").ActivateAudioInterfaceAsync
    activate.restype = HRESULT
    activate.argtypes = [
        LPCWSTR,
        POINTER(GUID),
        POINTER(PROPVARIANT),
        POINTER(IActivateAudioInterfaceCompletionHandler),
        POINTER(POINTER(IActivateAudioInterfaceAsyncOperation)),
    ]

    handler = _ActivationHandler()
    handler_ptr = handler.QueryInterface(IActivateAudioInterfaceCompletionHandler)
    operation = POINTER(IActivateAudioInterfaceAsyncOperation)()
    activate(
        VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
        byref(IAudioClient._iid_),
        byref(prop),
        handler_ptr,
        byref(operation),
    )
    if not handler.done.wait(timeout):
        raise RuntimeError("Windows did not finish opening the app's audio stream.")

    activate_hr = c_long()
    unknown = c_void_p()
    operation.GetActivateResult(byref(activate_hr), byref(unknown))
    if activate_hr.value < 0 or not unknown.value:
        raise COMError(activate_hr.value, "Could not open the app's audio stream", None)
    punk = cast(unknown, POINTER(IUnknown))
    return punk.QueryInterface(IAudioClient)


# ---------------------------------------------------------- format handling


def _pcm16_format(channels: int, rate: int = TARGET_RATE) -> WAVEFORMATEX:
    fmt = WAVEFORMATEX()
    fmt.wFormatTag = WAVE_FORMAT_PCM
    fmt.nChannels = channels
    fmt.nSamplesPerSec = rate
    fmt.wBitsPerSample = 16
    fmt.nBlockAlign = channels * SAMPLE_WIDTH
    fmt.nAvgBytesPerSec = rate * fmt.nBlockAlign
    fmt.cbSize = 0
    return fmt


@dataclass
class _MixFormat:
    channels: int
    rate: int
    bits: int
    is_float: bool
    block_align: int


def _read_mix_format(client) -> tuple[_MixFormat, c_void_p]:
    """The device's shared-mode format. Caller frees the pointer."""
    raw = c_void_p()
    client.GetMixFormat(byref(raw))
    base = WAVEFORMATEX.from_address(raw.value)
    is_float = base.wFormatTag == WAVE_FORMAT_IEEE_FLOAT
    if base.wFormatTag == WAVE_FORMAT_EXTENSIBLE and base.cbSize >= 22:
        ext = WAVEFORMATEXTENSIBLE.from_address(raw.value)
        is_float = ext.SubFormat == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
    mix = _MixFormat(
        channels=base.nChannels,
        rate=base.nSamplesPerSec,
        bits=base.wBitsPerSample,
        is_float=is_float,
        block_align=base.nBlockAlign,
    )
    return mix, raw


def _converter_for(mix: _MixFormat):
    """A function turning raw mix-format bytes into int16 bytes, and the
    channel count it produces (stereo or mono; surround is folded down)."""
    out_channels = mix.channels if mix.channels <= 2 else 2

    def to_float(data: bytes) -> np.ndarray:
        if mix.is_float and mix.bits == 32:
            samples = np.frombuffer(data, dtype="<f4")
        elif mix.bits == 16:
            samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
        elif mix.bits == 32:
            samples = np.frombuffer(data, dtype="<i4").astype(np.float32) / 2147483648.0
        elif mix.bits == 24:
            raw = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3)
            ints = (
                raw[:, 0].astype(np.int32)
                | (raw[:, 1].astype(np.int32) << 8)
                | (raw[:, 2].astype(np.int32) << 16)
            )
            ints = np.where(ints & 0x800000, ints - 0x1000000, ints)
            samples = ints.astype(np.float32) / 8388608.0
        else:
            raise RuntimeError(f"Unsupported audio format: {mix.bits}-bit")
        return samples.reshape(-1, mix.channels)

    def convert(data: bytes) -> bytes:
        frames = to_float(data)
        if mix.channels > 2:
            # Front left/right plus the centre channel, where film and meeting
            # dialogue usually sits; the rest is mostly ambience.
            left, right = frames[:, 0], frames[:, 1]
            centre = frames[:, 2] * 0.7071
            frames = np.stack([left + centre, right + centre], axis=1) * 0.7
        return (np.clip(frames, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()

    return convert, out_channels


# ------------------------------------------------------------------ stream


class CaptureStream:
    """An open, started capture. Call read() in a loop, then close()."""

    def __init__(
        self,
        client,
        sample_rate: int,
        channels: int,
        native_block_align: int,
        converter=None,
        fill_gaps: bool = False,
    ) -> None:
        self._client = client
        self.sample_rate = sample_rate
        self.channels = channels
        self.block_align = channels * SAMPLE_WIDTH
        self._native_block_align = native_block_align
        self._converter = converter
        self._fill_gaps = fill_gaps
        self._event = _kernel32.CreateEventW(None, False, False, None)
        if not self._event:
            raise ctypes.WinError(ctypes.get_last_error())
        client.SetEventHandle(self._event)
        raw = c_void_p()
        client.GetService(byref(IAudioCaptureClient._iid_), byref(raw))
        self._capture = cast(raw, POINTER(IAudioCaptureClient))
        self._frames_out = 0
        self._start_qpc = 0
        # Gaps shorter than this are left alone. Endpoint loopback sends
        # nothing at all while nothing is playing; anything shorter than this
        # is clock jitter or drift, and padding it would add audible clicks.
        self._gap_threshold = int(sample_rate * 0.3)
        self.discontinuities = 0

    def start(self) -> None:
        self._start_qpc = qpc_now_100ns()
        self._client.Start()

    @property
    def frames_written(self) -> int:
        return self._frames_out

    def read(self, timeout_ms: int = 100) -> list[bytes]:
        """Wait for audio and return whatever is available as int16 chunks.

        Returns an empty list when nothing arrived in time - loopback of a
        silent device delivers nothing at all, which is why the timeout exists
        and why gaps are padded from the packet timestamps.
        """
        _kernel32.WaitForSingleObject(self._event, timeout_ms)
        chunks: list[bytes] = []
        packet = c_uint32()
        data = c_void_p()
        frames = c_uint32()
        flags = DWORD()
        device_pos = c_uint64()
        qpc_pos = c_uint64()
        while True:
            self._capture.GetNextPacketSize(byref(packet))
            if packet.value == 0:
                break
            self._capture.GetBuffer(
                byref(data), byref(frames), byref(flags), byref(device_pos), byref(qpc_pos)
            )
            count = frames.value
            try:
                if flags.value & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY:
                    self.discontinuities += 1
                if self._fill_gaps and not flags.value & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR:
                    gap = self._gap_before(qpc_pos.value)
                    if gap:
                        chunks.append(bytes(gap * self.block_align))
                        self._frames_out += gap
                if flags.value & AUDCLNT_BUFFERFLAGS_SILENT or not data.value:
                    chunk = bytes(count * self.block_align)
                else:
                    chunk = string_at(data.value, count * self._native_block_align)
                    if self._converter is not None:
                        chunk = self._converter(chunk)
            finally:
                self._capture.ReleaseBuffer(count)
            chunks.append(chunk)
            self._frames_out += count
        return chunks

    def _gap_before(self, packet_qpc: int) -> int:
        """Frames of silence missing before a packet stamped at packet_qpc."""
        offset = packet_qpc - self._start_qpc
        # Ignore timestamps that are plainly not on the same clock.
        if offset <= 0 or offset > qpc_now_100ns() - self._start_qpc + REFTIMES_PER_SEC:
            return 0
        expected = offset * self.sample_rate // REFTIMES_PER_SEC
        missing = expected - self._frames_out
        return int(missing) if missing > self._gap_threshold else 0

    def close(self) -> None:
        try:
            self._client.Stop()
        except COMError:
            pass
        if self._event:
            _kernel32.CloseHandle(self._event)
            self._event = None
        self._capture = None
        self._client = None


def _initialize(client, fmt_ptr, flags: int) -> None:
    client.Initialize(
        AUDCLNT_SHAREMODE_SHARED, flags, BUFFER_DURATION, 0, fmt_ptr, None
    )


def open_capture(kind: str, device_id: str = "", pid: int = 0) -> CaptureStream:
    """Open and start a capture stream. kind is 'mic', 'system' or 'app'."""
    converted = (
        AUDCLNT_STREAMFLAGS_EVENTCALLBACK
        | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
        | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
    )

    if kind == "app":
        if not process_loopback_supported():
            raise RuntimeError("Recording a single app needs Windows 11.")
        client = _activate_process_loopback(pid)
        fmt = _pcm16_format(2)
        _initialize(client, byref(fmt), converted | AUDCLNT_STREAMFLAGS_LOOPBACK)
        stream = CaptureStream(client, TARGET_RATE, 2, fmt.nBlockAlign, fill_gaps=True)
        stream.start()
        return stream

    if kind == "mic":
        flow, loopback, channels = E_CAPTURE, 0, 1
    elif kind == "system":
        flow, loopback, channels = E_RENDER, AUDCLNT_STREAMFLAGS_LOOPBACK, 2
    else:
        raise ValueError(f"Unknown source kind: {kind}")

    device = _get_device(flow, device_id)
    client = _activate_client(device)
    fmt = _pcm16_format(channels)
    try:
        _initialize(client, byref(fmt), converted | loopback)
        stream = CaptureStream(
            client, TARGET_RATE, channels, fmt.nBlockAlign, fill_gaps=bool(loopback)
        )
    except COMError:
        # Some drivers refuse a converted stream. A client cannot be
        # initialised twice, so start again with a fresh one in the device's
        # own format and convert here instead.
        client = _activate_client(device)
        mix, raw = _read_mix_format(client)
        try:
            _initialize(client, raw, AUDCLNT_STREAMFLAGS_EVENTCALLBACK | loopback)
        finally:
            _ole32.CoTaskMemFree(raw)
        convert, out_channels = _converter_for(mix)
        stream = CaptureStream(
            client, mix.rate, out_channels, mix.block_align,
            converter=convert, fill_gaps=bool(loopback),
        )
    stream.start()
    return stream


def describe_error(error: BaseException) -> str:
    """A sentence a user can act on, for the common failures."""
    code = hresult_of(error)
    if code == AUDCLNT_E_DEVICE_INVALIDATED:
        return "The audio device was unplugged or changed."
    if code == AUDCLNT_E_SERVICE_NOT_RUNNING:
        return "The Windows Audio service is not running."
    if code == E_ACCESSDENIED:
        return (
            "Windows blocked access to the microphone. Allow desktop apps to use "
            "it under Settings → Privacy & security → Microphone."
        )
    if code:
        return f"{error} (0x{code:08X})"
    return str(error)

import threading
import time
from collections import deque
import numpy as np
import sounddevice as sd
from rnnoise_native import create, process_mono_frame, process_mono_frame_float, destroy, FRAME_SIZE, SAMPLE_RATE

import ctypes
from ctypes import wintypes, HRESULT, POINTER, c_void_p, c_wchar_p, byref, c_ushort, Structure

try:
    ole32 = ctypes.windll.ole32
    ole32.CoTaskMemFree.argtypes = [c_void_p]
    ole32.CoTaskMemFree.restype = None

    class GUID(Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", wintypes.BYTE * 8)
        ]
        def __init__(self, l, w1, w2, b1, b2, b3, b4, b5, b6, b7, b8):
            self.Data1 = l
            self.Data2 = w1
            self.Data3 = w2
            self.Data4 = (wintypes.BYTE * 8)(b1, b2, b3, b4, b5, b6, b7, b8)

    class PROPERTYKEY(Structure):
        _fields_ = [
            ("fmtid", GUID),
            ("pid", wintypes.DWORD)
        ]

    class PROPVARIANT(Structure):
        _fields_ = [
            ("vt", c_ushort),
            ("wReserved1", wintypes.WORD),
            ("wReserved2", wintypes.WORD),
            ("wReserved3", wintypes.WORD),
            ("pwszVal", c_wchar_p)
        ]

    ole32.PropVariantClear.argtypes = [POINTER(PROPVARIANT)]
    ole32.PropVariantClear.restype = HRESULT

    CLSID_MMDeviceEnumerator = GUID(0xBCDE0395, 0xE52F, 0x467C, 0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E)
    IID_IMMDeviceEnumerator = GUID(0xA95664D2, 0x9614, 0x4F35, 0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6)
    PKEY_Device_FriendlyName = PROPERTYKEY(
        GUID(0xa45c254e, 0xdf1c, 0x4efd, 0x80, 0x20, 0x67, 0xd1, 0x46, 0xa8, 0x50, 0xe0), 14
    )

    def get_windows_default_playback():
        """Lấy real-time endpoint ID và tên thiết bị phát mặc định của Windows từ CoreAudio COM API"""
        try:
            ole32.CoInitialize(None)
        except Exception:
            pass
        pEnum = c_void_p()
        hr = ole32.CoCreateInstance(
            byref(CLSID_MMDeviceEnumerator), None, 1,
            byref(IID_IMMDeviceEnumerator), byref(pEnum)
        )
        if hr != 0 or not pEnum.value:
            return None, None
            
        try:
            vtable = ctypes.cast(ctypes.cast(pEnum, POINTER(c_void_p))[0], POINTER(c_void_p))
            GetDefaultAudioEndpoint = ctypes.WINFUNCTYPE(HRESULT, c_void_p, wintypes.DWORD, wintypes.DWORD, POINTER(c_void_p))(vtable[4])
            
            pDevice = c_void_p()
            hr = GetDefaultAudioEndpoint(pEnum, 0, 0, byref(pDevice)) # eRender=0, eConsole=0
            if hr != 0 or not pDevice.value:
                return None, None
                
            try:
                dev_vtable = ctypes.cast(ctypes.cast(pDevice, POINTER(c_void_p))[0], POINTER(c_void_p))
                GetId = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(c_void_p))(dev_vtable[5])
                pStrId = c_void_p()
                endpoint_id = None
                if GetId(pDevice, byref(pStrId)) == 0 and pStrId.value:
                    try:
                        endpoint_id = ctypes.wstring_at(pStrId.value)
                    finally:
                        ole32.CoTaskMemFree(pStrId)

                OpenPropertyStore = ctypes.WINFUNCTYPE(HRESULT, c_void_p, wintypes.DWORD, POINTER(c_void_p))(dev_vtable[4])
                pStore = c_void_p()
                hr = OpenPropertyStore(pDevice, 0, byref(pStore))
                friendly_name = None
                if hr == 0 and pStore.value:
                    try:
                        store_vtable = ctypes.cast(ctypes.cast(pStore, POINTER(c_void_p))[0], POINTER(c_void_p))
                        GetValue = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(PROPERTYKEY), POINTER(PROPVARIANT))(store_vtable[5])
                        pv = PROPVARIANT()
                        try:
                            hr = GetValue(pStore, byref(PKEY_Device_FriendlyName), byref(pv))
                            if hr == 0 and pv.vt == 31 and pv.pwszVal:
                                friendly_name = pv.pwszVal
                        finally:
                            ole32.PropVariantClear(byref(pv))
                    finally:
                        Release_store = ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(store_vtable[2])
                        Release_store(pStore)
                        
                return endpoint_id, friendly_name
            finally:
                Release_dev = ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(dev_vtable[2])
                Release_dev(pDevice)
        finally:
            Release_enum = ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(vtable[2])
            Release_enum(pEnum)

    def get_audio_endpoints_fingerprint():
        """Lấy danh sách ID các endpoint Render đang Active từ Windows CoreAudio COM để phát hiện cắm/rút tai nghe thời gian thực"""
        try:
            ole32.CoInitialize(None)
        except Exception:
            pass
        pEnum = c_void_p()
        hr = ole32.CoCreateInstance(
            byref(CLSID_MMDeviceEnumerator), None, 1,
            byref(IID_IMMDeviceEnumerator), byref(pEnum)
        )
        if hr != 0 or not pEnum.value:
            return ()
        try:
            vtable = ctypes.cast(ctypes.cast(pEnum, POINTER(c_void_p))[0], POINTER(c_void_p))
            EnumAudioEndpoints = ctypes.WINFUNCTYPE(HRESULT, c_void_p, wintypes.DWORD, wintypes.DWORD, POINTER(c_void_p))(vtable[3])
            pCol = c_void_p()
            hr = EnumAudioEndpoints(pEnum, 0, 1, byref(pCol)) # eRender=0, DEVICE_STATE_ACTIVE=1
            if hr != 0 or not pCol.value:
                return ()
            try:
                col_vtable = ctypes.cast(ctypes.cast(pCol, POINTER(c_void_p))[0], POINTER(c_void_p))
                GetCount = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(wintypes.UINT))(col_vtable[3])
                Item = ctypes.WINFUNCTYPE(HRESULT, c_void_p, wintypes.UINT, POINTER(c_void_p))(col_vtable[4])
                count = wintypes.UINT()
                GetCount(pCol, byref(count))
                ids = []
                for i in range(count.value):
                    pDev = c_void_p()
                    if Item(pCol, i, byref(pDev)) == 0 and pDev.value:
                        try:
                            dev_vtable = ctypes.cast(ctypes.cast(pDev, POINTER(c_void_p))[0], POINTER(c_void_p))
                            GetId = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(c_void_p))(dev_vtable[5])
                            pId = c_void_p()
                            if GetId(pDev, byref(pId)) == 0 and pId.value:
                                try:
                                    ids.append(ctypes.wstring_at(pId.value))
                                finally:
                                    ole32.CoTaskMemFree(pId)
                        finally:
                            Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(dev_vtable[2])
                            Release(pDev)
                return tuple(sorted(ids))
            finally:
                Release_col = ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(col_vtable[2])
                Release_col(pCol)
        finally:
            Release_enum = ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(vtable[2])
            Release_enum(pEnum)
except Exception:
    def get_windows_default_playback():
        return None, None
    def get_audio_endpoints_fingerprint():
        return ()

def find_sd_output_device_by_name(name, preferred_hostapi=2, exclude_virtual=True):
    """Tìm sounddevice ID theo tên thiết bị từ cache hiện tại (KHÔNG gọi sd._terminate() để tránh làm sập stream đang chạy)."""
    if not name:
        return None
    name_clean = name.strip().lower()
    _virt = ("cable", "line 1", "virtual audio")
    try:
        devices = sd.query_devices()
        # Thử tìm cùng hostapi được ưu tiên
        if preferred_hostapi is not None:
            for idx, d in enumerate(devices):
                if d['max_output_channels'] > 0 and d['hostapi'] == preferred_hostapi:
                    d_name = d['name'].strip().lower()
                    if exclude_virtual and any(v in d_name for v in _virt):
                        continue
                    if d_name == name_clean or d_name in name_clean or name_clean in d_name:
                        return idx
        # Tìm trên bất kỳ hostapi nào (bỏ qua WDM-KS)
        hostapis = sd.query_hostapis()
        for idx, d in enumerate(devices):
            if d['max_output_channels'] > 0:
                if 'wdm-ks' in hostapis[d['hostapi']]['name'].lower():
                    continue
                d_name = d['name'].strip().lower()
                if exclude_virtual and any(v in d_name for v in _virt):
                    continue
                if d_name == name_clean or d_name in name_clean or name_clean in d_name:
                    return idx
    except Exception:
        pass
    return None

class AudioRingBuffer:
    """Bộ đệm vòng (Ring Buffer) dùng NumPy mảng liên tục bộ nhớ C,
    thay thế hoàn toàn Python deque và for-loop để đạt 0% CPU, độ trễ tối ưu,
    không sinh rác (zero-garbage-collection), chống giật lag và gián đoạn âm thanh.
    """
    def __init__(self, capacity=19200, channels=2):
        self.capacity = capacity
        self.channels = channels
        if channels == 1:
            self.buffer = np.zeros(capacity, dtype=np.float32)
        else:
            self.buffer = np.zeros((capacity, channels), dtype=np.float32)
        self.write_idx = 0
        self.read_idx = 0
        self.available = 0
        self.lock = threading.Lock()

    def write(self, data: np.ndarray):
        with self.lock:
            n = len(data)
            if n == 0:
                return
            if n > self.capacity:
                data = data[-self.capacity:]
                n = self.capacity
            
            space = self.capacity - self.write_idx
            if n <= space:
                self.buffer[self.write_idx:self.write_idx + n] = data
            else:
                self.buffer[self.write_idx:] = data[:space]
                self.buffer[:n - space] = data[space:]
            self.write_idx = (self.write_idx + n) % self.capacity
            self.available += n
            
            # Bù trừ trôi nhịp đồng hồ phần cứng (Clock Drift) khi chạy 24/7 liên tục:
            # Giữ buffer tối đa ~80ms (3840 mẫu) để chống drop frame và triệt tiêu tiếng rè lách tách
            max_drift_threshold = 3840
            if self.available > max_drift_threshold:
                excess = self.available - max_drift_threshold
                self.read_idx = (self.read_idx + excess) % self.capacity
                self.available = max_drift_threshold

    def read(self, out: np.ndarray, num_frames: int) -> int:
        with self.lock:
            to_read = min(num_frames, self.available)
            if to_read == 0:
                out.fill(0)
                return 0
            
            space = self.capacity - self.read_idx
            if to_read <= space:
                out[:to_read] = self.buffer[self.read_idx:self.read_idx + to_read]
            else:
                out[:space] = self.buffer[self.read_idx:]
                out[space:to_read] = self.buffer[:to_read - space]
            if to_read < num_frames:
                out[to_read:].fill(0)
            self.read_idx = (self.read_idx + to_read) % self.capacity
            self.available -= to_read
            return to_read

    def clear(self):
        with self.lock:
            self.buffer.fill(0)
            self.write_idx = 0
            self.read_idx = 0
            self.available = 0

class AudioEngine:
    def __init__(self):
        self.sample_rate = SAMPLE_RATE  # 48000 Hz
        self.frame_size = FRAME_SIZE    # 480 samples = 10ms
        self.is_running = False
        
        # Cấu hình lọc âm và Proximity Noise Gate theo cự ly
        self.denoise_enabled = True
        self.noise_gate_threshold = 0.008  # Ngưỡng âm lượng tối thiểu (RMS) chuẩn cho mic gần
        self.vad_threshold = 0.28          # Ngưỡng tin cậy giọng nói AI (0.0 -> 1.0)
        self.gain = 1.0                    # Tăng/giảm âm lượng đầu ra (1.0 = 100%)
        
        # Trạng thái Noise Gate Envelope mượt mà (chống bụp rè, ngắt sạch tiếng ồn & TikTok xa)
        self.gate_gain = 0.0               # Hệ số mở mic mượt mà [0.0 = im lặng, 1.0 = thông giọng]
        self.gate_hold_counter = 0         # Bộ đếm giữ mic mở sau câu nói
        self.gate_hold_frames = 60         # 60 frames * 10ms = 600ms hold (giữ nhịp thở, không ngắt cụt câu)
        
        # Bộ lọc Infrasonic / Sub-bass 40Hz cắt sạch tiếng rung bàn, tiếng gió mic mà giữ trọn 100% âm sắc tự nhiên của giọng nói
        self.hp_alpha = float(1.0 / (1.0 + 2.0 * np.pi * 40.0 / self.sample_rate))
        self.hp_px = 0.0
        self.hp_py = 0.0
        self._hp_pow = self.hp_alpha ** np.arange(1, self.frame_size + 1, dtype=np.float64)
        self._hp_inv_pow = 1.0 / self._hp_pow
        self._hp_d = np.empty(self.frame_size, dtype=np.float64)
        self._zero_frame = np.zeros(self.frame_size, dtype=np.float32)
        self._web_chunk_buf = np.zeros(self.frame_size, dtype=np.float32)
        self._web_mono_tmp = np.zeros((self.frame_size, 2), dtype=np.float32)

        # RNNoise C pointer
        self.rnnoise_state = None
        
        # Audio Devices
        self.input_device_id = None
        self.output_device_id = None
        self.headphone_device_id = None  # Tai nghe / Loa thật của bạn để nghe nhạc

        # Web / Youtube / Browser Pass-Through (2 Kênh A & B Chống Vọng Tuyệt Đối)
        self.web_passthrough_enabled = False
        self.web_input_stream = None     # Stream thu âm từ Cáp A (Line 1)
        self.web_output_stream = None    # Stream phát ra tai nghe / loa thật
        self.headphone_music_enabled = True # Bật/tắt nghe nhạc ở tai nghe của bạn (độc lập với Discord)
        self.headphone_music_volume = 0.5 # Âm lượng nhạc phát ra tai bạn
        self.web_to_mic_volume = 0.5     # Âm lượng nhạc trộn vào mic cho bạn bè nghe
        self.web_music_to_mic = False    # Mặc định KHÔNG tự động trộn vào mic Discord/Game (chỉ bật khi người dùng chủ động tích)
        
        # Bộ đệm vòng Ring Buffer hiệu năng cao, C-array memory contiguous, 0% CPU, zero-allocations
        self.web_music_buffer = AudioRingBuffer(capacity=9600, channels=1)
        self.web_hp_buffer = AudioRingBuffer(capacity=9600, channels=2)
        self.web_in_dev_id = None
        self.web_out_dev_id = None
        self.web_req_out_dev_id = None
        
        # Auto-Ducking / Voice Priority (Ưu tiên giọng nói, tự hạ nhạc khi bạn nói)
        self.auto_ducking_enabled = False # Mặc định tắt để âm thanh nhạc luôn thông suốt, không bị bóp nghẽn
        self.ducking_factor = 0.50        # Khi nói thật sự rõ ràng, nhạc chỉ giảm 50%
        self.current_ducking_gain = 1.0   # Mức âm lượng ducking hiện tại (smooth interpolation)
        self.voice_hold_counter = 0      # Bộ đếm giữ ducking sau khi dứt câu

        
        # Volume meter / UI callbacks
        self.input_level = 0.0
        self.output_level = 0.0
        self.speech_prob = 0.0
        self.on_meter_update = None  # Callback (input_lvl, output_lvl, speech_prob)
        
        # Mute mic gốc & TTS Virtual Mic Queue
        self.mute_mic_to_output = False
        self.tts_mic_queue = deque()
        self.tts_lock = threading.Lock()
        self._tts_current_chunk = None
        self._tts_current_pos = 0
        self.tts_volume = 1.0
        self.tts_playing = False
        
        # Streams
        self.stream = None
        self._lock = threading.Lock()
        
    def get_devices(self):
        """Lấy danh sách thiết bị input và output khả dụng, ưu tiên WASAPI và MME để loại bỏ thiết bị trùng lặp"""
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        
        # Tìm WASAPI (chuẩn hiện đại, độ trễ thấp nhất và sạch nhất trên Windows)
        wasapi_id = None
        mme_id = None
        for i, h in enumerate(hostapis):
            if 'wasapi' in h['name'].lower():
                wasapi_id = i
            elif 'mme' in h['name'].lower():
                mme_id = i
                
        # Ưu tiên lấy WASAPI. Nếu không có hoặc thiếu thiết bị thì fallback sang MME
        target_api = wasapi_id if wasapi_id is not None else mme_id
        
        input_devices = []
        output_devices = []
        seen_inputs = set()
        seen_outputs = set()
        
        # Lần 1: Lấy các thiết bị thuộc target_api (WASAPI)
        for idx, dev in enumerate(devices):
            if target_api is not None and dev['hostapi'] != target_api:
                continue
                
            name = dev['name']
            if isinstance(name, bytes):
                try:
                    name = name.decode('utf-8')
                except Exception:
                    name = name.decode('latin1', errors='ignore')
            # Làm sạch các ký tự đặc biệt như trademark Intel®
            clean_name = name.encode('ascii', errors='ignore').decode('ascii').strip()
            # Xóa khoảng trắng thừa
            clean_name = " ".join(clean_name.split())
            
            if dev['max_input_channels'] > 0 and clean_name not in seen_inputs:
                seen_inputs.add(clean_name)
                input_devices.append({
                    'id': idx,
                    'name': clean_name,
                    'channels': dev['max_input_channels'],
                    'samplerate': dev['default_samplerate']
                })
                
            if dev['max_output_channels'] > 0 and clean_name not in seen_outputs:
                seen_outputs.add(clean_name)
                output_devices.append({
                    'id': idx,
                    'name': clean_name,
                    'channels': dev['max_output_channels'],
                    'samplerate': dev['default_samplerate']
                })
                
        # Nếu danh sách trống hoặc người dùng vừa cài thêm driver (ví dụ CABLE ở MME), duyệt bổ sung nếu chưa có
        if len(input_devices) == 0 or len(output_devices) == 0:
            for idx, dev in enumerate(devices):
                # Bỏ qua WDM-KS nội bộ driver
                if 'wdm-ks' in hostapis[dev['hostapi']]['name'].lower():
                    continue
                name = dev['name']
                if isinstance(name, bytes):
                    try:
                        name = name.decode('utf-8')
                    except Exception:
                        name = name.decode('latin1', errors='ignore')
                clean_name = name.encode('ascii', errors='ignore').decode('ascii').strip()
                clean_name = " ".join(clean_name.split())
                if dev['max_input_channels'] > 0 and clean_name not in seen_inputs:
                    seen_inputs.add(clean_name)
                    input_devices.append({'id': idx, 'name': clean_name, 'channels': dev['max_input_channels'], 'samplerate': dev['default_samplerate']})
                if dev['max_output_channels'] > 0 and clean_name not in seen_outputs:
                    seen_outputs.add(clean_name)
                    output_devices.append({'id': idx, 'name': clean_name, 'channels': dev['max_output_channels'], 'samplerate': dev['default_samplerate']})
                    
        return input_devices, output_devices

    @staticmethod
    def _find_mme_device_pair(input_device_id, output_device_id):
        """Tìm cặp thiết bị tương ứng trên MME để Windows tự resample (vd: tai nghe Bluetooth 16kHz)."""
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        mme_id = next((i for i, h in enumerate(hostapis) if 'mme' in h['name'].lower()), None)
        if mme_id is None:
            return None, None

        def _match_mme(orig_id, is_input):
            if orig_id is None or not (0 <= orig_id < len(devices)):
                return None
            orig_name = str(devices[orig_id]['name']).strip().lower()
            chan_key = 'max_input_channels' if is_input else 'max_output_channels'
            for idx, dev in enumerate(devices):
                if dev['hostapi'] != mme_id or dev[chan_key] <= 0:
                    continue
                cand = str(dev['name']).strip().lower()
                if cand == orig_name or cand in orig_name or orig_name in cand:
                    return idx
            return None

        return _match_mme(input_device_id, True), _match_mme(output_device_id, False)

    @staticmethod
    def _find_mme_output_device(orig_id):
        """Tìm thiết bị Output tương ứng trên MME để Windows tự resample khi WASAPI từ chối 48kHz (vd: loa/Bluetooth 44.1kHz)."""
        try:
            devices = sd.query_devices()
            hostapis = sd.query_hostapis()
            mme_id = next((i for i, h in enumerate(hostapis) if 'mme' in h['name'].lower()), None)
            if mme_id is None or orig_id is None or not (0 <= orig_id < len(devices)):
                return None
            orig_name = str(devices[orig_id]['name']).strip().lower()
            for idx, dev in enumerate(devices):
                if dev['hostapi'] != mme_id or dev['max_output_channels'] <= 0:
                    continue
                cand = str(dev['name']).strip().lower()
                if cand == orig_name or cand in orig_name or orig_name in cand:
                    return idx
        except Exception:
            pass
        return None

    def start(self, input_device_id=None, output_device_id=None):
        """Bắt đầu luồng lọc âm thời gian thực với chế độ phục hồi tự động"""
        if self.is_running:
            self.stop()
            
        with self._lock:
            self.input_device_id = input_device_id
            self.output_device_id = output_device_id
            self.hp_px = 0.0
            self.hp_py = 0.0
            self.gate_gain = 0.0
            self.gate_hold_counter = 0
            self.mute_mic_to_output = False
            
            # Tạo state RNNoise mới
            self.rnnoise_state = create()
            self.is_running = True
            
            # Khởi tạo Stream Duplex (thử độ trễ thấp trước, nếu driver kén thì fallback sang chuẩn an toàn)
            try:
                self.stream = sd.Stream(
                    samplerate=self.sample_rate,
                    blocksize=self.frame_size,
                    device=(self.input_device_id, self.output_device_id),
                    channels=(1, 1),
                    dtype=np.float32,
                    callback=self._audio_callback,
                    latency='low'
                )
                self.stream.start()
                return True, "Khởi động Audio Stream thành công!"
            except Exception as e_low:
                try:
                    self.stream = sd.Stream(
                        samplerate=self.sample_rate,
                        blocksize=self.frame_size,
                        device=(self.input_device_id, self.output_device_id),
                        channels=(1, 1),
                        dtype=np.float32,
                        callback=self._audio_callback,
                        latency='high'
                    )
                    self.stream.start()
                    return True, "Khởi động Audio Stream thành công (Safe Mode)!"
                except Exception as e:
                    mme_in, mme_out = self._find_mme_device_pair(self.input_device_id, self.output_device_id)
                    if mme_in is not None and mme_out is not None and (mme_in, mme_out) != (self.input_device_id, self.output_device_id):
                        try:
                            self.stream = sd.Stream(
                                samplerate=self.sample_rate,
                                blocksize=self.frame_size,
                                device=(mme_in, mme_out),
                                channels=(1, 1),
                                dtype=np.float32,
                                callback=self._audio_callback,
                                latency='high'
                            )
                            self.stream.start()
                            return True, "Khởi động Audio Stream thành công (MME Resample)!"
                        except Exception as e_mme:
                            e = e_mme
                    self.is_running = False
                    if self.rnnoise_state:
                        destroy(self.rnnoise_state)
                        self.rnnoise_state = None
                    return False, f"Lỗi khởi động thiết bị: {str(e)}"

    def stop(self):
        """Dừng luồng mic lọc âm (KHÔNG tắt luồng nhạc tai nghe để bạn nghe nhạc liên tục không bị ngắt quãng)"""
        with self._lock:
            self.is_running = False
            if self.stream:
                try:
                    self.stream.stop()
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None

            if self.rnnoise_state:
                try:
                    destroy(self.rnnoise_state)
                except Exception:
                    pass
                self.rnnoise_state = None

        self.mute_mic_to_output = False
        self.stop_tts()

    def play_tts_to_mic(self, audio_48k: np.ndarray, volume: float = None):
        """Đưa luồng âm thanh TTS 48kHz mono float32 vào hàng đợi phát ra Mic ảo (CABLE Input)."""
        if audio_48k is None or len(audio_48k) == 0:
            return
        chunk = np.ascontiguousarray(np.clip(np.asarray(audio_48k, dtype=np.float32).reshape(-1), -1.0, 1.0))
        with self.tts_lock:
            if volume is not None:
                self.tts_volume = float(np.clip(volume, 0.0, 2.0))
            self.tts_mic_queue.append(chunk)
            self.tts_playing = True

    def stop_tts(self):
        """Dừng phát TTS ra mic ảo và xóa hàng đợi."""
        with self.tts_lock:
            self.tts_mic_queue.clear()
            self._tts_current_chunk = None
            self._tts_current_pos = 0
            self.tts_playing = False

    def is_tts_playing(self) -> bool:
        return self.tts_playing

    def play_preview_to_headphone(self, audio_48k: np.ndarray, volume: float = 0.75):
        """Phát âm thanh nghe thử trực tiếp ra thiết bị loa/tai nghe mặc định đang bật của Windows."""
        if audio_48k is None or len(audio_48k) == 0:
            return
        scaled = np.clip(np.asarray(audio_48k, dtype=np.float32).reshape(-1) * float(np.clip(volume, 0.0, 1.5)), -1.0, 1.0)
        dev_id = None
        out_ch = 2
        dev_sr = self.sample_rate
        try:
            _, def_name = get_windows_default_playback()
            if def_name:
                dev_id = find_sd_output_device_by_name(def_name, preferred_hostapi=2)
            if dev_id is not None:
                info = sd.query_devices(dev_id)
                out_ch = min(2, max(1, int(info.get("max_output_channels", 2))))
                dev_sr = int(info.get("default_samplerate", self.sample_rate))
        except Exception:
            dev_id = None

        play_mono = scaled
        if dev_sr != self.sample_rate and dev_sr > 0:
            try:
                import soxr
                play_mono = soxr.resample(scaled, self.sample_rate, dev_sr).astype(np.float32)
            except Exception:
                dev_sr = self.sample_rate

        play_arr = np.column_stack((play_mono, play_mono)) if out_ch >= 2 else play_mono
        try:
            sd.stop()
        except Exception:
            pass
        try:
            if dev_id is not None:
                sd.play(play_arr, dev_sr, device=dev_id)
            else:
                sd.play(play_arr, dev_sr)
        except Exception:
            try:
                sd.play(play_mono, self.sample_rate)
            except Exception:
                pass

    def _pop_tts_frames(self, frames: int):
        """Lấy chính xác `frames` mẫu TTS từ hàng đợi một cách thread-safe trong audio callback."""
        with self.tts_lock:
            if self._tts_current_chunk is None and not self.tts_mic_queue:
                self.tts_playing = False
                return None

            out = np.zeros(frames, dtype=np.float32)
            filled = 0
            while filled < frames:
                if self._tts_current_chunk is None:
                    if not self.tts_mic_queue:
                        break
                    self._tts_current_chunk = self.tts_mic_queue.popleft()
                    self._tts_current_pos = 0

                avail = len(self._tts_current_chunk) - self._tts_current_pos
                take = min(frames - filled, avail)
                out[filled:filled + take] = self._tts_current_chunk[self._tts_current_pos:self._tts_current_pos + take]
                filled += take
                self._tts_current_pos += take

                if self._tts_current_pos >= len(self._tts_current_chunk):
                    self._tts_current_chunk = None
                    self._tts_current_pos = 0

            if self._tts_current_chunk is None and not self.tts_mic_queue:
                self.tts_playing = False
            return out

    def start_web_passthrough(self, cable_output_id, headphone_id):
        """Bật chế độ phát nhạc từ Web/Youtube ra tai nghe / loa ngoài (Kênh A)"""
        self.stop_web_passthrough()
        # Nghỉ 60ms để Windows WASAPI giải phóng handle endpoint cũ
        time.sleep(0.06)

        if cable_output_id is None:
            return False, "Thiếu thiết bị nhận nhạc Line 1"
        try:
            cable_info = sd.query_devices(cable_output_id)
            cable_hostapi = cable_info['hostapi']
            hostapi_info = sd.query_hostapis(cable_hostapi)

            # Hỗ trợ chế độ "default" (tự động theo thiết bị mặc định của Windows thời gian thực)
            _virt = ("cable", "line 1", "virtual")
            if headphone_id == "default" or headphone_id is None:
                actual_out_id = None
                _, def_name = get_windows_default_playback()
                if def_name:
                    actual_out_id = find_sd_output_device_by_name(
                        def_name, preferred_hostapi=cable_hostapi, exclude_virtual=True
                    )

                if actual_out_id is None or actual_out_id < 0:
                    try:
                        d_id = hostapi_info.get('default_output_device', -1)
                        if d_id is not None and d_id >= 0:
                            d_low = sd.query_devices(d_id)['name'].strip().lower()
                            if not any(v in d_low for v in _virt):
                                actual_out_id = d_id
                    except Exception:
                        pass
                if actual_out_id is None or actual_out_id < 0:
                    # Tìm thiết bị phát vật lý đầu tiên (tuyệt đối không fallback nhầm sang cáp ảo Line 1 / CABLE Input)
                    try:
                        all_devs = sd.query_devices()
                        all_apis = sd.query_hostapis()
                        for d_idx in hostapi_info.get('devices', []):
                            d = all_devs[d_idx]
                            if d['max_output_channels'] > 0 and not any(v in d['name'].lower() for v in _virt):
                                actual_out_id = d_idx
                                break
                        if actual_out_id is None or actual_out_id < 0:
                            for d_idx, d in enumerate(all_devs):
                                if 'wdm-ks' in all_apis[d['hostapi']]['name'].lower():
                                    continue
                                if d['max_output_channels'] > 0 and not any(v in d['name'].lower() for v in _virt):
                                    actual_out_id = d_idx
                                    break
                    except Exception:
                        actual_out_id = None
                if actual_out_id is None or actual_out_id < 0:
                    return False, "Không tìm thấy loa/tai nghe vật lý đang hoạt động"
            else:
                actual_out_id = headphone_id
                # Nếu headphone_id khác hostapi với cable_output_id, tìm thiết bị tương đương cùng hostapi
                try:
                    hp_info = sd.query_devices(headphone_id)
                    if hp_info['hostapi'] != cable_hostapi:
                        target_name = hp_info['name'].strip().lower()
                        for dev_idx in hostapi_info.get('devices', []):
                            dev = sd.query_devices(dev_idx)
                            if dev['max_output_channels'] > 0:
                                d_name = dev['name'].strip().lower()
                                if d_name in target_name or target_name in d_name:
                                    actual_out_id = dev_idx
                                    break
                except Exception:
                    pass

            in_info = sd.query_devices(cable_output_id)
            out_info = sd.query_devices(actual_out_id)
                
            in_ch = min(2, max(1, in_info.get('max_input_channels', 1)))
            out_ch = min(2, max(1, out_info.get('max_output_channels', 2)))
            
            self.web_in_dev_id = cable_output_id
            self.web_out_dev_id = actual_out_id
            self.web_req_out_dev_id = headphone_id
            self.web_passthrough_enabled = True
            
            # Sử dụng 2 Stream độc lập (Line 1 Input -> AudioRingBuffer -> Headphone Output)
            # Khắc phục triệt để hiện tượng Clock Drift, treo luồng hoặc gián đoạn khi dùng Duplex Stream giữa 2 thiết bị khác clock
            self.web_input_stream = sd.InputStream(
                samplerate=self.sample_rate,
                blocksize=self.frame_size,
                device=cable_output_id,
                channels=in_ch,
                dtype=np.float32,
                callback=self._web_in_callback,
                latency='high'
            )
            
            # Mở output stream ra tai nghe / loa với latency='high' chống rè (fallback MME nếu Bluetooth/loa ở 44.1kHz)
            if actual_out_id is not None and actual_out_id >= 0:
                try:
                    self.web_output_stream = sd.OutputStream(
                        samplerate=self.sample_rate,
                        blocksize=self.frame_size,
                        device=actual_out_id,
                        channels=out_ch,
                        dtype=np.float32,
                        callback=self._web_out_callback,
                        latency='high'
                    )
                    self.web_output_stream.start()
                except Exception:
                    try:
                        self.web_output_stream = sd.OutputStream(
                            samplerate=self.sample_rate,
                            blocksize=self.frame_size,
                            device=actual_out_id,
                            channels=out_ch,
                            dtype=np.float32,
                            callback=self._web_out_callback
                        )
                        self.web_output_stream.start()
                    except Exception:
                        mme_out_id = self._find_mme_output_device(actual_out_id)
                        if mme_out_id is None:
                            raise
                        mme_ch = min(2, max(1, sd.query_devices(mme_out_id).get('max_output_channels', 2)))
                        self.web_output_stream = sd.OutputStream(
                            samplerate=self.sample_rate,
                            blocksize=self.frame_size,
                            device=mme_out_id,
                            channels=mme_ch,
                            dtype=np.float32,
                            callback=self._web_out_callback,
                            latency='high'
                        )
                        self.web_output_stream.start()
                        self.web_out_dev_id = mme_out_id
                    
            self.web_input_stream.start()
            return True, "Đã kích hoạt chế độ nghe nhạc Web"
        except Exception as e:
            self.stop_web_passthrough()
            return False, f"Lỗi kết nối stream: {str(e)}"

    def stop_web_passthrough(self):
        """Dừng stream web pass-through"""
        self.web_passthrough_enabled = False
        self.web_in_dev_id = None
        self.web_out_dev_id = None
        self.web_req_out_dev_id = None

        if self.web_input_stream:
            try:
                self.web_input_stream.stop()
                self.web_input_stream.close()
            except Exception:
                pass
            self.web_input_stream = None
            
        if self.web_output_stream:
            try:
                self.web_output_stream.stop()
                self.web_output_stream.close()
            except Exception:
                pass
            self.web_output_stream = None
            
        self.web_music_buffer.clear()
        self.web_hp_buffer.clear()

    def _web_in_callback(self, indata, frames, time_info, status):
        try:
            if not self.web_passthrough_enabled:
                return
                
            if indata.shape[1] >= 2:
                stereo_chunk = indata[:, :2]
                mono_music = (indata[:, 0] + indata[:, 1]) * 0.5
            else:
                stereo_chunk = np.column_stack((indata[:, 0], indata[:, 0]))
                mono_music = indata[:, 0]
                
            if self.headphone_music_enabled:
                self.web_hp_buffer.write(stereo_chunk)
            else:
                self.web_hp_buffer.clear()
                    
            if self.web_music_to_mic:
                self.web_music_buffer.write(mono_music)
            else:
                self.web_music_buffer.clear()
        except Exception:
            pass

    def _web_out_callback(self, outdata, frames, time_info, status):
        try:
            if not self.web_passthrough_enabled or not self.headphone_music_enabled:
                outdata.fill(0)
                return
            hp_vol = self.headphone_music_volume
            if self.auto_ducking_enabled:
                hp_vol *= self.current_ducking_gain
                
            if outdata.shape[1] >= 2:
                self.web_hp_buffer.read(outdata, frames)
                outdata *= hp_vol
            else:
                temp = self._web_mono_tmp[:frames] if frames <= len(self._web_mono_tmp) else np.zeros((frames, 2), dtype=np.float32)
                self.web_hp_buffer.read(temp, frames)
                outdata[:, 0] = (temp[:, 0] + temp[:, 1]) * 0.5 * hp_vol
        except Exception:
            outdata.fill(0)

    def _audio_callback(self, indata, outdata, frames, time_info, status):
        """Callback xử lý từng khối 480 mẫu (10ms) của luồng âm thanh phát vào CABLE Input"""
        try:
            raw_frame = indata[:, 0]
            # Loại bỏ NaN/Inf và giới hạn biên độ an toàn
            in_frame = np.nan_to_num(raw_frame, nan=0.0, posinf=1.0, neginf=-1.0)
            in_frame = np.clip(in_frame, -1.0, 1.0)
            
            # 1. Lọc Infrasonic / Sub-bass 40Hz liên tục (Vectorized NumPy C-speed, 0 Python loop)
            n = len(in_frame)
            if n > 0:
                if n > len(self._hp_pow):
                    self._hp_pow = self.hp_alpha ** np.arange(1, n + 1, dtype=np.float64)
                    self._hp_inv_pow = 1.0 / self._hp_pow
                    self._hp_d = np.empty(n, dtype=np.float64)
                d = self._hp_d[:n] if n <= len(self._hp_d) else np.empty(n, dtype=np.float64)
                d[0] = float(in_frame[0]) - self.hp_px
                if n > 1:
                    d[1:] = in_frame[1:] - in_frame[:-1]
                self.hp_px = float(in_frame[-1])
                scaled = np.cumsum(d * self._hp_inv_pow[:n]) * self.hp_alpha
                hp_frame = ((self.hp_py + scaled) * self._hp_pow[:n]).astype(np.float32)
                self.hp_py = float(hp_frame[-1])
                in_frame = hp_frame

            # Tính năng lượng / level đầu vào sau khi lọc
            in_rms = float(np.sqrt(np.mean(in_frame ** 2))) if len(in_frame) > 0 else 0.0
            self.input_level = min(1.0, in_rms * 5.0)  # scale cho meter hiển thị rõ
            
            if not self.is_running or self.rnnoise_state is None:
                outdata.fill(0)
                return
                
            processed_frame = in_frame
            speech_prob = 1.0
            
            if self.denoise_enabled:
                # Chạy qua thuật toán lọc RNNoise trực tiếp trên float32 (zero quantization noise)
                denoised_frame, speech_prob = process_mono_frame_float(self.rnnoise_state, in_frame)
                processed_frame = denoised_frame

            if self.denoise_enabled:
                
                # Thuật toán Proximity Noise Gate (Phân biệt giọng người gần VS tiếng TikTok / Karaoke xa):
                # - Giọng bạn nói trực tiếp: in_rms >= noise_gate_threshold VÀ speech_prob >= vad_threshold
                # - Hoặc khi nói to/rõ: in_rms >= 1.6x threshold và VAD >= 0.18
                # - Tiếng TikTok / Karaoke phòng bên dù VAD cao nhưng in_rms THẤP hơn threshold -> Bị khóa cứng hoàn toàn!
                is_voice = (
                    (in_rms >= self.noise_gate_threshold and speech_prob >= self.vad_threshold) or
                    (in_rms >= self.noise_gate_threshold * 1.6 and speech_prob >= 0.18)
                )

                if is_voice:
                    self.gate_hold_counter = self.gate_hold_frames
                    # Fast Attack: Mở mic mượt mà trong ~10-15ms (chống giật tiếng đầu câu)
                    self.gate_gain = self.gate_gain * 0.25 + 1.0 * 0.75
                else:
                    if self.gate_hold_counter > 0:
                        self.gate_hold_counter -= 1
                        # Giữ nguyên mic mở trong thời gian hold (~600ms) để không bị đứt âm đuôi, nhịp thở
                        self.gate_gain = 1.0
                    else:
                        # Smooth Decay / Release: Đóng mic từ từ theo đường cong mượt (~120ms)
                        self.gate_gain = self.gate_gain * 0.92
                        if self.gate_gain < 0.002:
                            self.gate_gain = 0.0

                # Áp dụng Gate Gain: Khi im lặng, gate_gain = 0.0 -> Khóa sạch tiếng TikTok/karaoke xung quanh!
                processed_frame = processed_frame * self.gate_gain
            else:
                self.gate_gain = 1.0
                self.gate_hold_counter = 0
                    
            # Áp dụng Gain Booster (Chỉ khi người dùng chủ động kéo slider gain > 100%)
            if self.gain != 1.0 and self.gate_gain > 0.0:
                processed_frame = processed_frame * self.gain

            # Tùy chọn ngắt giọng thô ra CABLE Input trong lúc TTS đọc
            if self.mute_mic_to_output:
                processed_frame = self._zero_frame if frames == len(self._zero_frame) else np.zeros(frames, dtype=np.float32)

            # Cập nhật thuật toán Auto-Ducking (Chỉ chạy khi người dùng chủ động bật)
            if self.auto_ducking_enabled:
                # Nhận diện giọng nói rõ ràng: xác suất tiếng người > 60% và âm lượng mic vượt ngưỡng
                is_speaking = (speech_prob > 0.60) and (in_rms > 0.020) and (in_rms > self.noise_gate_threshold * 1.2)
                if is_speaking:
                    self.voice_hold_counter = 35  # Giữ ducking trong ~350ms sau mỗi từ để câu nói liền mạch
                    
                if self.voice_hold_counter > 0:
                    self.voice_hold_counter -= 1
                    target_gain = self.ducking_factor # Giảm 50% âm lượng nhạc khi bạn nói
                    self.current_ducking_gain = self.current_ducking_gain * 0.80 + target_gain * 0.20
                else:
                    target_gain = 1.0
                    self.current_ducking_gain = self.current_ducking_gain * 0.90 + target_gain * 0.10
            else:
                self.current_ducking_gain = 1.0
                self.voice_hold_counter = 0

            # Trộn nhạc Kênh A (Web/YouTube) vào Mic Kênh B (để gửi sang Discord/Game)
            if self.web_passthrough_enabled and self.web_music_to_mic:
                if frames == len(self._web_chunk_buf):
                    web_music_chunk = self._web_chunk_buf
                    web_music_chunk.fill(0)
                else:
                    web_music_chunk = np.zeros(frames, dtype=np.float32)
                n_read = self.web_music_buffer.read(web_music_chunk, frames)
                if n_read > 0:
                    applied_music_vol = self.web_to_mic_volume
                    if self.auto_ducking_enabled:
                        applied_music_vol *= self.current_ducking_gain
                        
                    music_layer = web_music_chunk * applied_music_vol
                    processed_frame = processed_frame + music_layer

            # Trộn giọng đọc AI (TTS) gửi vào Mic ảo cho đồng đội trong game nghe
            tts_chunk = self._pop_tts_frames(frames)
            if tts_chunk is not None:
                processed_frame = processed_frame + (tts_chunk * self.tts_volume)

            # Giữ biên độ chuẩn [-1.0, 1.0] hoàn toàn trong suốt, bảo toàn 100% âm lượng mặc định gốc của máy
            peak = float(np.max(np.abs(processed_frame)))
            if peak > 0.98:
                processed_frame = processed_frame * (0.98 / peak)
                
            # Tính level đầu ra
            out_rms = float(np.sqrt(np.mean(processed_frame ** 2))) if len(processed_frame) > 0 else 0.0
            self.output_level = min(1.0, out_rms * 5.0)
            self.speech_prob = float(speech_prob)
            
            # Ghi ra output buffer (Hỗ trợ cả thiết bị Mono lẫn Stereo)
            if outdata.shape[1] >= 2:
                outdata[:, 0] = processed_frame
                outdata[:, 1] = processed_frame
            else:
                outdata[:, 0] = processed_frame
            
            if self.on_meter_update:
                self.on_meter_update(self.input_level, self.output_level, self.speech_prob)
        except Exception:
            outdata.fill(0)



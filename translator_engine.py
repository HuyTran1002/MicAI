import asyncio
import base64
import io
import json
import socket
import subprocess
import threading
import time
from collections import OrderedDict

import aiohttp
import edge_tts
import numpy as np
import requests
import soundfile as sf
import soxr

from rnnoise_native import SAMPLE_RATE

LANGUAGES = OrderedDict([
    ("vi", {
        "name": "Tiếng Việt",
        "tr": "vi",
        "male": "vi-VN-NamMinhNeural",
        "female": "vi-VN-HoaiMyNeural",
    }),
    ("en", {
        "name": "English (Tiếng Anh)",
        "tr": "en",
        "male": "en-US-AndrewNeural",
        "female": "en-US-EmmaNeural",
    }),
    ("ja", {
        "name": "日本語 (Tiếng Nhật)",
        "tr": "ja",
        "male": "ja-JP-KeitaNeural",
        "female": "ja-JP-NanamiNeural",
    }),
    ("ko", {
        "name": "한국어 (Tiếng Hàn)",
        "tr": "ko",
        "male": "ko-KR-InJoonNeural",
        "female": "ko-KR-SunHiNeural",
    }),
    ("zh-CN", {
        "name": "中文 (Tiếng Trung)",
        "tr": "zh-CN",
        "male": "zh-CN-YunxiNeural",
        "female": "zh-CN-XiaoxiaoNeural",
    }),
    ("th", {
        "name": "ไทย (Tiếng Thái)",
        "tr": "th",
        "male": "th-TH-NiwatNeural",
        "female": "th-TH-PremwadeeNeural",
    }),
    ("id", {
        "name": "Indonesia",
        "tr": "id",
        "male": "id-ID-ArdiNeural",
        "female": "id-ID-GadisNeural",
    }),
    ("ru", {
        "name": "Русский (Tiếng Nga)",
        "tr": "ru",
        "male": "ru-RU-DmitryNeural",
        "female": "ru-RU-SvetlanaNeural",
    }),
])


def get_lang_info(code: str) -> dict:
    return LANGUAGES.get(code, LANGUAGES["en"])


SWEET_FEMALE_RATE = "-6%"
SWEET_FEMALE_PITCH = "+0Hz"
SWEET_FEMALE_SAMPLE = "Watch mid! Two enemies pushing site A. Let's rotate together."


def polish_voice_clarity(audio_48k: np.ndarray, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Chuẩn hóa âm lượng 0.82 và chèn tín hiệu đánh thức -56dB (320ms) để mở tai nghe/mic game trước âm đầu."""
    if audio_48k is None or len(audio_48k) == 0:
        return np.zeros(0, dtype=np.float32)
    x = np.asarray(audio_48k, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(x)))
    if peak > 1e-4:
        x = x * min(4.0, 0.82 / peak)
    voiced = np.flatnonzero(np.abs(x) >= 0.003)
    if len(voiced) > 0:
        lead_keep = max(0, int(voiced[0]) - int(0.02 * sample_rate))
        x = x[lead_keep:]
    wakeup_n = int(0.32 * sample_rate)
    t = np.arange(wakeup_n, dtype=np.float32) / float(sample_rate)
    wakeup = (0.0015 * np.sin(2.0 * np.pi * 40.0 * t)).astype(np.float32)
    fade_n = min(int(0.02 * sample_rate), wakeup_n // 2)
    if fade_n > 0:
        ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        wakeup[:fade_n] *= ramp
        wakeup[-fade_n:] *= ramp[::-1]
    tail = np.zeros(int(0.14 * sample_rate), dtype=np.float32)
    x = np.concatenate((wakeup, x, tail))
    return np.ascontiguousarray(np.clip(x, -1.0, 1.0), dtype=np.float32)


def _decode_audio_bytes_to_48k(raw_bytes: bytes) -> np.ndarray:
    """Giải mã MP3/WAV trong RAM sang mảng mono float32 48kHz."""
    if not raw_bytes:
        return np.zeros(0, dtype=np.float32)
    data, sr_rate = sf.read(io.BytesIO(raw_bytes), dtype="float32")
    if data.ndim > 1:
        data = np.mean(data, axis=1)
    data = np.asarray(data, dtype=np.float32).reshape(-1)
    if sr_rate != SAMPLE_RATE:
        data = soxr.resample(data, sr_rate, SAMPLE_RATE)
    return np.ascontiguousarray(np.clip(data, -1.0, 1.0), dtype=np.float32)


def _split_text_chunks(text: str, max_len: int = 180) -> list[str]:
    clean = " ".join((text or "").split())
    if len(clean) <= max_len:
        return [clean] if clean else []
    chunks = []
    while clean:
        if len(clean) <= max_len:
            chunks.append(clean)
            break
        cut = clean.rfind(" ", 0, max_len)
        if cut <= 0:
            cut = max_len
        chunks.append(clean[:cut].strip())
        clean = clean[cut:].strip()
    return [c for c in chunks if c]


class SpeechTranslationService:
    """Dịch vụ dịch Chat (Tra từ điển online + Gemini AI chuẩn ngữ pháp / Google Translate dự phòng) -> Giọng nữ Emma Neural."""

    def __init__(self):
        self.gemini_api_key = ""
        self.ai_refine_enabled = True
        self._edge_tts_cooldown_until = 0.0
        self._ref_cache = OrderedDict()
        self._ref_cache_lock = threading.Lock()
        self._tls = threading.local()

    def _get_http(self) -> requests.Session:
        """Mỗi worker thread giữ 1 Session keep-alive riêng để đảm bảo an toàn đa luồng 100%."""
        sess = getattr(self._tls, "http", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update({"User-Agent": "Mozilla/5.0"})
            self._tls.http = sess
        return sess

    def _fetch_online_reference(self, text: str, src_lang: str, dst_lang: str) -> tuple[str, list[str]]:
        """Tra bản dịch và từ điển song ngữ trực tuyến (timeout ngắn) để đối chiếu ngữ nghĩa & từ hiếm."""
        clean = " ".join((text or "").strip().split())
        src_tr = get_lang_info(src_lang)["tr"]
        dst_tr = get_lang_info(dst_lang)["tr"]
        if not clean or src_tr == dst_tr:
            return clean, []

        cache_key = (clean.lower(), src_tr, dst_tr)
        with self._ref_cache_lock:
            if cache_key in self._ref_cache:
                self._ref_cache.move_to_end(cache_key)
                return self._ref_cache[cache_key]

        ref_tr = ""
        dict_hints: list[str] = []
        try:
            resp = self._get_http().get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": src_tr, "tl": dst_tr, "dt": ["t", "bd"], "q": clean},
                timeout=1.2,
            )
            if resp.status_code == 200:
                payload = resp.json()
                parts = [seg[0] for seg in (payload[0] or []) if seg and seg[0]]
                ref_tr = "".join(parts).strip()
                if len(payload) > 1 and isinstance(payload[1], list):
                    for block in payload[1][:3]:
                        if isinstance(block, list) and len(block) >= 2 and isinstance(block[1], list):
                            pos = str(block[0] or "term")
                            terms = ", ".join(str(t) for t in block[1][:4] if t)
                            if terms:
                                dict_hints.append(f"{pos}: {terms}")
        except Exception:
            pass

        if ref_tr or dict_hints:
            with self._ref_cache_lock:
                self._ref_cache[cache_key] = (ref_tr, dict_hints)
                if len(self._ref_cache) > 100:
                    self._ref_cache.popitem(last=False)
        return ref_tr, dict_hints

    @staticmethod
    def _normalize_sentence(text: str) -> str:
        s = " ".join((text or "").strip().split())
        if len(s) >= 1 and s[0].isalpha() and s[0].islower():
            s = s[0].upper() + s[1:]
        return s

    def translate_text(self, text: str, src_lang: str, dst_lang: str) -> str:
        clean = (text or "").strip()
        if not clean:
            return ""
        src_tr = get_lang_info(src_lang)["tr"]
        dst_tr = get_lang_info(dst_lang)["tr"]
        if src_tr == dst_tr:
            return clean
        try:
            resp = self._get_http().get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": src_tr, "tl": dst_tr, "dt": "t", "q": clean},
                timeout=6,
            )
            if resp.status_code == 200:
                payload = resp.json()
                parts = [seg[0] for seg in (payload[0] or []) if seg and seg[0]]
                joined = "".join(parts).strip()
                if joined:
                    return joined
        except Exception:
            pass
        return clean

    def _refine_with_gemini(
        self,
        src_text: str,
        google_tr: str,
        src_lang: str,
        dst_lang: str,
        dict_hints: list[str] = None,
    ):
        api_key = (self.gemini_api_key or "").strip()
        if not api_key:
            return None
        src_name = get_lang_info(src_lang)["name"]
        dst_name = get_lang_info(dst_lang)["name"]
        draft_line = f"\nOnline translation reference: {google_tr}" if (google_tr or "").strip() else ""
        dict_line = f"\nOnline bilingual dictionary: {'; '.join(dict_hints)}" if dict_hints else ""
        prompt = (
            f"You are an accurate, grammar-strict chat translator ({src_name} -> {dst_name}). "
            f"Follow ALL rules strictly:\n"
            f"1) STRICT GRAMMAR: Every output MUST be 100% grammatically correct with proper subject, verb, tense, articles, prepositions, capitalization, and punctuation (short imperative callouts like 'Watch mid!' are fine when intended).\n"
            f"2) SIMPLE & CLEAR: Use simple, everyday words and clear, short sentence structures that anyone can understand immediately. Avoid formal or overly complex vocabulary.\n"
            f"3) IDIOMS & SLANG ACCURACY: Cross-check rare words against the online translation/dictionary reference below, but NEVER translate idioms, slang, or gaming terms word-for-word (e.g., Vietnamese 'móc lốp' means 'flanking from behind', NOT 'hooking the tire').\n"
            f"4) FAITHFUL: Preserve FPS/Valorant terms naturally if spoken, and NEVER invent game callouts for casual everyday sentences.\n"
            f'Return ONLY valid JSON: {{"src":"...","dst":"..."}}.\n'
            f"Chat message: {src_text}{draft_line}{dict_line}"
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={api_key}"
        resp = self._get_http().post(
            url,
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.05,
                    "maxOutputTokens": 140,
                    "responseMimeType": "application/json",
                },
            },
            timeout=6,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        txt = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        if not txt:
            return None
        parsed = json.loads(txt)
        ai_src = str(parsed.get("src", "")).strip() or src_text
        ai_dst = str(parsed.get("dst", "")).strip() or (google_tr or "").strip()
        if not ai_dst:
            return None
        return ai_src, ai_dst

    def translate_smart(self, text: str, src_lang: str, dst_lang: str) -> tuple[str, str, str]:
        """Dịch chuẩn ngữ pháp & đơn giản: Tra từ điển/dịch online + Gemini -> Google Translate dự phòng."""
        clean_src = " ".join((text or "").strip().split())
        if not clean_src:
            return "", "", "google"

        if get_lang_info(src_lang)["tr"] == get_lang_info(dst_lang)["tr"]:
            return clean_src, clean_src, "google"

        # Bước 1: Tra từ điển & bản dịch tham chiếu trực tuyến (cache RAM + timeout 1.2s)
        ref_tr, dict_hints = self._fetch_online_reference(clean_src, src_lang, dst_lang)

        # Bước 2: Gemini AI tổng hợp chuẩn ngữ pháp, đơn giản, đối chiếu từ điển
        if self.ai_refine_enabled and (self.gemini_api_key or "").strip():
            try:
                refined = self._refine_with_gemini(clean_src, ref_tr, src_lang, dst_lang, dict_hints=dict_hints)
                if refined:
                    ai_src, ai_dst = refined
                    return ai_src, self._normalize_sentence(ai_dst), "ai"
            except Exception:
                pass

        # Bước 3: Dùng bản dịch online vừa lấy (hoặc gọi lại Google Translate nếu chưa có)
        google_tr = ref_tr or self.translate_text(clean_src, src_lang, dst_lang)
        if not google_tr:
            return clean_src, "", "google"

        return clean_src, self._normalize_sentence(google_tr), "google"

    def _synthesize_google_tts(self, text: str, dst_lang: str) -> np.ndarray:
        tl = get_lang_info(dst_lang)["tr"]
        chunks = _split_text_chunks(text, max_len=180)
        decoded_parts = []
        for chunk in chunks:
            resp = self._get_http().get(
                "https://translate.google.com/translate_tts",
                params={"ie": "UTF-8", "q": chunk, "tl": tl, "client": "tw-ob"},
                timeout=6,
            )
            if resp.status_code == 200 and resp.content:
                part = _decode_audio_bytes_to_48k(resp.content)
                if len(part) > 0:
                    decoded_parts.append(part)
        if not decoded_parts:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(decoded_parts)

    def _synthesize_edge_tts(self, text: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz") -> np.ndarray:
        async def _synth() -> bytes:
            connector = aiohttp.TCPConnector(family=socket.AF_INET, force_close=True)
            try:
                comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, connector=connector)
                buf = io.BytesIO()
                async for chunk in comm.stream():
                    if chunk.get("type") == "audio":
                        buf.write(chunk["data"])
                return buf.getvalue()
            finally:
                await connector.close()

        loop = asyncio.new_event_loop()
        try:
            mp3_bytes = loop.run_until_complete(asyncio.wait_for(_synth(), timeout=4.5))
        finally:
            loop.close()
        return _decode_audio_bytes_to_48k(mp3_bytes)

    @staticmethod
    def _synthesize_sapi_offline(text: str) -> np.ndarray:
        safe_text = (text or "").replace("\r", " ").replace("\n", " ").replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$ms = New-Object System.IO.MemoryStream; "
            "$s.SetOutputToWaveStream($ms); "
            f"$s.Speak('{safe_text}'); "
            "[Convert]::ToBase64String($ms.ToArray())"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        b64 = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True,
            timeout=10,
            creationflags=creationflags,
        ).strip()
        wav_bytes = base64.b64decode(b64)
        return _decode_audio_bytes_to_48k(wav_bytes)

    def synthesize_tts_48k(
        self,
        text: str,
        voice: str = "",
        dst_lang: str = "en",
        rate: str = SWEET_FEMALE_RATE,
        pitch: str = SWEET_FEMALE_PITCH,
    ) -> np.ndarray:
        """Tạo giọng đọc nữ ngọt ngào, rõ chữ trong RAM: Edge-TTS IPv4 -> Google TTS -> Windows SAPI."""
        clean = (text or "").strip()
        if not clean:
            return np.zeros(0, dtype=np.float32)

        resolved_voice = voice or get_lang_info(dst_lang)["female"]
        audio = np.zeros(0, dtype=np.float32)

        # Tầng 1: Edge-TTS qua IPv4 (giọng nữ trong sáng, đọc chậm rõ âm)
        if resolved_voice and time.time() >= self._edge_tts_cooldown_until:
            try:
                audio = self._synthesize_edge_tts(clean, resolved_voice, rate=rate, pitch=pitch)
            except Exception:
                self._edge_tts_cooldown_until = time.time() + 30.0

        # Tầng 2: Google Translate TTS dự phòng
        if len(audio) == 0:
            try:
                audio = self._synthesize_google_tts(clean, dst_lang)
            except Exception:
                pass

        # Tầng 3: Windows SAPI Offline
        if len(audio) == 0:
            audio = self._synthesize_sapi_offline(clean)

        if len(audio) > 0:
            audio = polish_voice_clarity(audio)
        return audio


class VoiceTranslatorController:
    """Dịch câu Chat (trong App hoặc Overlay F10) và phát giọng nữ TTS vào Mic ảo."""

    def __init__(self, audio_engine, service: SpeechTranslationService):
        self.engine = audio_engine
        self.service = service

        self.src_lang = "vi"
        self.dst_lang = "en"
        self.tts_volume = 1.0
        self.mute_raw_mic = True
        self.preview_to_headphone = False
        self.wait_for_game_ptt = True
        self.game_ptt_hotkey_label = "V"

        self.last_corrected_src = ""
        self.last_translated = ""

        self._pending_tts = None
        self._translate_seq = 0
        self._speak_busy = False
        self._lock = threading.Lock()

        self.on_translated = None  # Callback(original_text, translated_text)
        self.on_status = None      # Callback(status_text, color_hex)
        self.on_ptt_state = None   # Callback(state: 'idle'|'translating'|'ready'|'speaking')

    def configure(
        self,
        src_lang=None,
        dst_lang=None,
        tts_volume=None,
        mute_raw_mic=None,
        preview_to_headphone=None,
        wait_for_game_ptt=None,
        game_ptt_hotkey_label=None,
    ):
        if src_lang is not None:
            self.src_lang = src_lang
        if dst_lang is not None:
            self.dst_lang = dst_lang
        if tts_volume is not None:
            self.tts_volume = float(np.clip(tts_volume, 0.0, 2.0))
        if mute_raw_mic is not None:
            self.mute_raw_mic = bool(mute_raw_mic)
        if preview_to_headphone is not None:
            self.preview_to_headphone = bool(preview_to_headphone)
        if wait_for_game_ptt is not None:
            self.wait_for_game_ptt = bool(wait_for_game_ptt)
        if game_ptt_hotkey_label is not None:
            self.game_ptt_hotkey_label = (game_ptt_hotkey_label or "V").strip()

    def _emit_status(self, text: str, color: str = "#94A3B8"):
        if self.on_status:
            try:
                self.on_status(text, color)
            except Exception:
                pass

    def _emit_state(self, state: str):
        if self.on_ptt_state:
            try:
                self.on_ptt_state(state)
            except Exception:
                pass

    def preview_voice_async(self, dst_lang: str = "en"):
        """Nghe thử nhanh giọng nữ ngọt ngào qua tai nghe/loa mặc định."""
        def _run():
            try:
                sample_text = SWEET_FEMALE_SAMPLE
                if dst_lang != "en":
                    sample_text = self.service.translate_text(sample_text, "en", dst_lang) or sample_text
                self._emit_status("🔊 Đang tạo giọng nghe thử (Nữ ngọt ngào)...", "#38BDF8")
                audio = self.service.synthesize_tts_48k(sample_text, dst_lang=dst_lang)
                if len(audio) > 0:
                    self.engine.play_preview_to_headphone(audio, volume=0.80)
                    self._emit_status("🔊 Đang phát thử: Giọng nữ ngọt ngào", "#10B981")
            except Exception as e:
                self._emit_status(f"Lỗi nghe thử: {e}", "#EF4444")

        threading.Thread(target=_run, daemon=True).start()

    def _play_tts_blocking(self, tts_audio: np.ndarray, tts_vol: float, preview_hp: bool, tag_label: str = "Google"):
        try:
            self._emit_state("speaking")
            self._emit_status(f"🔊 Đang phát ({tag_label}) vào Mic Game...", "#10B981")
            if self.mute_raw_mic:
                self.engine.mute_mic_to_output = True
            if self.engine.is_running:
                self.engine.play_tts_to_mic(tts_audio, volume=tts_vol)
            if preview_hp:
                try:
                    self.engine.play_preview_to_headphone(tts_audio, volume=min(1.0, tts_vol * 0.70))
                except Exception:
                    pass
            duration_sec = len(tts_audio) / float(SAMPLE_RATE)
            time.sleep(min(duration_sec + 0.1, 15.0))
            self._emit_status("✓ Đã phát xong vào Mic Game", "#10B981")
        except Exception as e:
            self._emit_status(f"Lỗi phát TTS: {e}", "#EF4444")
        finally:
            self.engine.mute_mic_to_output = False
            self._emit_state("idle")

    def trigger_pending_tts(self) -> bool:
        """Phát câu dịch đã chuẩn bị sẵn khi người dùng nhấn phím Mic trong Game (vd: V)."""
        with self._lock:
            pending = self._pending_tts
            self._pending_tts = None
        if pending is None:
            return False
        tts_audio, tts_vol, preview_hp, tag_label = pending
        threading.Thread(
            target=self._play_tts_blocking,
            args=(tts_audio, tts_vol, preview_hp, tag_label),
            daemon=True,
        ).start()
        return True

    def _deliver_tts_audio(
        self,
        tts_audio: np.ndarray,
        tts_vol: float,
        preview_hp: bool,
        text: str,
        tag_label: str = "AI Voice",
    ) -> bool:
        """Phát giọng nữ 48kHz vào Mic Game (hoặc chờ phím V nếu đang bật Wait-for-PTT)."""
        if len(tts_audio) == 0:
            return False
        if self.wait_for_game_ptt:
            with self._lock:
                self._pending_tts = (tts_audio, tts_vol, preview_hp, tag_label)
            key_lbl = self.game_ptt_hotkey_label or "V"
            self._emit_state("ready")
            self._emit_status(f"✅ Sẵn sàng! Giữ [{key_lbl}] để phát: {text}", "#38BDF8")
            return True
        self._play_tts_blocking(tts_audio, tts_vol, preview_hp, tag_label)
        return True

    def speak_text_async(self, text: str = None):
        """Chỉ tạo giọng đọc và phát (hoặc chờ V) khi người dùng chủ động chọn Phát qua Mic."""
        clean_text = (text if text is not None else self.last_translated or "").strip()
        if not clean_text:
            self._emit_status("⚠️ Chưa có bản dịch để phát.", "#F59E0B")
            return

        with self._lock:
            if self._speak_busy:
                return
            self._speak_busy = True

        dst_lang = self.dst_lang
        tts_vol = self.tts_volume
        preview_hp = self.preview_to_headphone

        self._emit_state("synthesizing")
        self._emit_status("🎙️ Đang tạo giọng đọc...", "#38BDF8")

        def _speak_worker():
            handed_off = False
            try:
                tts_audio = self.service.synthesize_tts_48k(clean_text, dst_lang=dst_lang)
                if len(tts_audio) == 0:
                    self._emit_status("⚠️ Không tạo được giọng đọc cho câu này.", "#EF4444")
                    return
                handed_off = self._deliver_tts_audio(
                    tts_audio, tts_vol, preview_hp, clean_text, "AI Voice"
                )
            except Exception as e:
                self._emit_status(f"Lỗi tạo giọng/TTS: {e}", "#EF4444")
            finally:
                with self._lock:
                    self._speak_busy = False
                if not handed_off:
                    self._emit_state("idle")

        threading.Thread(target=_speak_worker, daemon=True).start()

    def translate_text_input(self, raw_text: str):
        """Dịch câu người dùng vừa gõ trên App hoặc khung Chat Overlay; sau đó cho chọn Copy hoặc Phát Mic."""
        text = (raw_text or "").strip()
        if not text:
            return
        src_lang = self.src_lang
        dst_lang = self.dst_lang

        with self._lock:
            self._pending_tts = None
            self._translate_seq += 1
            my_seq = self._translate_seq

        self._emit_state("translating")
        self._emit_status("🔄 Đang dịch câu vừa gõ...", "#F59E0B")

        def _text_worker():
            try:
                corrected_src, translated, tag = self.service.translate_smart(text, src_lang, dst_lang)
                with self._lock:
                    if my_seq != self._translate_seq:
                        return
                if not translated:
                    self._emit_status("⚠️ Không dịch được câu vừa nhập.", "#EF4444")
                    self._emit_state("idle")
                    return
                self.last_corrected_src = corrected_src
                self.last_translated = translated
                tag_label = {
                    "ai": "AI Gemini",
                    "google": "Google Translate",
                }.get(tag, "Google")
                if self.on_translated:
                    self.on_translated(corrected_src, translated)
                self._emit_state("translated")
                self._emit_status(
                    f"✅ Đã dịch ({tag_label}) — chọn Copy hoặc Phát qua Mic",
                    "#34D399",
                )
            except Exception as e:
                with self._lock:
                    if my_seq != self._translate_seq:
                        return
                self._emit_status(f"Lỗi dịch: {e}", "#EF4444")
                self._emit_state("idle")

        threading.Thread(target=_text_worker, daemon=True).start()

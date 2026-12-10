import ctypes
from PyQt6.QtCore import QObject, QTimer, pyqtSignal, Qt
from PyQt6.QtWidgets import QPushButton
from PyQt6.QtGui import QCursor

user32 = ctypes.windll.user32

VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
VK_ESCAPE = 0x1B

VK_MAP = {
    "Ctrl": 0x11,
    "Alt": 0x12,
    "Shift": 0x10,
    "Right Alt": 0xA5,
    "CapsLock": 0x14,
    "Tab": 0x09,
    "Space": 0x20,
    "~": 0xC0,
    "Insert": 0x2D,
    "Home": 0x24,
    "End": 0x23,
    "PageUp": 0x21,
    "PageDown": 0x22,
    "Mouse4": 0x05,
    "Mouse5": 0x06,
    "MiddleMouse": 0x04,
}

for _i in range(1, 13):
    VK_MAP[f"F{_i}"] = 0x6F + _i

for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    VK_MAP[_ch] = ord(_ch)

for _ch in "0123456789":
    VK_MAP[_ch] = ord(_ch)

MODIFIER_VKS = {0x11, 0x12, 0x10, 0xA5}
MODIFIER_ORDER = [("Ctrl", 0x11), ("Alt", 0x12), ("Shift", 0x10), ("Right Alt", 0xA5)]

VK_TO_NAME = {v: k for k, v in VK_MAP.items()}
VK_MAP_LOWER = {k.lower(): v for k, v in VK_MAP.items()}

TRIGGER_VKS = [vk for vk in VK_MAP.values() if vk not in MODIFIER_VKS]


def is_vk_down(vk: int) -> bool:
    """Kiểm tra thụ động trạng thái phím/nút chuột qua Win32 GetAsyncKeyState (không cài hook)."""
    try:
        return (user32.GetAsyncKeyState(vk) & 0x8000) != 0
    except Exception:
        return False


def parse_hotkey(combo_str: str) -> list[int]:
    """Chuyển chuỗi phím tắt (vd: 'F8', 'Mouse4', 'Alt+V') thành danh sách Virtual-Key code."""
    if not combo_str:
        return []
    parts = [p.strip() for p in combo_str.split("+") if p.strip()]
    vks = []
    for part in parts:
        vk = VK_MAP_LOWER.get(part.lower())
        if vk is None:
            return []
        if vk not in vks:
            vks.append(vk)
    return vks


def format_hotkey(vks: list[int]) -> str:
    """Chuyển danh sách VK code về chuỗi phím tắt chuẩn hóa."""
    if not vks:
        return ""
    mods = [name for name, vk in MODIFIER_ORDER if vk in vks]
    others = [VK_TO_NAME[vk] for vk in vks if vk not in MODIFIER_VKS and vk in VK_TO_NAME]
    return "+".join(mods + others)


class GlobalHotkeyWatcher(QObject):
    """Theo dõi phím tắt toàn cục (Overlay & Mic Game) ở chế độ polling 25ms, an toàn tuyệt đối với Anti-Cheat."""

    overlay_toggle_triggered = pyqtSignal()
    overlay_chat_triggered = pyqtSignal()
    copy_triggered = pyqtSignal()
    speak_triggered = pyqtSignal()
    game_ptt_pressed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._overlay_vks: list[int] = parse_hotkey("F9")
        self._overlay_chat_vks: list[int] = parse_hotkey("F10")
        self._copy_vks: list[int] = parse_hotkey("F7")
        self._speak_vks: list[int] = parse_hotkey("F8")
        self._game_ptt_vks: list[int] = parse_hotkey("V")
        self._paused: bool = False

        self._overlay_combo_active = False
        self._overlay_chat_active = False
        self._copy_active = False
        self._speak_active = False
        self._game_ptt_active = False

        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._poll)

    def start(self):
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        if self._timer.isActive():
            self._timer.stop()
        self._reset_states()

    def set_paused(self, paused: bool):
        self._paused = bool(paused)
        if paused:
            self._reset_states()

    def _reset_states(self):
        self._overlay_combo_active = False
        self._overlay_chat_active = False
        self._copy_active = False
        self._speak_active = False
        self._game_ptt_active = False

    def set_copy_hotkey(self, combo_str: str):
        self._copy_active = False
        self._copy_vks = parse_hotkey(combo_str)

    def set_speak_hotkey(self, combo_str: str):
        self._speak_active = False
        self._speak_vks = parse_hotkey(combo_str)

    def set_overlay_hotkey(self, combo_str: str):
        self._overlay_combo_active = False
        self._overlay_vks = parse_hotkey(combo_str)

    def set_overlay_chat_hotkey(self, combo_str: str):
        self._overlay_chat_active = False
        self._overlay_chat_vks = parse_hotkey(combo_str)

    def set_game_ptt_hotkey(self, combo_str: str):
        self._game_ptt_active = False
        self._game_ptt_vks = parse_hotkey(combo_str)

    @staticmethod
    def _is_combo_down(vks: list[int]) -> bool:
        return bool(vks) and all(is_vk_down(vk) for vk in vks)

    def _poll(self):
        if self._paused:
            return

        # 1. Phím tắt Ẩn/Hiện nhanh Game Overlay
        ovl_down = self._is_combo_down(self._overlay_vks)
        if ovl_down and not self._overlay_combo_active:
            self._overlay_combo_active = True
            self.overlay_toggle_triggered.emit()
        elif not ovl_down and self._overlay_combo_active:
            self._overlay_combo_active = False

        # 2b. Phím tắt mở/đóng khung Chat gõ dịch nhanh trên Overlay
        chat_down = self._is_combo_down(self._overlay_chat_vks)
        if chat_down and not self._overlay_chat_active:
            self._overlay_chat_active = True
            self.overlay_chat_triggered.emit()
        elif not chat_down and self._overlay_chat_active:
            self._overlay_chat_active = False

        # 2c. Phím tắt Copy đoạn chat vừa dịch
        copy_down = self._is_combo_down(self._copy_vks)
        if copy_down and not self._copy_active:
            self._copy_active = True
            self.copy_triggered.emit()
        elif not copy_down and self._copy_active:
            self._copy_active = False

        # 2d. Phím tắt Phát câu vừa dịch qua Mic Game
        speak_down = self._is_combo_down(self._speak_vks)
        if speak_down and not self._speak_active:
            self._speak_active = True
            self.speak_triggered.emit()
        elif not speak_down and self._speak_active:
            self._speak_active = False

        # 3. Phím Mic trong Game (vd: V) để phát câu dịch đang chờ sẵn
        game_down = self._is_combo_down(self._game_ptt_vks)
        if game_down and not self._game_ptt_active:
            self._game_ptt_active = True
            self.game_ptt_pressed.emit()
        elif not game_down and self._game_ptt_active:
            self._game_ptt_active = False


class HotkeyCaptureButton(QPushButton):
    """Nút gán phím tắt trực quan: bấm vào rồi nhấn phím hoặc nút chuột (Mouse4/Mouse5) để lưu."""

    hotkey_changed = pyqtSignal(str)
    capture_state_changed = pyqtSignal(bool)

    def __init__(self, initial_hotkey: str = "", parent=None):
        super().__init__(parent)
        self._hotkey = initial_hotkey.strip()
        self._capturing = False
        self._wait_mouse_release = False
        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._poll_capture)

        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.clicked.connect(self.start_capture)
        self._update_display()

    def hotkey(self) -> str:
        return self._hotkey

    def set_hotkey(self, combo_str: str):
        self._hotkey = (combo_str or "").strip()
        if not self._capturing:
            self._update_display()

    def clear_hotkey(self):
        if self._capturing:
            self._stop_capture()
        self._hotkey = ""
        self._update_display()
        self.hotkey_changed.emit("")

    def start_capture(self):
        if self._capturing:
            self._stop_capture()
            self._update_display()
            return
        self._capturing = True
        self._wait_mouse_release = True
        self.capture_state_changed.emit(True)
        self.setText("⏳ Nhấn phím / Mouse4-5... (Esc hủy)")
        self.setStyleSheet(
            "QPushButton { background-color: #D97706; color: #FFFFFF; border: 1px solid #F59E0B; "
            "border-radius: 6px; padding: 6px 12px; font-weight: bold; font-size: 11px; }"
        )
        self._timer.start()

    def _stop_capture(self):
        self._timer.stop()
        self._capturing = False
        self.capture_state_changed.emit(False)

    def _update_display(self):
        label = self._hotkey if self._hotkey else "Chưa gán (Bấm để đặt)"
        color = "#E2E8F0" if self._hotkey else "#94A3B8"
        self.setText(f"⌨️ {label}")
        self.setStyleSheet(
            f"QPushButton {{ background-color: #1E293B; color: {color}; border: 1px solid #334155; "
            f"border-radius: 6px; padding: 6px 12px; font-weight: bold; font-size: 11px; }}"
            f"QPushButton:hover {{ border-color: #38BDF8; background-color: #273548; }}"
        )

    def _poll_capture(self):
        if not self._capturing:
            return

        # Đợi người dùng nhả chuột trái sau khi bấm nút gán phím
        if self._wait_mouse_release:
            if not is_vk_down(VK_LBUTTON):
                self._wait_mouse_release = False
            return

        if is_vk_down(VK_ESCAPE):
            self._stop_capture()
            self._update_display()
            return

        for vk in TRIGGER_VKS:
            if is_vk_down(vk):
                pressed_vks = [mod_vk for _, mod_vk in MODIFIER_ORDER if is_vk_down(mod_vk)]
                pressed_vks.append(vk)
                combo = format_hotkey(pressed_vks)
                if combo:
                    self._hotkey = combo
                    self._stop_capture()
                    self._update_display()
                    self.hotkey_changed.emit(combo)
                return

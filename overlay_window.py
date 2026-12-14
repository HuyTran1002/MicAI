import ctypes
import html
import time
from collections import deque

from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QPoint, QEvent
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QSizeGrip, QLineEdit, QPushButton
)

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
dwmapi = ctypes.windll.dwmapi

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2


def _force_foreground(hwnd: int) -> bool:
    """Chuyển tiêu điểm bàn phím an toàn giữa Game (Windowed Fullscreen) và Overlay qua Win32 AttachThreadInput."""
    if not hwnd:
        return False
    try:
        fg = user32.GetForegroundWindow()
        if fg == hwnd:
            return True
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = kernel32.GetCurrentThreadId()
        attached = False
        try:
            if fg_tid and cur_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            user32.BringWindowToTop(hwnd)
            ok = bool(user32.SetForegroundWindow(hwnd))
            user32.SetActiveWindow(hwnd)
            return ok
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
    except Exception:
        return False

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x00000002

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020


class GameOverlayWindow(QWidget):
    """Cửa sổ Overlay trong suốt, luôn nổi trên Game (Windowed Fullscreen), hỗ trợ xuyên chuột 100% an toàn với Anti-Cheat."""

    geometry_changed = pyqtSignal(int, int, int, int)
    chat_submitted = pyqtSignal(str)
    copy_requested = pyqtSignal(str)
    speak_requested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMinimumSize(280, 120)
        self.resize(440, 200)
        self.move(40, 80)

        self._locked = True
        self._chat_mode = False
        self._chat_opened_at = 0.0
        self._prev_foreground_hwnd = 0
        self._last_translated = ""
        self._copy_hk = "F7"
        self._speak_hk = "F8"
        self._opacity = 0.75
        self._font_size = 13
        self._show_original = True
        self._auto_hide_sec = 12
        self._applied_style_key = None
        self._last_ex_style = None
        self._dwm_corners_applied = False
        self._last_status_color = None
        self._messages = deque(maxlen=4)
        self._drag_pos: QPoint | None = None

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self._on_auto_hide)

        self._build_ui()
        self.setWindowOpacity(self._opacity)
        self._apply_styles()

    def _build_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.container = QFrame()
        self.container.setObjectName("overlayContainer")
        container_layout = QVBoxLayout(self.container)
        container_layout.setContentsMargins(12, 8, 12, 8)
        container_layout.setSpacing(6)

        # Thanh kéo khi mở khóa
        self.drag_bar = QLabel("✥ Kéo để di chuyển • Kéo góc phải để đổi cỡ (Khóa lại để chơi game)")
        self.drag_bar.setObjectName("dragBar")
        self.drag_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drag_bar.setVisible(False)
        container_layout.addWidget(self.drag_bar)

        # Thanh trạng thái nhỏ gọn
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.status_label = QLabel("🌐 Dịch Game sẵn sàng")
        self.status_label.setObjectName("statusLabel")
        status_row.addWidget(self.status_label)
        status_row.addStretch()

        self.lock_badge = QLabel("🔒 Click-Through")
        self.lock_badge.setObjectName("lockBadge")
        status_row.addWidget(self.lock_badge)
        container_layout.addLayout(status_row)

        # Khu vực hiển thị các dòng dịch
        self.feed_label = QLabel()
        self.feed_label.setWordWrap(True)
        self.feed_label.setTextFormat(Qt.TextFormat.RichText)
        self.feed_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.feed_label.setObjectName("feedLabel")
        container_layout.addWidget(self.feed_label, 1)

        # Khung gõ chat dịch nhanh trực tiếp trên Overlay
        self.chat_bar = QFrame()
        self.chat_bar.setObjectName("chatBar")
        chat_layout = QHBoxLayout(self.chat_bar)
        chat_layout.setContentsMargins(0, 2, 0, 0)
        chat_layout.setSpacing(6)
        self.chat_input = QLineEdit()
        self.chat_input.setObjectName("chatInput")
        self.chat_input.setPlaceholderText("💬 Nhập câu cần dịch (Enter gửi • Esc thoát)...")
        self.chat_input.returnPressed.connect(self._on_chat_submit)
        self.chat_input.installEventFilter(self)
        self.chat_send_btn = QPushButton("➤")
        self.chat_send_btn.setObjectName("chatSendBtn")
        self.chat_send_btn.setFixedSize(28, 26)
        self.chat_send_btn.clicked.connect(self._on_chat_submit)
        chat_layout.addWidget(self.chat_input, 1)
        chat_layout.addWidget(self.chat_send_btn)
        self.chat_bar.setVisible(False)
        container_layout.addWidget(self.chat_bar)

        # Thanh lựa chọn sau khi dịch: Copy đoạn chat hoặc Phát qua Mic Game
        self.action_bar = QFrame()
        self.action_bar.setObjectName("actionBar")
        action_layout = QHBoxLayout(self.action_bar)
        action_layout.setContentsMargins(0, 2, 0, 0)
        action_layout.setSpacing(6)
        self.copy_btn = QPushButton("📋 Copy chat")
        self.copy_btn.setObjectName("ovlCopyBtn")
        self.copy_btn.setFixedHeight(26)
        self.copy_btn.installEventFilter(self)
        self.copy_btn.clicked.connect(self._on_copy_clicked)
        self.speak_btn = QPushButton("🔊 Phát qua Mic")
        self.speak_btn.setObjectName("ovlSpeakBtn")
        self.speak_btn.setFixedHeight(26)
        self.speak_btn.installEventFilter(self)
        self.speak_btn.clicked.connect(self._on_speak_clicked)
        action_layout.addWidget(self.copy_btn, 1)
        action_layout.addWidget(self.speak_btn, 1)
        self.action_bar.setVisible(False)
        container_layout.addWidget(self.action_bar)

        # Góc kéo đổi kích thước (hiện khi mở khóa)
        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 0, 0)
        grip_row.addStretch()
        self.size_grip = QSizeGrip(self)
        self.size_grip.setFixedSize(16, 16)
        self.size_grip.setVisible(False)
        grip_row.addWidget(self.size_grip)
        container_layout.addLayout(grip_row)

        root_layout.addWidget(self.container)
        self._render_messages()

    def _apply_dwm_rounded_corners(self):
        if self._dwm_corners_applied:
            return
        try:
            hwnd = int(self.winId())
            if hwnd:
                pref = ctypes.c_int(DWMWCP_ROUND)
                hr = dwmapi.DwmSetWindowAttribute(
                    hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
                )
                self._dwm_corners_applied = (hr == 0)
        except Exception:
            pass

    def _apply_styles(self):
        style_key = (self._font_size, self._chat_mode, self._locked)
        if style_key == self._applied_style_key:
            return
        self._applied_style_key = style_key

        border_color = "#10B981" if self._chat_mode else ("#3B82F6" if not self._locked else "#1E293B")
        border_width = "2px" if (not self._locked or self._chat_mode) else "1px"

        self.setStyleSheet("GameOverlayWindow { background-color: #0F172A; }")
        self.container.setStyleSheet(
            f"QFrame#overlayContainer {{"
            f"  background-color: #0F172A;"
            f"  border: {border_width} solid {border_color};"
            f"  border-radius: 0px;"
            f"}}"
            f"QLabel#dragBar {{"
            f"  background-color: #1E293B;"
            f"  color: #93C5FD; font-size: 10px; font-weight: bold;"
            f"  border-radius: 4px; padding: 3px 6px;"
            f"}}"
            f"QLabel#statusLabel {{"
            f"  color: #CBD5E1; font-size: 11px; font-weight: 600;"
            f"}}"
            f"QLabel#lockBadge {{"
            f"  color: #94A3B8; font-size: 10px;"
            f"}}"
            f"QLabel#feedLabel {{"
            f"  color: #F8FAFC; background: transparent;"
            f"}}"
            f"QFrame#chatBar {{"
            f"  background: transparent; border: none;"
            f"}}"
            f"QLineEdit#chatInput {{"
            f"  background-color: #0B1120; color: #F8FAFC;"
            f"  border: 1px solid #3B82F6; border-radius: 6px;"
            f"  padding: 4px 8px; font-size: {max(11, self._font_size - 1)}px;"
            f"}}"
            f"QPushButton#chatSendBtn {{"
            f"  background-color: #2563EB; color: #FFFFFF; border: none;"
            f"  border-radius: 6px; font-weight: bold; font-size: 12px;"
            f"}}"
            f"QPushButton#chatSendBtn:hover {{"
            f"  background-color: #1D4ED8;"
            f"}}"
            f"QFrame#actionBar {{"
            f"  background: transparent; border: none;"
            f"}}"
            f"QPushButton#ovlCopyBtn {{"
            f"  background-color: #1E293B; color: #F8FAFC; border: 1px solid #334155;"
            f"  border-radius: 6px; padding: 3px 8px; font-weight: bold; font-size: 11px;"
            f"}}"
            f"QPushButton#ovlCopyBtn:hover {{"
            f"  background-color: #334155; border-color: #3B82F6;"
            f"}}"
            f"QPushButton#ovlSpeakBtn {{"
            f"  background-color: #2563EB; color: #FFFFFF; border: none;"
            f"  border-radius: 6px; padding: 3px 8px; font-weight: bold; font-size: 11px;"
            f"}}"
            f"QPushButton#ovlSpeakBtn:hover {{"
            f"  background-color: #1D4ED8;"
            f"}}"
        )

    def _sync_win32_opacity(self):
        """Đồng bộ alpha Win32 khi bật WS_EX_LAYERED (fix tàng hình alpha=0 ở mức 100%)."""
        try:
            hwnd = int(self.winId())
            if hwnd:
                alpha = max(1, min(255, int(round(self._opacity * 255))))
                user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)
        except Exception:
            pass

    def _apply_win32_click_through(self, force: bool = False):
        try:
            hwnd = int(self.winId())
            cur_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            new_style = cur_style | WS_EX_LAYERED
            if self._chat_mode:
                new_style &= ~(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
            else:
                new_style |= WS_EX_NOACTIVATE
                if self._locked:
                    new_style |= WS_EX_TRANSPARENT
                else:
                    new_style &= ~WS_EX_TRANSPARENT
            if force or new_style != self._last_ex_style:
                self._last_ex_style = new_style
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
                self._sync_win32_opacity()
                flags = SWP_NOMOVE | SWP_NOSIZE | SWP_FRAMECHANGED
                if not self._chat_mode:
                    flags |= SWP_NOACTIVATE
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
        except Exception:
            pass

    def open_chat_mode(self):
        """Mở ô gõ nhanh trên Overlay và lấy tiêu điểm bàn phím từ cửa sổ Game."""
        try:
            fg = user32.GetForegroundWindow()
            if fg and fg != int(self.winId()):
                self._prev_foreground_hwnd = fg
        except Exception:
            self._prev_foreground_hwnd = 0

        self._chat_mode = True
        self._chat_opened_at = time.monotonic()
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.chat_bar.setVisible(True)
        self.action_bar.setVisible(False)
        self.lock_badge.setText("💬 Đang nhập (Enter dịch • Esc thoát)")
        self._apply_styles()
        if not self.isVisible():
            self.show()
        self._apply_win32_click_through(force=True)
        hwnd = int(self.winId())
        _force_foreground(hwnd)
        self.raise_()
        self.activateWindow()
        self.chat_input.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.chat_input.selectAll()
        QTimer.singleShot(40, self._focus_chat_input)

    def _focus_chat_input(self):
        if not self._chat_mode:
            return
        _force_foreground(int(self.winId()))
        self.activateWindow()
        self.chat_input.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def close_chat_mode(self, restore_focus: bool = True, hide_overlay: bool = False):
        """Đóng ô gõ nhanh, bật lại click-through ngay và trả focus về cửa sổ Game."""
        was_chat = self._chat_mode
        if was_chat:
            self._chat_mode = False
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.chat_input.clear()
            self.chat_bar.setVisible(False)
            self.lock_badge.setText("🔒 Click-Through" if self._locked else "🔓 Mở khóa (Kéo chỉnh)")
            self._apply_styles()
            if self.isVisible():
                self._apply_win32_click_through(force=True)
            if restore_focus and self._prev_foreground_hwnd:
                _force_foreground(self._prev_foreground_hwnd)
            self._prev_foreground_hwnd = 0
        if hide_overlay:
            self.action_bar.setVisible(False)
            self.hide()

    def hide_action_bar(self):
        """Ẩn thanh nút F7/F8 khi người dùng đã chọn Phát qua Mic."""
        self.action_bar.setVisible(False)

    def auto_hide_overlay(self):
        """Đóng chế độ nhập nếu đang mở và ẩn hẳn Overlay khỏi màn hình Game (0% drop FPS)."""
        self.close_chat_mode(restore_focus=True, hide_overlay=True)

    def toggle_chat_mode(self):
        if self._chat_mode:
            self.close_chat_mode(restore_focus=True, hide_overlay=True)
        else:
            self.open_chat_mode()

    def is_chat_mode(self) -> bool:
        return self._chat_mode

    def _on_chat_submit(self):
        text = self.chat_input.text().strip()
        if not text:
            self.close_chat_mode(restore_focus=True, hide_overlay=True)
            return
        self.chat_input.clear()
        self.action_bar.setVisible(False)
        # Ẩn ô chat + trả focus về Game NGAY khi Enter để chấm dứt drop FPS và tránh gõ nhầm
        self.close_chat_mode(restore_focus=True, hide_overlay=False)
        self.lock_badge.setText("⏳ Đang dịch...")
        self.chat_submitted.emit(text)

    def set_action_hotkey_labels(self, copy_hk: str, speak_hk: str):
        self._copy_hk = (copy_hk or "").strip()
        self._speak_hk = (speak_hk or "").strip()
        self.copy_btn.setText(f"📋 Copy [{self._copy_hk}]" if self._copy_hk else "📋 Copy chat")
        self.speak_btn.setText(f"🔊 Phát [{self._speak_hk}]" if self._speak_hk else "🔊 Phát qua Mic")
        if self.action_bar.isVisible():
            self.lock_badge.setText(self._choice_hint_text())

    def _choice_hint_text(self) -> str:
        c_tag = f"[{self._copy_hk}] " if self._copy_hk else ""
        s_tag = f"[{self._speak_hk}] " if self._speak_hk else ""
        return f"✨ {c_tag}Copy • {s_tag}Phát"

    def show_translation_choices(self, translated: str):
        """Hiện 2 nút nhắc phím F7 / F8 ở chế độ xuyên chuột trên Overlay sau khi dịch xong."""
        self._last_translated = (translated or "").strip()
        if self._last_translated and self.isVisible() and not self._chat_mode:
            self.action_bar.setVisible(True)
            self.lock_badge.setText(self._choice_hint_text())

    def _on_copy_clicked(self):
        text = self._last_translated
        if text:
            self.copy_requested.emit(text)

    def _on_speak_clicked(self):
        text = self._last_translated
        if text:
            self.speak_requested.emit(text)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            if obj in (
                getattr(self, "chat_input", None),
                getattr(self, "copy_btn", None),
                getattr(self, "speak_btn", None),
            ):
                self.close_chat_mode(restore_focus=True, hide_overlay=True)
                return True
        return super().eventFilter(obj, event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self._chat_mode and not self.isActiveWindow():
            if (time.monotonic() - self._chat_opened_at) < 0.35:
                return
            self.close_chat_mode(restore_focus=False, hide_overlay=False)

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_dwm_rounded_corners()
        self.setWindowOpacity(self._opacity)
        self._apply_win32_click_through(force=True)
        self._sync_win32_opacity()

    def set_locked(self, locked: bool):
        self._locked = bool(locked)
        self.drag_bar.setVisible(not self._locked)
        self.size_grip.setVisible(not self._locked)
        self.lock_badge.setText("🔒 Click-Through" if self._locked else "🔓 Mở khóa (Kéo chỉnh)")
        self._apply_styles()
        if self.isVisible():
            self._apply_win32_click_through(force=True)

    def is_locked(self) -> bool:
        return self._locked

    def set_appearance(
        self,
        opacity_percent: int = None,
        font_size: int = None,
        show_original: bool = None,
        auto_hide_sec: int = None,
    ):
        if opacity_percent is not None:
            self._opacity = max(20, min(100, int(opacity_percent))) / 100.0
            self.setWindowOpacity(self._opacity)
            if self.isVisible():
                self._apply_win32_click_through(force=True)
                self._sync_win32_opacity()
        if font_size is not None:
            self._font_size = max(10, min(24, int(font_size)))
        if show_original is not None:
            self._show_original = bool(show_original)
        if auto_hide_sec is not None:
            self._auto_hide_sec = max(0, int(auto_hide_sec))
        self._apply_styles()
        self._render_messages()

    def set_status(self, text: str, color: str = "#CBD5E1"):
        self.status_label.setText(text)
        if color != self._last_status_color:
            self._last_status_color = color
            self.status_label.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: 600;")

    def add_message(self, speaker: str, original: str, translated: str):
        self._messages.append((speaker, original, translated))
        self._render_messages()
        if self._auto_hide_sec > 0:
            self._auto_hide_timer.start(self._auto_hide_sec * 1000)
        else:
            self._auto_hide_timer.stop()

    def clear_messages(self):
        self._messages.clear()
        self._auto_hide_timer.stop()
        self._render_messages()

    def _on_auto_hide(self):
        self._messages.clear()
        self._render_messages()

    def _render_messages(self):
        if not self._messages:
            self.feed_label.setText(
                f"<div style='color:#64748B; font-size:{max(10, self._font_size - 1)}px;'>"
                f"Bấm phím gõ nhanh [F10] để chat &amp; dịch vào Mic Game."
                f"</div>"
            )
            return

        blocks = []
        sub_size = max(9, self._font_size - 2)
        for speaker, original, translated in self._messages:
            if speaker == "me":
                tag = "<span style='color:#34D399; font-weight:700;'>[Bạn]</span>"
                text_color = "#ECFDF5"
            else:
                tag = "<span style='color:#38BDF8; font-weight:700;'>[Đồng đội]</span>"
                text_color = "#F8FAFC"

            tr_esc = html.escape(translated or "")
            line = (
                f"<div style='margin-bottom:5px;'>"
                f"<div style='font-size:{self._font_size}px; color:{text_color};'>"
                f"{tag} <b>{tr_esc}</b></div>"
            )
            if self._show_original and original and original.strip() != (translated or "").strip():
                orig_esc = html.escape(original.strip())
                line += (
                    f"<div style='font-size:{sub_size}px; color:#94A3B8; margin-left:6px;'>"
                    f"↳ {orig_esc}</div>"
                )
            line += "</div>"
            blocks.append(line)

        self.feed_label.setText("".join(blocks))

    def mousePressEvent(self, event):
        if not self._locked and event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not self._locked and self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if not self._locked and self._drag_pos is not None:
            self._drag_pos = None
            g = self.geometry()
            self.geometry_changed.emit(g.x(), g.y(), g.width(), g.height())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._locked and self.isVisible():
            g = self.geometry()
            self.geometry_changed.emit(g.x(), g.y(), g.width(), g.height())

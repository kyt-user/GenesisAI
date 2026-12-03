"""蓝色大肥鱼桌宠：GStreamer 透明动画、气泡与会话状态机。"""

import random
import threading
from datetime import datetime
from pathlib import Path

import gi
gi.require_version('Gst', '1.0')
from gi.repository import Gst

Gst.init(None)

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QImage, QPainter, QPainterPath, QPen,
                           QPixmap, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument)
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QPushButton, QWidget

from genesisai.app.pet_policy import Context, Policy

ASSETS = Path(__file__).with_name('assets') / 'pet'
FISH = ASSETS / 'fish'
SPRITE_WIDTH = 498
SPRITE_HEIGHT = 280
DECODE_WIDTH = 640
DECODE_HEIGHT = 360
EVENT_INTERVAL_SECONDS = 40
BUBBLE_DWELL_SECONDS = 30
BUBBLE_LINE_HEIGHT = 22
TYPEWRITER_INTERVAL_MS = 36
REPLY_LIMIT = 300

STATUS_LABELS = {
    'idle': '', 'running': '正在工作',
    'awaiting_input': '等待回答', 'awaiting_confirmation': '等待确认',
    'completed': '已完成', 'failed': '执行失败', 'partial': '部分完成',
    'interrupted': '已中断', 'limit_reached': '已达上限', 'cancelled': '已取消',
}
STATUS_CLIPS = {
    'running': ('写代码', True),
    'awaiting_input': ('工作状态-思考冒泡', True),
    'awaiting_confirmation': ('工作状态-思考冒泡', True),
    'completed': ('工作状态-雀跃庆祝', False),
    'failed': ('工作状态-垂头叹气冒汗', False),
    'interrupted': ('工作状态-垂头叹气冒汗', False),
    'limit_reached': ('工作状态-垂头叹气冒汗', False),
}
INK = QColor('#506098')
CREAM = QColor('#FFFBF4')


class VideoPlayer(QObject):
    """GStreamer 解码透明 WebM，帧经信号送 UI 线程；移植自 LinuxVideoPlayer。"""

    frame = Signal(QImage)
    finished = Signal()
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._generation = 0
        self._pipeline = None

    def play(self, path, rate=1.0, loop=False):
        with self._lock:
            self._invalidate()
            self._generation += 1
            generation = self._generation
        threading.Thread(target=self._decode, args=(str(path), rate, loop, generation),
                         daemon=True).start()

    def stop(self):
        with self._lock:
            self._invalidate()
            self._generation += 1

    def _invalidate(self):
        if self._pipeline is not None:
            self._pipeline.set_state(Gst.State.NULL)
            self._pipeline = None

    def _decode(self, path, rate, loop, generation):
        text = (f'filesrc location="{path}" ! matroskademux ! vp9parse ! vp9alphadecodebin '
                f'! videoconvertscale ! video/x-raw,format=RGBA,width={DECODE_WIDTH},height={DECODE_HEIGHT} '
                f'! appsink name=frames sync=true max-buffers=1 drop=true')
        try:
            pipeline = Gst.parse_launch(text)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        with self._lock:
            if generation != self._generation:
                pipeline.set_state(Gst.State.NULL)
                return
            self._pipeline = pipeline
        sink = pipeline.get_by_name('frames')
        pipeline.set_state(Gst.State.PLAYING)
        pipeline.get_state(2 * Gst.SECOND)
        if rate != 1.0:
            pipeline.seek(rate, Gst.Format.TIME,
                          Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                          Gst.SeekType.SET, 0, Gst.SeekType.NONE, 0)
        count = 0
        error = None
        while True:
            with self._lock:
                if generation != self._generation:
                    break
            sample = sink.emit('pull-sample')
            if sample is None:
                break
            buffer = sample.get_buffer()
            ok, info = buffer.map(Gst.MapFlags.READ)
            if not ok:
                continue
            image = QImage(info.data, DECODE_WIDTH, DECODE_HEIGHT, DECODE_WIDTH * 4,
                           QImage.Format.Format_RGBA8888).copy()
            buffer.unmap(info)
            count += 1
            self.frame.emit(image)
        message = pipeline.get_bus().timed_pop_filtered(
            2 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
        if message is not None and message.type == Gst.MessageType.ERROR:
            error = str(message.parse_error()[0])
        with self._lock:
            stale = generation != self._generation
            if self._pipeline is pipeline:
                self._pipeline = None
        pipeline.set_state(Gst.State.NULL)
        if stale:
            return
        if error is not None:
            self.failed.emit(error)
        elif loop:
            self.play(path, rate, loop)
        elif count == 0:
            self.failed.emit('动画没有生成可显示的帧。')
        else:
            self.finished.emit()


class BubbleWindow(QWidget):
    """奶油色对话气泡：圆角矩形 + 下尾三角，逐字显示，移植自 LinuxVisuals/LinuxPetWindow。"""

    def __init__(self, pet):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.pet = pet
        self.full_text = ''
        self.shown = 0
        self._doc = QTextDocument(self)
        self._doc.setDocumentMargin(0)
        self._doc.setDefaultFont(QFont(self.font_family, 17))
        self._doc.setTextWidth(270)
        self.close_button = QPushButton('×', self)
        self.close_button.setFixedSize(22, 22)
        self.close_button.setStyleSheet(
            'QPushButton { color: #506098; background: transparent; border: none; font-size: 15px; }')
        self.close_button.clicked.connect(self.hide)
        self.typing = QTimer(self)
        self.typing.timeout.connect(self._type_step)
        self.dwell = QTimer(self)
        self.dwell.setSingleShot(True)
        self.dwell.timeout.connect(self.hide)

    font_family = 'Sans Serif'

    def show_text(self, text, immediate=False):
        self.full_text = text
        self.shown = len(text) if immediate else 0
        self._set_text(text if immediate else '')
        self._resize_to_full_text()
        self.reposition()
        self.show()
        self.dwell.stop()
        self.typing.stop()
        if immediate:
            self.dwell.start(BUBBLE_DWELL_SECONDS * 1000)
        else:
            self.typing.start(TYPEWRITER_INTERVAL_MS)

    @property
    def displayed_text(self):
        return self._doc.toPlainText()

    def _set_text(self, text):
        self._doc.setPlainText(text)
        # 该字体自然行高约 30px，过松；固定行高收紧排版。
        cursor = QTextCursor(self._doc)
        cursor.select(QTextCursor.SelectionType.Document)
        block = QTextBlockFormat()
        block.setLineHeight(float(BUBBLE_LINE_HEIGHT), QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        cursor.mergeBlockFormat(block)
        char = QTextCharFormat()
        char.setForeground(INK)
        cursor.mergeCharFormat(char)
        self.update()

    def _type_step(self):
        self.shown = min(len(self.full_text), self.shown + 1)
        self._set_text(self.full_text[:self.shown])
        if self.shown >= len(self.full_text):
            self.typing.stop()
            self.dwell.start(BUBBLE_DWELL_SECONDS * 1000)

    def _resize_to_full_text(self):
        self._set_text(self.full_text)
        size = self._doc.size()
        width = int(size.width()) + 32
        height = int(size.height()) + 46
        self.setFixedSize(width, height)
        self.close_button.move(width - 26, 6)
        self._set_text(self.full_text[:self.shown])

    def reposition(self):
        area = self.pet.screen().availableGeometry()
        pet_pos = self.pet.pos()
        width, height = self.width(), self.height()
        x = pet_pos.x() + SPRITE_WIDTH // 2 - width // 2
        y = pet_pos.y() + round(SPRITE_HEIGHT * 58 / 360) - height - 10
        if y < area.y():
            y = pet_pos.y() + round(SPRITE_HEIGHT * 336 / 360) + 10
        x = max(area.x() + 8, min(x, area.right() - width - 8))
        y = max(area.y() + 8, min(y, area.bottom() - height - 8))
        self.move(x, y)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width(), self.height()
        body = height - 12
        rect = QPainterPath()
        rect.addRoundedRect(0.75, 0.75, width - 1.5, body - 1.5, 24, 24)
        apex = width * 0.65
        tail = QPainterPath()
        tail.moveTo(apex - 12, body - 3)
        tail.lineTo(apex, height - 1)
        tail.lineTo(apex + 12, body - 3)
        tail.closeSubpath()
        # 布尔并集出单一轮廓，尾巴与主体无缝相接，避免重叠子路径的填充洞与接缝描边。
        shape = rect.united(tail)
        painter.fillPath(shape, CREAM)
        painter.setPen(QPen(INK, 1.5))
        painter.drawPath(shape)
        painter.setPen(QPen(INK))
        painter.translate(16, 16)
        self._doc.drawContents(painter)
        painter.end()


class FishPetWindow(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle('蓝色大肥鱼')
        self.setToolTip('左键拖动 · 右键菜单')
        self.setFixedSize(SPRITE_WIDTH, SPRITE_HEIGHT)
        self.sprite = QLabel(self)
        self.sprite.setGeometry(0, 0, SPRITE_WIDTH, SPRITE_HEIGHT)
        self.sprite.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.policy = Policy.load(FISH)
        self.context = Context(datetime.now())
        self.rng = random.Random()
        self.player = VideoPlayer()
        self.player.frame.connect(self._present)
        self.player.finished.connect(self._clip_finished)
        self.player.failed.connect(self._clip_failed)
        self.bubble = BubbleWindow(self)
        self.phase = 'startup'
        self.status = 'idle'
        self.drag_offset = None
        self.dragging = False
        self.press_pos = None
        self.next_event = datetime.now().timestamp() + EVENT_INTERVAL_SECONDS
        self.greeting_active = False
        self.exiting = False
        self.failures = 0

    def start(self):
        self._play(self.policy.find('女仆屈膝礼仪'), rate=1.5)
        hour = datetime.now().hour
        period = '早上' if 5 <= hour <= 10 else '中午' if 11 <= hour <= 13 else '下午' if 14 <= hour <= 17 else '晚上'
        self.greeting_active = True
        self.bubble.show_text(f'主人{period}好，鱼鱼给主人请安啦~', immediate=True)

    def _play(self, rule, rate=1.0, loop=False):
        if self.greeting_active and rule.id != '女仆屈膝礼仪':
            self.greeting_active = False
            self.bubble.hide()
        self.player.play(FISH / rule.file, rate=rate, loop=loop)

    def _present(self, image):
        self.failures = 0
        self.sprite.setPixmap(QPixmap.fromImage(image).scaled(
            SPRITE_WIDTH, SPRITE_HEIGHT, Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def _clip_failed(self, message):
        self.failures += 1
        if self.exiting:
            QApplication.quit()
        elif self.failures >= 3:
            self.phase = 'broken'
            self.bubble.show_text('主人，动画解码失败了，请检查系统 GStreamer 插件哦~', immediate=True)
        else:
            self._clip_finished()

    def _idle(self):
        self.phase = 'idle'
        self.context.local_time = datetime.now()
        self._play(self.policy.choose('Idle', self.context, self.rng))

    def _clip_finished(self):
        if self.exiting:
            QApplication.quit()
            return
        if self.phase == 'broken':
            return
        if self.phase == 'startup':
            self.next_event = datetime.now().timestamp() + EVENT_INTERVAL_SECONDS
            self._idle()
            return
        if self.phase == 'drag':
            return
        if self.phase == 'status':
            clip = STATUS_CLIPS.get(self.status)
            if clip and clip[1]:
                return
            self._idle()
            return
        if datetime.now().timestamp() >= self.next_event:
            self.next_event = datetime.now().timestamp() + EVENT_INTERVAL_SECONDS
            self.phase = 'event'
            self.context.local_time = datetime.now()
            self._play(self.policy.choose('Event', self.context, self.rng))
        else:
            self._idle()

    def set_status(self, status):
        self.status = status if status in STATUS_LABELS else 'idle'
        label = STATUS_LABELS[self.status]
        if label:
            self.bubble.show_text(label, immediate=True)
        clip = STATUS_CLIPS.get(self.status)
        if clip:
            self.phase = 'status'
            self._play(self.policy.find(clip[0]), loop=clip[1])
        elif self.phase == 'status':
            self._idle()

    def say(self, text):
        text = text.strip()
        if len(text) > REPLY_LIMIT:
            text = text[:REPLY_LIMIT] + '…'
        if text:
            self.bubble.show_text(text)

    def request_close(self):
        if self.exiting:
            return
        self.exiting = True
        self.phase = 'exit'
        self.player.stop()
        # 礼仪原片 10 秒，道别用 2 倍速避免 CLI 退出等待过久。
        self._play(self.policy.find('女仆屈膝礼仪'), rate=2.0)
        self.bubble.show_text('主人再见~鱼鱼喜欢主人哦', immediate=True)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            menu = QMenu(self)
            menu.addAction('关闭桌宠', self.request_close)
            menu.exec(event.globalPosition().toPoint())
        elif event.button() == Qt.MouseButton.LeftButton:
            self.press_pos = event.globalPosition().toPoint()
            self.drag_offset = self.press_pos - self.pos()
            self.dragging = False

    def mouseMoveEvent(self, event):
        if self.drag_offset is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return
        target = event.globalPosition().toPoint() - self.drag_offset
        if not self.dragging and (event.globalPosition().toPoint() - self.press_pos).manhattanLength() > 4:
            self.dragging = True
            self.phase = 'drag'
            self._play(self.policy.find('被鼠标拖拽悬空反馈'), rate=1.5, loop=True)
        if self.dragging:
            self.move(target)
            self.bubble.reposition()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.drag_offset is None:
            return
        self.drag_offset = None
        if self.dragging:
            self.dragging = False
            clip = STATUS_CLIPS.get(self.status)
            if clip:
                self.phase = 'status'
                self._play(self.policy.find(clip[0]), loop=clip[1])
            else:
                self._idle()
        elif not self.exiting:
            self.phase = 'click'
            self.context.local_time = datetime.now()
            self._play(self.policy.choose('Click', self.context, self.rng))

    def moveEvent(self, event):
        super().moveEvent(event)
        if getattr(self, 'bubble', None) is not None:
            self.bubble.reposition()

    def closeEvent(self, event):
        if not self.exiting:
            event.ignore()
            self.request_close()


def run_window(channel):
    app = QApplication([])
    family = QFontDatabase.applicationFontFamilies(
        QFontDatabase.addApplicationFont(str(ASSETS / 'LemiXiaoNaiPaoTi.ttf')))
    if family:
        BubbleWindow.font_family = family[0]
    window = FishPetWindow()
    area = window.screen().availableGeometry()
    window.move(area.right() - window.width() - 24, area.bottom() - window.height() - 24)

    def receive():
        try:
            while channel.poll():
                message = channel.recv()
                kind = message.get('type')
                if kind == 'status':
                    window.set_status(message['status'])
                elif kind == 'say':
                    window.say(message['text'])
                elif kind == 'close':
                    window.request_close()
        except (EOFError, OSError):
            window.request_close()

    timer = QTimer(window)
    timer.timeout.connect(receive)
    timer.start(80)
    window.show()
    window.start()
    channel.send(None)
    app.exec()
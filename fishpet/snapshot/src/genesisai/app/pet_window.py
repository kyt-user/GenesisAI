"""蓝色大肥鱼桌宠：FFmpeg 透明动画、气泡与会话状态机。"""

import math
import random
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from imageio_ffmpeg import get_ffmpeg_exe

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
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
DECODE_FPS = 60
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
    """随 pet 依赖安装的 FFmpeg 解码 RGBA；Qt 线程只呈现当前动画。"""

    frame = Signal(QImage)
    finished = Signal()
    failed = Signal(str)
    _decoded = Signal(int, QImage)
    _ended = Signal(int, str)

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._generation = 0
        self._cancel = threading.Event()
        self._process = None
        self._thread = None
        self._decoded.connect(self._present_frame)
        self._ended.connect(self._finish)

    def play(self, path, rate=1.0, loop=False):
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError('动画播放速度必须为有限正数。')
        self.stop()
        self._cancel = threading.Event()
        self._thread = threading.Thread(
            target=self._decode, args=(Path(path), rate, loop, self._generation, self._cancel),
            name='GenesisPetVideo', daemon=True)
        self._thread.start()

    def stop(self):
        with self._lock:
            self._generation += 1
            self._cancel.set()
            if self._process is not None and self._process.poll() is None:
                self._process.kill()
        # kill 会解除管道读取的阻塞；工作线程负责 wait 和关闭句柄。
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    @Slot(int, QImage)
    def _present_frame(self, generation, image):
        if generation == self._generation:
            self.frame.emit(image)

    @Slot(int, str)
    def _finish(self, generation, error):
        if generation == self._generation:
            if error:
                self.failed.emit(error)
            else:
                self.finished.emit()

    def _decode(self, path, rate, loop, generation, cancel):
        error = ''
        try:
            while not cancel.is_set():
                self._decode_clip(path, rate, generation, cancel)
                if not loop:
                    break
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            error = str(exc)
        if not cancel.is_set():
            self._ended.emit(generation, error)

    def _decode_clip(self, path, rate, generation, cancel):
        if not path.is_file():
            raise FileNotFoundError(f'找不到桌宠动画：{path}')
        # 原生 vp9 解码器会丢弃 alpha，必须在输入前选择 libvpx-vp9。
        command = [
            get_ffmpeg_exe(), '-hide_banner', '-loglevel', 'error', '-nostdin',
            '-c:v', 'libvpx-vp9', '-threads', '2', '-i', str(path),
            '-map', '0:v:0', '-an', '-sn', '-dn', '-filter_threads', '1',
            '-vf', f'setpts=(PTS-STARTPTS)/{rate},fps={DECODE_FPS},scale={DECODE_WIDTH}:{DECODE_HEIGHT}',
            '-c:v', 'rawvideo', '-threads', '1', '-pix_fmt', 'rgba', '-f', 'rawvideo', 'pipe:1',
        ]
        frame_size = DECODE_WIDTH * DECODE_HEIGHT * 4
        # stderr 写入临时文件，避免错误输出填满管道后卡住解码进程。
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            try:
                with self._lock:
                    if cancel.is_set():
                        process.kill()
                    else:
                        self._process = process
                count = 0
                started = None
                while not cancel.is_set():
                    data = process.stdout.read(frame_size)
                    if not data:
                        break
                    if len(data) != frame_size:
                        raise RuntimeError('桌宠动画解码帧不完整。')
                    if started is None:
                        started = time.monotonic()
                    if cancel.wait(max(0, started + count / DECODE_FPS - time.monotonic())):
                        return
                    image = QImage(data, DECODE_WIDTH, DECODE_HEIGHT, DECODE_WIDTH * 4,
                                   QImage.Format.Format_RGBA8888).copy()
                    self._decoded.emit(generation, image)
                    count += 1
                if cancel.is_set():
                    return
                result = process.wait(timeout=2)
                if result:
                    errors.seek(0)
                    detail = errors.read(4000).decode('utf-8', errors='replace').strip()
                    raise RuntimeError(f'桌宠动画解码失败（{result}）：{detail}')
                if not count:
                    raise RuntimeError('动画没有生成可显示的帧。')
                cancel.wait(max(0, started + count / DECODE_FPS - time.monotonic()))
            finally:
                with self._lock:
                    if process.poll() is None:
                        process.kill()
                    if self._process is process:
                        self._process = None
                process.wait()
                process.stdout.close()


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
            self.bubble.show_text('主人，动画没能播放，请检查动画文件或重新安装桌宠依赖哦~', immediate=True)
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
    try:
        window.show()
        window.start()
        channel.send(None)
        app.exec()
    finally:
        timer.stop()
        window.player.stop()

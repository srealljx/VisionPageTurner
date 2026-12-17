"""Standalone geometry workbench with explicit opt-in live capture."""
import time
from queue import Empty
from types import SimpleNamespace
import sys
import os
from pathlib import Path

import numpy as np
from mediapipe.tasks.python.vision.face_landmarker import FaceLandmarksConnections as Links
from PySide6.QtCore import Qt, QPointF, QRectF, QTimer, QLineF
from PySide6.QtGui import QColor, QPainter, QPen, QFontDatabase
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QSlider, QSpinBox, QCheckBox, QFileDialog, QMessageBox, QComboBox)

from geometry_live import Capture
from geometry_regions import RegionalPose, REGIONS
from geometry_board_dialog import BoardDialog
from geometry_study_dialog import StudyDialog
from geometry_calibration import load_profile
from geometry_frames import Experiment, Frame, packet
from geometry_reference import Initializer, Reference, continuous_time, relative, quality, paired_features
from head_geometry import IDS

CYAN, GOLD, RED, DIM = '#51ddcd', '#ffc16c', '#ff7b81', '#90a8c5'
EDGES = sorted({tuple(sorted([e.start, e.end])) for e in Links.FACE_LANDMARKS_TESSELATION})
CONTOURS = [(e.start, e.end) for e in Links.FACE_LANDMARKS_CONTOURS]


def line(p, a, b, color, width=1):
    p.setPen(QPen(QColor(color), width))
    p.drawLine(QPointF(*a), QPointF(*b))


def dot(p, a, color, radius=3):
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QPointF(*a), radius, radius)


def text(p, x, y, label, color=DIM):
    p.setPen(QColor(color))
    p.drawText(QPointF(x, y), label)


def wire(p, pts, full=True):
    for edges, color in [(EDGES, '#264760'), (CONTOURS, '#719bbc')]:
        if not full and edges is EDGES:
            continue
        p.setPen(QPen(QColor(color), .85))
        p.drawLines([QLineF(QPointF(*pts[i]), QPointF(*pts[j])) for i, j in edges])


class View(QWidget):
    def __init__(self, host, kind):
        super().__init__()
        self.host, self.kind = host, kind
        self.setMinimumSize(290, 105 if kind == 'curve' else 292)
        self.reset()

    def reset(self):
        self.az, self.el, self.zoom = -.94, .28, 1.
        self.update()

    def mousePressEvent(self, event):
        self.last = event.position()
        if self.kind == 'curve' and self.host.worker is None:
            self.host.pause()
            self.host.seek.setValue(round((self.last.x()-16)/(self.width()-32)*self.host.seek.maximum()))

    def mouseMoveEvent(self, event):
        if self.kind == 'space':
            d = event.position()-self.last
            self.last = event.position()
            self.az += d.x()*.01
            self.el = np.clip(self.el+d.y()*.01, -1.5, 1.5)
            self.update()

    def wheelEvent(self, event):
        if self.kind == 'space':
            self.zoom = np.clip(self.zoom*1.15**(event.angleDelta().y()/120), .35, 6)
            self.update()

    def mouseDoubleClickEvent(self, event):
        self.reset()

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            p.setBrush(QColor('#101e30'))
            p.setPen(QColor('#243851'))
            p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 9, 9)
            self.w, self.h = self.width(), self.height()
            getattr(self, self.kind)(p, self.host.frame)
        finally:
            p.end()

    def plane(self, p, f):
        text(p, 17, 25, '图像平面    /    局部等比放大', '#e2edff')
        if f.observed is None:
            text(p, 18, self.h/2, f.reason, RED)
            return
        pts = f.observed
        mid = (pts.max(0)+pts.min(0))/2
        s = min((self.w-68)/max(np.ptp(pts[:, 0]), 1), (self.h-104)/max(np.ptp(pts[:, 1]), 1))
        def xy(a):
            return (a-mid)*s+[self.w/2, self.h/2]
        wire(p, xy(pts))
        for j, n in enumerate(IDS):
            a = xy(pts[n])
            if f.fit:
                b = xy(f.projected[j])
                color = GOLD if j in f.fit.indices else RED
                line(p, a, b, color, 1.7)
                p.setPen(QPen(QColor(color), 1.5))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(*b), 5, 5)
            dot(p, a, CYAN, 2.8)
            if self.host.labels.isChecked():
                text(p, a[0]+6, a[1]-5, str(n))
        text(p, 16, self.h-15, '● 观测点', CYAN)
        text(p, 104, self.h-15, '○ 重投影', GOLD)
        text(p, 198, self.h-15, '○ 外点', RED)

    def space(self, p, f):
        text(p, 17, 25, '头部坐标系    /    正交视图', '#e2edff')
        ca, sa, ce, se = np.cos(self.az), np.sin(self.az), np.cos(self.el), np.sin(self.el)
        axes = np.array([[ca, 0, -sa], [-sa*se, -ce, -ca*se]])
        scale = self.zoom*min(self.w/101, (self.h-76)/72)
        def xy(a):
            return (np.asarray(a)-[0, 0, 33]) @ axes.T*scale+[self.w*.49, self.h*.46]
        p.save()
        p.setClipRect(QRectF(1, 33, self.w-2, self.h-72))
        for x in range(-40, 41, 10):
            line(p, xy([x, -13, -10]), xy([x, -13, 90]), '#213650')
        for z in range(-10, 91, 10):
            line(p, xy([-40, -13, z]), xy([40, -13, z]), '#213650')
        wire(p, xy(self.host.exp.xyz))
        origin = xy(np.zeros(3))
        for i, c in enumerate([RED, CYAN, '#87acff']):
            a = xy(np.eye(3)[i]*15)
            line(p, origin, a, c, 2)
            text(p, *a, 'XYZ'[i], c)
        if self.host.anchor is not None:
            base = xy(self.host.anchor.center)
            dot(p, base, '#b79aff', 5)
            text(p, base[0]+8, base[1]+14, '初始', '#b79aff')
            if f.fit:
                line(p, base, xy(f.fit.center), '#b79aff', 2)
        if f.fit:
            r, center = f.fit.rotation, f.fit.center
            camera = xy(center)
            corners = xy(center+np.array([[-6,-4,9],[6,-4,9],[6,4,9],[-6,4,9]]) @ r)
            for i, pt in enumerate(corners):
                line(p, camera, pt, CYAN, 1.5)
                line(p, pt, corners[i-1], CYAN, 1.5)
            line(p, camera, xy(center+r[2]*28), '#419d9c', 1.6)
            dot(p, camera, CYAN, 4)
            text(p, camera[0]-15, camera[1]-13, 'PnP', CYAN)
            if f.truth is not None:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(GOLD), 2))
                p.drawEllipse(QPointF(*xy(f.truth)), 7, 7)
        else:
            text(p, 16, 55, f.reason, RED)
        p.restore()
        text(p, 15, self.h-15, '拖动旋转 · 滚轮缩放 · 双击复位')
        if f.truth is not None:
            text(p, self.w-92, self.h-15, '○ 真值', GOLD)

    def curve(self, p, f):
        exp = self.host.exp
        text(p, 16, 23, '内点 RMS  /  0–4 px', CYAN)
        text(p, 193, 23, '角度差  /  0–10°', GOLD)
        text(p, self.w-247, 23, '实时窗口 · 红线为拒绝帧 · 超量程截顶' if self.host.worker else '红线为拒绝帧 · 超量程截顶 · 点击跳转')
        def x(i):
            return 16+(self.w-32)*i/max(1, len(exp.times)-1)
        top, bottom = 35, self.h-12
        for j in range(3):
            y = top+(bottom-top)*j/2
            line(p, [16,y], [self.w-16,y], '#293e57')
        for i, frame in exp.cache.items():
            if not frame.fit:
                line(p, [x(i),top], [x(i),bottom], RED)
                continue
            prev = exp.cache.get(i-1)
            for key, maximum, color in [('rms',4,CYAN),('delta',10,GOLD)]:
                def point(j, obj):
                    v = obj.fit.rms if key=='rms' else obj.delta
                    if v is not None:
                        return [x(j), bottom-min(v/maximum,1)*(bottom-top)]
                a = point(i, frame)
                b = point(i-1, prev) if prev and prev.fit else None
                if a and b:
                    line(p, a, b, color, 1.6)
                elif a:
                    dot(p, a, color, 1.5)
        pos = x(self.host.seek.value())
        line(p, [pos,top-4], [pos,bottom+4], '#f1f5ff', 1.5)

class Viewer(QWidget):
    def __init__(self):
        super().__init__()
        if 'Microsoft YaHei' not in QFontDatabase.families():
            fonts = Path(os.environ.get('WINDIR', 'C:/Windows'))/'Fonts'
            for file in ('msyh.ttc', 'msyhbd.ttc'):
                if (fonts/file).exists():
                    QFontDatabase.addApplicationFont(str(fonts/file))
        self.resize(1140, 780)
        self.setWindowTitle('SRTPVision   /   三维位姿实验室')
        self.setStyleSheet("""
        QWidget {background:#091321;color:#dce9fb;font: 13px "Microsoft YaHei UI";}
        QPushButton,QComboBox,QSpinBox {background:#172941;border:1px solid #314663;
            border-radius:5px;padding:6px 9px;}
        QPushButton:hover {background:#254768;}
        QPushButton:disabled,QSpinBox:disabled,QCheckBox:disabled {color:#60738d;}
        QPushButton#play {background:#51ddcd;color:#09202c;font-weight:bold;}
        QLabel#metric {background:#101e30;border-radius:7px;padding:10px;color:#ddedff;}
        QCheckBox::indicator {border:1px solid #6584a5; border-radius:3px; width:13px;height:13px;}
        QCheckBox::indicator:checked {background:#51ddcd;border-color:#51ddcd;}
        QSpinBox::up-button,QSpinBox::down-button {background:#355270;width:17px;}
        QSlider::groove:horizontal {height:5px;background:#2a4059;}
        QSlider::sub-page:horizontal {background:#51ddcd;}
        QSlider::handle:horizontal {background:#c8fff5;width:12px;margin:-5px 0;border-radius:5px;}
        """)
        self.worker = self.anchor = None
        self.initializer = self.live_size = None
        self.closing = False
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.poll_camera)
        self.data = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.advance)
        self.loader = QTimer(self)
        self.loader.timeout.connect(self.fill)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(11)

        def row():
            box = QHBoxLayout()
            box.setSpacing(9)
            layout.addLayout(box)
            return box

        def button(box, title, action):
            b = QPushButton(title)
            b.clicked.connect(action)
            box.addWidget(b)
            return b

        top = row()
        title = QLabel('三维位姿实验室')
        title.setStyleSheet('font-size:21px;font-weight:bold')
        top.addWidget(title)
        self.mode = QLabel()
        self.mode.setStyleSheet('color:#51ddcd')
        top.addWidget(self.mode)
        top.addStretch()
        self.robust = QCheckBox('实时稳健求解')
        self.robust.setToolTip('仅开启实时后使用，建议加载标定内参。连续权重减少轮廓点切换造成的跳变。个人几何实验不受影响。')
        top.addWidget(self.robust)
        self.regional = QCheckBox('区域复核')
        self.regional.setToolTip('仅实时稳健求解可选。检查同一区域关键点是否一起偏移。仅有合成证据，不能判定实际遮挡。')
        self.regional.setEnabled(False)
        self.robust.toggled.connect(self.toggle_regional)
        top.addWidget(self.regional)
        top.addWidget(QLabel('摄像头'))
        self.index = QSpinBox()
        self.index.setRange(0, 99)
        top.addWidget(self.index)
        self.live = button(top, '开启实时', self.toggle_camera)
        self.synthetic = button(top, '合成轨迹', lambda: self.load(None))
        self.history = button(top, '打开采集批次', self.open_file)
        self.export_button = button(top, '导出逐帧 CSV', self.save)
        controls = row()

        def spin(label, lo, hi, initial):
            controls.addWidget(QLabel(label))
            box = QSpinBox()
            box.setRange(lo, hi)
            box.setValue(initial)
            box.setKeyboardTracking(False)
            box.valueChanged.connect(self.rebuild)
            controls.addWidget(box)
            return box

        self.focal = spin('假设焦距 / 图宽 (%)', 35, 180, 80)
        self.scale = spin('真实脸模 (%)', 70, 130, 100)
        self.noise = spin('噪声 (px)', 0, 8, 1)
        self.bad = QCheckBox('两个异常点')
        self.bad.toggled.connect(self.rebuild)
        controls.addWidget(self.bad)
        controls.addStretch()
        self.study = button(controls, "个人几何实验", self.personal_study)
        self.profile = None
        self.board = button(controls, '相机标定', self.calibrate_camera)
        self.import_k = button(controls, '加载内参', self.import_profile)
        self.clear_k = button(controls, '清除内参', self.clear_profile)
        self.clear_k.setEnabled(False)
        self.index.valueChanged.connect(self.clear_profile)
        self.labels = QCheckBox('点号')
        controls.addWidget(self.labels)
        ref = row()
        self.set_ref = button(ref, '设为初始位置', self.mark)
        self.auto_ref = button(ref, '自动取参考', self.begin_reference)
        self.auto_ref.setToolTip('仅实时模式。单人自然睁眼，保持头部平稳 3–5 秒。仅测相对头姿。')
        self.clear_ref = button(ref, '清除参考', self.reset_reference)
        self.two_point = button(ref, '双点动作校准', self.two_point_study)
        self.offset = QLabel()
        self.offset.setStyleSheet('color:#c5b0ff')
        ref.addWidget(self.offset, 1)
        metrics = row()
        self.metrics = []
        for stretch in [2, 2, 2, 3]:
            label = QLabel()
            label.setObjectName('metric')
            metrics.addWidget(label, stretch)
            self.metrics.append(label)
        views = QHBoxLayout()
        layout.addLayout(views, 1)
        self.plane = View(self, 'plane')
        self.space = View(self, 'space')
        self.labels.toggled.connect(self.plane.update)
        views.addWidget(self.plane)
        views.addWidget(self.space)
        self.curve = View(self, 'curve')
        self.curve.setFixedHeight(119)
        layout.addWidget(self.curve)
        nav = row()
        self.play = button(nav, '播放', self.toggle)
        self.play.setObjectName('play')
        button(nav, '上一帧', lambda: self.step(-1))
        button(nav, '下一帧', lambda: self.step(1))
        self.seek = QSlider(Qt.Horizontal)
        self.seek.valueChanged.connect(self.show_frame)
        self.seek.sliderPressed.connect(self.pause)
        nav.addWidget(self.seek, 1)
        self.position = QLabel()
        nav.addWidget(self.position)
        self.speed = QComboBox()
        self.speed.addItems(['0.25×','0.5×','1×','2×'])
        self.speed.setCurrentIndex(2)
        nav.addWidget(self.speed)
        self.locked = [self.robust, self.regional, self.study, self.two_point, self.board, self.import_k, self.clear_k, self.index, self.synthetic, self.history, self.export_button,
                       self.focal, self.noise, self.scale, self.bad,
                       *(nav.itemAt(i).widget() for i in range(nav.count()))]
        self.status = QLabel()
        self.status.setStyleSheet('color:#96afcb')
        layout.addWidget(self.status)
        self.rebuild()

    def toggle_regional(self,enabled):
        if not enabled:
            self.regional.setChecked(False)
        self.regional.setEnabled(enabled and self.worker is None)

    def mark(self):
        if self.worker and time.monotonic()-self.last_stamp > 1:
            return
        self.initializer = None
        self.anchor = self.frame.fit
        self.update_reference()

    def begin_reference(self):
        if self.worker and self.live_size and self.frame.fit and time.monotonic()-self.last_stamp <= .5:
            self.anchor = None
            self.initializer = Initializer(self.live_size)
            self.update_reference()

    def reset_reference(self):
        self.initializer = None
        self.anchor = None
        self.update_reference()

    def update_reference(self):
        p = self.frame.fit
        if not p:
            self.anchor = None
        self.set_ref.setEnabled(bool(p))
        pending = self.initializer is not None and not self.initializer.failure
        self.auto_ref.setEnabled(bool(self.worker and self.live_size and p and not pending))
        self.auto_ref.setText('重新取参考' if isinstance(self.anchor,Reference) else '自动取参考')
        self.clear_ref.setEnabled(bool(self.anchor or self.initializer))
        self.clear_ref.setText('取消取样' if pending else '清除参考')
        msg = '保持自然姿态后设定参考 · 失跟时清除 · 仅本次有效'
        if self.initializer:
            msg = self.initializer.message
        if self.anchor:
            a = self.anchor
            xyz = '   '.join(f'{v:+.2f}' for v in p.center-a.center)
            _,dist,angle = relative(p,a)
            prefix = f'自动 {a.retained}/{a.total} 帧' if isinstance(a,Reference) else '手动'
            msg = f'{prefix}    光心 ΔXYZ（模板单位）  {xyz}     相对转角 {angle:.2f}°     距离变化 {dist:+.1%}'
            if isinstance(a,Reference):
                problem = quality(self.frame,self.live_size)
                if problem:
                    msg += '\n暂停方向对照 · '+problem
                else:
                    angles,_,light = paired_features(self.frame,a,self.exp.xyz)
                    msg += (f'\n初始头轴 X / Y    几何 {angles[0]:+.1f}° / {angles[1]:+.1f}°'
                            f'    二维近似 {light[0]:+.1f}° / {light[1]:+.1f}°    仅头动')
        self.offset.setText(msg)
        self.space.update()

    def two_point_study(self):
        from geometry_two_point_dialog import TwoPointDialog
        self.pause()
        dialog = TwoPointDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def personal_study(self):
        self.pause()
        dialog = StudyDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def calibrate_camera(self):
        self.pause()
        dialog = BoardDialog(self, self.index.value())
        if dialog.exec():
            self.apply_profile(dialog.profile)
        dialog.deleteLater()

    def import_profile(self):
        self.pause()
        path,_ = QFileDialog.getOpenFileName(self, '选择与当前镜头、对焦和裁剪一致的文件', '', '标定文件 (*.json)')
        if path:
            try:
                profile = load_profile(path, self.index.value())
            except (ValueError, OSError, RecursionError) as exc:
                QMessageBox.warning(self, '加载失败', str(exc))
                return
            if QMessageBox.question(self, '确认相机配置',
                    '请核对摄像头、对焦、变焦和裁剪均与标定时一致。机号无法唯一标识设备。应用到实时模式？',
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                self.apply_profile(profile)

    def apply_profile(self, profile):
        self.profile = profile
        self.clear_k.setEnabled(profile is not None)
        self.import_k.setText('加载内参' if not profile else '实时已标定')
        self.import_k.setToolTip('仅实时模式使用。点击可加载其他文件。' if profile else '选择标定 JSON')
        self.reset_reference()

    def clear_profile(self):
        self.apply_profile(None)

    def toggle_camera(self):
        if self.worker:
            self.poll.stop()
            self.worker.requestInterruption()
            self.live.setEnabled(False)
            self.live.setText('停止中…')
            self.samples.clear()
            self.display_live(Frame(0, reason='正在释放摄像头'))
            return
        self.pause()
        self.loader.stop()
        self.previous = self.seek.value()
        self.live_size = self.initializer = self.anchor = None
        self.samples = []
        self.exp = SimpleNamespace(xyz=self.exp.xyz, times=[], cache={})
        for control in self.locked:
            control.setEnabled(False)
        self.live.setText('停止实时')
        self.mode.setText('  /  实时 · 仅本机处理')
        self.mode.setStyleSheet('color:'+CYAN)
        self.worker = Capture(self.index.value(), self.exp.xyz, self.focal.value(), self.profile,
                              robust=self.robust.isChecked(),regional=self.regional.isChecked())
        self.worker.finished.connect(self.camera_finished)
        self.last_stamp = time.monotonic()
        self.display_live(Frame(0, reason='等待摄像头'))
        self.samples.clear()
        self.worker.start()
        self.poll.start(30)

    def poll_camera(self):
        now = time.monotonic()
        if now-self.last_stamp > 1 and self.frame.reason != '等待新帧':
            self.display_live(Frame(self.frame.time, reason='等待新帧'))
        try:
            stamp, size, frame = self.worker.frames.get_nowait()
        except Empty:
            return
        if now-stamp > 1:
            self.reset_reference()
            return
        self.last_stamp = stamp
        self.live_size = size
        source = '标定内参' if self.profile else '假设焦距'
        if self.robust.isChecked():
            source += ' · 区域复核' if self.regional.isChecked() else ' · 稳健'
        self.mode.setText(f'  /  实时 {size[0]}×{size[1]} · {source}')
        self.display_live(frame)

    def display_live(self, frame):
        if isinstance(self.anchor, Reference) and not continuous_time(self.frame.time, frame.time):
            self.anchor = None
            self.initializer = Initializer(self.live_size)
            self.initializer.fail('帧时间异常或中断，自动参考已清除，需重新取参考')
        elif self.initializer is not None:
            self.initializer.feed(frame)
            if self.initializer.anchor is not None:
                self.anchor = self.initializer.anchor
                self.initializer = None
        self.samples.append(frame)
        self.samples = self.samples[-120:]
        self.exp.cache = dict(enumerate(self.samples))
        self.exp.times = [f.time for f in self.samples]
        self.seek.blockSignals(True)
        self.seek.setMaximum(len(self.samples)-1)
        self.seek.setValue(self.seek.maximum())
        self.seek.blockSignals(False)
        self.render_frame(frame)

    def camera_finished(self):
        self.poll.stop()
        error = self.worker.error
        self.worker.deleteLater()
        self.worker = self.anchor = self.initializer = self.live_size = None
        self.samples.clear()
        i = self.previous
        for control in self.locked:
            control.setEnabled(True)
        self.toggle_regional(self.robust.isChecked())
        self.clear_k.setEnabled(self.profile is not None)
        for control in (self.noise, self.bad, self.scale):
            control.setEnabled(self.data is None)
        self.live.setEnabled(True)
        self.live.setText('开启实时')
        self.seek.blockSignals(True)
        self.seek.setMaximum(i)
        self.seek.setValue(i)
        self.seek.blockSignals(False)
        self.rebuild()
        if self.closing:
            self.close()
        elif error:
            QMessageBox.warning(self, '已停止实时观察', error)

    def load(self, data):
        self.data = data
        for box in (self.scale, self.noise, self.bad):
            box.setEnabled(data is None)
        self.seek.blockSignals(True)
        self.seek.setValue(0)
        self.seek.blockSignals(False)
        self.rebuild()

    def rebuild(self):
        self.anchor = self.initializer = None
        self.pause()
        self.exp = Experiment(self.data, self.focal.value(), self.scale.value(),
                              self.noise.value(), self.bad.isChecked())
        self.mode.setText({'synthetic':'  /  合成实验 · 真值焦距 80%',
                           'packet':'  /  本地采集 · 无真值',
                           'unverified':'  /  探索 · 未核验来源 · 无真值'}[self.exp.source])
        self.mode.setStyleSheet('color:'+ (GOLD if self.exp.source=='unverified' else CYAN))
        self.seek.setMaximum(len(self.exp.times)-1)
        self.cursor = 0
        self.export_button.setEnabled(False)
        self.loader.start(20)
        self.show_frame()

    def fill(self):
        end = min(len(self.exp.times), self.cursor+6)
        for i in range(self.cursor, end):
            self.exp.get(i)
        self.cursor = end
        if end == len(self.exp.times):
            self.loader.stop()
            self.export_button.setEnabled(True)
        self.curve.update()
        self.summary()

    def summary(self):
        n = len(self.exp.cache)
        failed = sum(item.fit is None for item in self.exp.cache.values())
        f = self.frame
        if f.reason:
            msg = '拒绝帧 · '+f.reason
        elif isinstance(f.fit,RegionalPose):
            ids = '、'.join(map(str,REGIONS[f.fit.omitted_region]))
            msg = f'区域复核 · 本帧未使用点 {ids}，仅为几何异常提示'
        elif f.truth is None:
            msg = '仅比较两种方法的朝向差，无法推断真实精度' if f.reference is not None else '本帧没有有效的 MediaPipe 姿态'
        else:
            msg = f'光心位置误差 {np.linalg.norm(f.fit.center-f.truth):.2f} 模板单位'
        count = f'最近 {n} 次显示' if self.worker else f'已算 {n}/{len(self.exp.times)}'
        info = '标定内参 · 人脸尺度未知' if self.worker and self.profile else '假设内参 · 不作实际测距'
        self.status.setText(f'{msg}     |     {count}，拒绝 {failed} 次     |     {info}')

    def show_frame(self):
        i = self.seek.value()
        self.render_frame(self.exp.get(i))

    def render_frame(self, f):
        i = self.seek.value()
        self.frame = f
        self.update_reference()
        p = f.fit
        self.position.setText(f'{i+1} / {len(self.exp.times)}    {f.time:.2f} s')
        values = [('内点数量', f'{p.inliers} / 16' if p else '—'),
                  ('重投影 RMS', f'{p.rms:.2f} px' if p else '—'),
                  ('旋转误差' if self.data is None and not self.worker else '与 MediaPipe 夹角',
                   f'{f.delta:.2f}°' if f.delta is not None else '—'),
                  ('光心 X / Y / Z · 模板单位', '   '.join(f'{v:+.2f}' for v in p.center) if p else '—')]
        for label, (name, value) in zip(self.metrics, values):
            label.setText(f'<span style="color:#95abc6">{name}</span><br><b style="font-size:16px">{value}</b>')
        self.summary()
        for view in (self.plane, self.space, self.curve):
            view.update()

    def closeEvent(self, event):
        self.pause()
        self.loader.stop()
        if self.worker:
            event.ignore()
            self.closing = True
            self.toggle_camera()
            return
        super().closeEvent(event)

    def pause(self):
        self.timer.stop()
        self.play.setText('播放')

    def toggle(self):
        if self.timer.isActive():
            self.pause()
        else:
            if self.seek.value() == self.seek.maximum():
                self.seek.setValue(0)
            self.schedule()

    def schedule(self):
        i = self.seek.value()
        if i == self.seek.maximum():
            self.pause()
            return
        self.play.setText('暂停')
        dt = self.exp.times[i+1]-self.exp.times[i]
        self.timer.start(max(1, round(1000*min(dt, 3600)/[.25,.5,1,2][self.speed.currentIndex()])))

    def advance(self):
        self.seek.setValue(self.seek.value()+1)
        self.schedule()

    def step(self, offset):
        self.pause()
        self.seek.setValue(self.seek.value()+offset)

    def open_file(self):
        self.pause()
        name, _ = QFileDialog.getOpenFileName(self, '选择本地批次', '', '采集包 (samples.npz)')
        if name:
            try:
                missing = not Path(name).with_name('manifest.json').exists()
                if missing and QMessageBox.question(
                        self, '缺少采集清单', '此文件无法核对原始摘要与方向约定。仅限可信本地文件。按未镜像、无旋转进行探索？',
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
                self.load(packet(name, allow_unverified=missing))
            except Exception as exc:
                QMessageBox.warning(self, '无法读取批次', str(exc))

    def save(self):
        self.pause()
        name, _ = QFileDialog.getSaveFileName(self, '导出新文件', 'geometry.csv', 'CSV (*.csv)')
        if name:
            try:
                self.exp.export(Path(name).with_suffix('.csv'))
                QMessageBox.information(self, '已导出', '已保存全部帧，包括拒绝帧。')
            except FileExistsError:
                QMessageBox.warning(self, '文件已存在', '请使用新文件名，原文件已保留。')
            except OSError as exc:
                QMessageBox.warning(self, '无法保存文件', str(exc))


if __name__ == '__main__':
    app = QApplication(sys.argv)
    window = Viewer()
    window.show()
    sys.exit(app.exec())

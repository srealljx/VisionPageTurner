"""Guided calibration. Camera and OpenCV work stay off the GUI thread."""
import json
from pathlib import Path
from queue import Queue, Empty

import cv2
from PySide6.QtCore import QThread, Signal, QTimer, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QDialog, QLabel, QPushButton, QVBoxLayout,
                               QHBoxLayout, QFileDialog, QMessageBox)

from geometry_calibration import FIT, CHECK, calibrate, check_view, corners


class BoardWorker(QThread):
    progress = Signal(int, str)

    def __init__(self, index):
        super().__init__()
        self.index = index
        self.preview = Queue(1)
        self.commands = Queue(1)
        self.error = ''
        self.profile = None

    def run(self):
        cap = None
        views = []
        size = None
        try:
            cap = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
            if not cap.isOpened():
                self.error = '无法开启摄像头，请检查编号、权限或占用'
                return
            while not self.isInterruptionRequested():
                ok, frame = cap.read()
                if not ok or frame is None:
                    self.error = '摄像头读取失败'
                    break
                h,w = frame.shape[:2]
                if size and size != (w,h):
                    self.error = '分辨率发生变化，请重新采集'
                    break
                size = w,h
                if not self.preview.full():
                    image = QImage(frame.data,w,h,frame.strides[0],QImage.Format_BGR888)
                    self.preview.put(image.copy())
                try:
                    cmd = self.commands.get_nowait()
                except Empty:
                    continue
                if cmd == 'undo':
                    if views:
                        views.pop()
                    self.progress.emit(len(views), '已撤销')
                    continue
                try:
                    pts = corners(frame)
                    check_view(pts, size, views)
                    views.append(pts)
                except ValueError as exc:
                    self.progress.emit(len(views), str(exc))
                    continue
                if len(views) == FIT+CHECK:
                    self.profile = calibrate(views, size, self.index)
                    break
                self.progress.emit(len(views), f'{w}×{h} · 已采纳，请移动棋盘')
        except ValueError as exc:
            self.error = str(exc)
        except Exception as exc:
            self.error = f'采集或求解异常 ({type(exc).__name__})，请重新采集'
        finally:
            if cap is not None:
                cap.release()


class BoardDialog(QDialog):
    def __init__(self, parent, index):
        super().__init__(parent)
        self.index, self.worker, self.profile = index, None, None
        self.closing = False
        self.setWindowTitle(f'相机标定   /   摄像头 {index}')
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('A4 横向 · 100% 打印 · 25 mm 方格 · 9 × 6 内角点    |    固定镜头与焦距，移动平整的棋盘'))
        self.screen = QLabel('先准备棋盘，点击下方按钮打开相机。预览不会保存。')
        self.screen.setAlignment(Qt.AlignCenter)
        self.screen.setFixedSize(704,396)
        self.screen.setStyleSheet('background:#101e30;color:#a9bfd9')
        layout.addWidget(self.screen)
        self.info = QLabel('前 12 张用于拟合，后 3 张独立验证。保持棋盘完整可见，每次移动后停稳再采集。')
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        row = QHBoxLayout()
        layout.addLayout(row)
        def button(title, action):
            b = QPushButton(title)
            b.setAutoDefault(False)
            b.clicked.connect(action)
            row.addWidget(b)
            return b
        self.start = button('打开相机', self.begin)
        self.take = button('采集当前视角', lambda: self.send('take'))
        self.undo = button('撤销上一张', lambda: self.send('undo'))
        self.save = button('保存并应用', self.persist)
        button('关闭', self.reject)
        for b in (self.take,self.undo,self.save):
            b.setEnabled(False)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.paint_preview)

    def begin(self):
        self.start.setEnabled(False)
        self.save.setEnabled(False)
        self.profile = None
        self.worker = BoardWorker(self.index)
        self.worker.progress.connect(self.update_count)
        self.worker.finished.connect(self.done_capture)
        self.worker.start()
        self.timer.start(45)
        self.update_count(0, '等待画面')

    def paint_preview(self):
        try:
            image = self.worker.preview.get_nowait()
        except Empty:
            return
        self.screen.setPixmap(QPixmap.fromImage(image).scaled(
            self.screen.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def send(self, command):
        self.take.setEnabled(False)
        self.undo.setEnabled(False)
        self.info.setText('正在检查角点，请保持静止…' if command == 'take' else '正在撤销…')
        self.worker.commands.put_nowait(command)

    def update_count(self, n, message):
        if self.closing:
            return
        self.take.setEnabled(True)
        self.undo.setEnabled(n>0)
        hint = ('正中、四角，改变距离' if n<5 else '向左、右、上、下倾斜约 20–35°，覆盖边缘')
        stage = f'拟合 {n}/{FIT} · {hint}' if n<FIT else f'独立验证 {n-FIT}/{CHECK} · 选择全新视角'
        self.info.setText(stage+'\n'+message)

    def done_capture(self):
        self.timer.stop()
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.screen.setText('摄像头已释放')
        if self.closing:
            super().reject()
            return
        self.take.setEnabled(False)
        self.undo.setEnabled(False)
        self.start.setEnabled(True)
        self.start.setText('重新采集')
        self.profile = p = worker.profile
        if not p:
            self.info.setText(worker.error)
            return
        self.save.setEnabled(True)
        k = p['K']
        errors = ' / '.join(f'{x:.3f}' for x in p['check_px'])
        self.info.setText(f"焦距 fx / fy   {k[0][0]:.1f} / {k[1][1]:.1f} px     主点   {k[0][2]:.1f} / {k[1][2]:.1f} px\n"
                          f"拟合 RMS   {p['fit_px']:.3f} px     独立验证 RMS   {errors} px")

    def persist(self):
        name,_ = QFileDialog.getSaveFileName(self, '保存到新文件', f'camera-{self.index}.json', '标定文件 (*.json)')
        if name:
            try:
                with Path(name).with_suffix('.json').open('x', encoding='utf8') as fp:
                    json.dump(self.profile, fp, indent=2, allow_nan=False)
                self.accept()
            except OSError as exc:
                QMessageBox.warning(self,'请换用新文件名',str(exc))

    def reject(self):
        if self.worker:
            self.closing = True
            self.setEnabled(False)
            self.info.setText('等待摄像头释放…')
            self.worker.requestInterruption()
        else:
            super().reject()

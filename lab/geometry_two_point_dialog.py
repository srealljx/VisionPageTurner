"""Guided two-point study. Explicit camera acquisition or a synthetic walkthrough."""
from queue import Empty
import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel,
                               QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget)

from geometry_live import Capture
from geometry_profile import write_new
from geometry_reference import quality
from geometry_two_point import Session, SETTLE, COLLECT
from geometry_two_point_profile import candidate, context, read, restore

TEAL, GOLD, MUTED = '#51ddcd','#ffd083','#94acc9'


class Plot(QWidget):
    """The horizontal axis is the learned projection, not a screen coordinate."""
    def __init__(self,parent):
        super().__init__(parent)
        self.host = parent
        self.setMinimumSize(670,180)

    def paintEvent(self,event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(),QColor('#101e30'))
            w,h = self.width(),self.height()
            s = self.host.session
            model = s.model if s else None
            def px(v):
                return w*(.23+.54*min(1.39,max(-.39,v)))
            def py(v):
                return h-38-min(2.,v)*(h-82)/2
            def dot(x,y,r,color):
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(color))
                p.drawEllipse(QPointF(x,y),r,r)
            for i,color in enumerate((TEAL,GOLD)):
                limit = min(1.6,max(.85,1.4*model.radii[i])) if model else 1.
                shade = QColor(color)
                shade.setAlpha(24)
                p.fillRect(QRectF(px(i-.36),py(limit),px(i+.36)-px(i-.36),py(0)-py(limit)),shade)
                p.setPen(QColor(color))
                p.drawText(QRectF(px(i)-90,10,180,25),Qt.AlignCenter,('A    谱面中心','B    翻页目标')[i])
                p.drawText(QRectF(px(i)-40,h-34,80,24),Qt.AlignCenter,str(i))
            p.setPen(QPen(QColor('#3d5572'),1))
            p.drawLine(QPointF(18,py(0)),QPointF(w-18,py(0)))
            if model:
                for i,g in enumerate(s.groups):
                    for _,x in g:
                        d = model.classify(x)
                        dot(px(d.position),py(d.residual),2.6,(TEAL,GOLD)[i%2])
                if s.current is not None:
                    d = model.classify(s.current)
                    dot(px(d.position),py(d.residual),8,'#ffffff')
                    dot(px(d.position),py(d.residual),4,'#19304b')
            else:
                p.setPen(QColor(MUTED))
                p.drawText(self.rect(),Qt.AlignCenter,'完成两点采样后显示分布')
            p.setPen(QColor(MUTED))
            p.drawText(QRectF(0,h-34,w,24),Qt.AlignCenter,'方向投影 →     ↑ 偏离量')
        finally:
            p.end()


class TwoPointDialog(QDialog):
    def __init__(self,parent):
        super().__init__(parent)
        self.setWindowTitle('双点动作校准   /   仅本机模拟请求')
        self.resize(820,555)
        self.index,self.profile = parent.index.value(),parent.profile
        self.focal,self.xyz = parent.focal.value(),parent.exp.xyz
        self.worker = self.session = self.previous = self.export = None
        self.closing = self.demo = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        box = QVBoxLayout(self)
        box.setContentsMargins(20,16,20,16)
        box.setSpacing(10)
        self.source = QLabel()
        box.addWidget(self.source)
        self.title = QLabel('准备两个固定位置，按 A → B → A → B 依次注视')
        self.title.setStyleSheet('font-size:20px;font-weight:bold;color:'+TEAL)
        box.addWidget(self.title)
        self.info = QLabel('A 为谱面中心，B 为翻页标志。每次有 2 秒转移视线，再保持 1.6 秒。图中的 A、B 仅为示意。')
        self.info.setWordWrap(True)
        self.info.setMinimumHeight(40)
        box.addWidget(self.info)
        self.progress = QProgressBar()
        self.progress.setRange(0,100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(7)
        self.progress.setStyleSheet('QProgressBar {border:0;background:#223752} QProgressBar::chunk {background:#51ddcd}')
        box.addWidget(self.progress)
        self.plot = Plot(self)
        box.addWidget(self.plot,1)
        self.values = QLabel()
        self.values.setObjectName('metric')
        self.values.setMinimumHeight(64)
        box.addWidget(self.values)
        self.events = QLabel()
        self.events.setStyleSheet('color:'+GOLD)
        box.addWidget(self.events)
        buttons = QHBoxLayout()
        box.addLayout(buttons)
        def button(title,slot):
            b = QPushButton(title)
            b.setAutoDefault(False)
            b.clicked.connect(slot)
            buttons.addWidget(b)
            return b
        self.play = button('合成演示',lambda:self.start(True))
        self.live = button('开启相机校准',lambda:self.start(False))
        self.stop = button('停止',self.cancel)
        buttons.addStretch()
        self.load = button('加载复验',self.choose)
        self.save = button('另存参数',self.persist)
        button('关闭',self.reject)
        self.values.setText('头部 X / Y    —      双眼平均偏移    —\n方向投影    —      偏离量    —')
        self.events.setText('不连接设备，不保存图像。真人参数仅在停止后手动另存。')
        self.controls()

    def controls(self):
        busy = bool(self.worker or self.demo)
        self.play.setEnabled(not busy and self.previous is None)
        self.live.setEnabled(not busy)
        self.load.setEnabled(not busy)
        self.save.setEnabled(not busy and self.export is not None)
        self.stop.setEnabled(busy and self.timer.isActive())
        self.load.setText('取消复验' if self.previous else '加载复验')
        self.live.setText('开启相机复验' if self.previous else '开启相机校准')
        self.source.setText(f'摄像头 {self.index}   /   '+('已加载标定内参' if self.profile else '假设焦距')+
                            '   /   区域复核开启   /   仅模拟，不驱动翻页器')

    def start(self,demo):
        if self.worker or self.demo:
            return
        self.demo = demo
        self.session = self.export = None
        self.ready_since = None
        self.progress.setValue(0)
        self.values.clear()
        self.events.clear()
        self.plot.update()
        self.title.setText('等待相机，准备自然注视谱面中心')
        self.info.setText('固定相机和谱面，保持单人入镜。每次提示音后按 A、B 顺序切换位置。')
        if demo:
            self.tick = 0
            self.rng = np.random.default_rng(271)
            self.timer.start(100)
        else:
            self.worker = Capture(self.index,self.xyz,self.focal,self.profile,
                                  robust=True,regional=True,eyes=True)
            self.worker.finished.connect(self.released)
            self.last = time.monotonic()
            self.worker.start()
            self.timer.start(30)
        self.controls()
        if demo:
            self.source.setText('合成演示   /   自动切换注视状态   /   未打开摄像头')

    def simulated(self):
        from geometry_two_point_benchmark import SIZE, camera, pixels, observe
        s = self.session
        t = self.tick/10
        self.tick += 1
        target = s and ((s.stage=='hold' and s.step%2) or
                        (s.stage=='test' and 1.5 <= (t-s.start)%5 < 3.5))
        k = camera(*SIZE,1.)
        xy = pixels(self.xyz,k,None,'front',(0,12,0,.12) if target else (0,0,0,0),self.rng)
        return SIZE,observe(self.xyz,xy,t,k)

    def poll(self):
        if self.demo:
            size,f = self.simulated()
        elif self.worker:
            now = time.monotonic()
            try:
                stamp,size,f = self.worker.frames.get_nowait()
            except Empty:
                if now-self.last > (.6 if self.session else 12):
                    self.abort('视频中断或启动超时，请检查摄像头')
                return
            if now-stamp > .5:
                return self.abort('视频帧过期，请重新开始')
            self.last = stamp
        else:
            return
        if not self.session and not self.demo:
            # Autofocus / an empty camera at startup cannot invalidate a reference
            # that has not been acquired. Once sampling starts, fail on tracking loss.
            issue = quality(f,size)
            if issue or f.iris is None:
                self.ready_since = None
                self.title.setText('等待单人稳定入镜')
                self.info.setText(issue or '等待虹膜关键点')
                return
            if self.ready_since is None:
                self.ready_since = f.time
            if f.time-self.ready_since < 1.:
                self.title.setText('请自然注视谱面中心，即将建立参考')
                return
        if not self.session:
            try:
                self.config = context(self.index,size,self.profile,self.focal) if not self.demo else None
                old = restore(self.previous,self.config) if self.previous else None
                self.session = Session(self.xyz,size,old)
            except (ValueError,OSError) as exc:
                return self.abort(str(exc))
        s = self.session
        before = s.stage,s.step
        s.feed(f,size)
        if s.failure:
            return self.abort(s.failure)
        if not self.demo and before!=(s.stage,s.step):
            QApplication.beep()
        self.render_state(f.time)

    def render_state(self,t):
        s = self.session
        self.plot.update()
        progress = 0.
        if s.stage=='reference':
            self.title.setText('建立参考    请自然注视谱面中心')
            self.info.setText(s.note)
            progress = (t-s.shadow.reference.first)/5
        elif s.stage=='hold':
            age = t-s.start
            label = ('A  谱面中心','B  翻页目标')[s.step%2]
            phase = '采样' if s.step<2 else '复验'
            self.title.setText(f'{phase} {s.step%2+1}/2    请看 {label}')
            if age<SETTLE:
                msg = f'准备    {SETTLE-age:.1f} 秒后开始，请转移视线'
                progress = age/SETTLE
            else:
                msg = f'保持注视    剩余 {max(0,SETTLE+COLLECT-age):.1f} 秒    有效 {len(s.groups[s.step])}/{s.total}'
                progress = (age-SETTLE)/COLLECT
            self.info.setText(msg+'    '+s.note)
        else:
            d = s.decision
            gate = s.gate.snapshot(d.label,t)
            self.title.setText('模拟测试    '+dict(READING='读谱区',TARGET='目标区',UNKNOWN='暂不判断')[d.label])
            msg = dict(COOLDOWN=f"冷却剩余 {gate['cooldown_remaining']:.1f} 秒",
                       READY='已确认读谱，可看目标',READING_CONFIRM='确认读谱中',
                       NEED_READING='请回到读谱区',TARGET_CONFIRM='目标停留计时中',
                       INPUT_UNKNOWN='等待稳定观测')
            self.info.setText(msg[gate['state']]+'    '+s.note)
            progress = max(gate['dwell_progress'],gate['release_progress'])
        self.progress.setValue(round(100*min(1.,progress)))
        x = s.current
        line = ('当前无有效观测' if x is None else
                f'头部 X / Y    {x[0]:+.1f}°  {x[1]:+.1f}°       虹膜偏移 ↓ / →    {x[2]:+.3f}  {x[3]:+.3f}  眼宽')
        note = '等待两点校准'
        if s.model:
            note = f'中心间距 {s.model.distance:.2f}'
            if x is not None:
                d = s.model.classify(x)
                note += f'     投影 {d.position:.2f}     偏离 {d.residual:.2f}'
            if s.validation:
                note += '     复验符合率 '+' / '.join(f'{q:.0%}' for q in s.validation)
        self.values.setText(line+'\n'+note)
        last = f'     最近一次 {s.last_event:.1f} s' if s.last_event is not None else ''
        self.events.setText(f'模拟请求    {s.count} 次'+last+'     /     不向设备发送指令')

    def abort(self,reason):
        self.export = None
        self.session = None
        self.values.clear()
        self.events.setText('本轮参数不可保存。')
        self.plot.update()
        self.cancel()
        self.title.setText('本轮已停止')
        self.info.setText(reason+'。请重新开始。')

    def cancel(self):
        self.timer.stop()
        if self.session:
            if not self.demo and self.session.stage=='test' and not self.closing:
                self.export = candidate(self.session,self.config)
            self.session = None
            self.title.setText('已停止，参考已清除')
            self.info.setText('可另存参数供下次复验。' if self.export else '未保存参数。')
            self.values.clear()
            self.plot.update()
        elif self.worker:
            self.title.setText('已停止')
            self.info.setText('未保存参数。')
        self.progress.setValue(0)
        self.previous = None
        self.demo = False
        if self.worker:
            self.worker.requestInterruption()
        self.controls()

    def released(self):
        worker,self.worker = self.worker,None
        worker.deleteLater()
        if self.timer.isActive():
            self.abort(worker.error or '相机意外停止')
        self.controls()
        if self.closing:
            super().reject()

    def reject(self):
        self.closing = True
        self.cancel()
        if not self.worker:
            super().reject()

    def choose(self):
        if self.previous:
            self.previous = None
            self.controls()
            return
        path,_ = QFileDialog.getOpenFileName(self,'选择个人双点参数','','JSON (*.json)')
        if not path:
            return
        try:
            data = read(path)
        except (OSError,ValueError,RecursionError) as exc:
            QMessageBox.warning(self,'无法加载',str(exc))
            return
        if QMessageBox.question(self,'确认复验','请确认同一人、机位、焦距和翻页标志。开启相机后将重新建立参考并复验两点。继续？',
                                QMessageBox.Yes | QMessageBox.No,QMessageBox.No)==QMessageBox.Yes:
            self.previous = data
            self.controls()

    def persist(self):
        path,_ = QFileDialog.getSaveFileName(self,'个人参数未加密，请选择非同步目录，勿上传','two-point-private.json','JSON (*.json)')
        if path and self.export:
            try:
                write_new(path,self.export)
                self.info.setText('已保存，请在相同配置下加载复验。')
            except (OSError,ValueError) as exc:
                QMessageBox.warning(self,'请使用新文件名',str(exc))

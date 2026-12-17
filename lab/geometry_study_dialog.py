"""Local guided study. Aggregate and private shape export are separate opt-ins."""
from queue import Empty
import time

import numpy as np
from PySide6.QtCore import Qt, QPointF, QTimer, QThread
from PySide6.QtGui import QPainter, QPen, QColor
from PySide6.QtWidgets import (QDialog, QWidget, QLabel, QPushButton,
                               QVBoxLayout, QHBoxLayout, QFileDialog, QMessageBox)

from geometry_live import Capture
from geometry_personal import Sweep, analyze_study, TARGETS, TRAIN, RADIUS
from geometry_profile import load_candidates, write_new
from geometry_report import save_report
from head_geometry import template

CYAN,GOLD,DIM = '#51ddcd','#ffc16c','#93accd'


class Plot(QWidget):
    def __init__(self,host):
        super().__init__(host)
        self.host = host
        self.setMinimumSize(690,330)
        self.azimuth = .30

    def mousePressEvent(self,event):
        self.last = event.position()

    def mouseMoveEvent(self,event):
        self.azimuth += (event.position()-self.last).x()*.012
        self.last = event.position()
        self.update()

    def paintEvent(self,event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(),QColor('#101e30'))
            w,h = self.width(),self.height()
            def dot(pt,r,color,filled=True):
                p.setPen(QPen(QColor(color),2))
                p.setBrush(QColor(color) if filled else Qt.NoBrush)
                p.drawEllipse(QPointF(*pt),r,r)
            if self.host.points:
                a = self.azimuth
                mat = np.array([[np.cos(a),0,-np.sin(a)],[0,-1,0]])
                for i,key in enumerate(('three','eight')):
                    center = [w*(.25+.5*i),h*.55]
                    p.setPen(QColor(DIM))
                    p.drawText(int(center[0])-65,25,'三参数模型' if not i else '八参数模型')
                    if key not in self.host.points:
                        p.drawText(int(center[0])-65,60,'没有可用候选')
                        continue
                    def xy(pts):
                        return pts @ mat.T*min(w/45,h/16)+center
                    current = xy(self.host.points[key])
                    p.setPen(QPen(QColor('#395573'),1.2))
                    for path in ((10,8,7,9,11,13,15,4,14,12,10),
                                 (10,0,2,6,3,1,11),(6,5,4),(12,0,8),(13,1,9)):
                        for u,v in zip(path,path[1:]):
                            p.drawLine(QPointF(*current[u]),QPointF(*current[v]))
                    for orig,new in zip(xy(self.host.base),current):
                        p.setPen(QPen(QColor(DIM),1))
                        p.drawLine(QPointF(*orig),QPointF(*new))
                        dot(orig,6,GOLD,False)
                        dot(new,3,CYAN)
                p.setPen(QColor(DIM))
                p.drawText(20,h-14,'金圈为标准模板，青点为拟合位置。左右拖动旋转，显示真实模型比例。')
            else:
                sweep = self.host.sweep
                scale = min(w/64,h/36)
                def xy(a):
                    return np.asarray(a)*scale+[w/2,h/2]
                for i,target in enumerate(TARGETS):
                    dot(xy(target),2,CYAN if i<len(sweep.views) else '#425773')
                if sweep.target is not None:
                    dot(xy(sweep.target),RADIUS*scale,GOLD,False)
                if sweep.cursor is not None:
                    dot(xy(sweep.cursor),7,CYAN)
                p.setPen(QColor(DIM))
                p.drawText(14,22,'相对初始方向   /   请转动头部，无需移动摄像头')
        finally:
            p.end()


class AnalyzeThread(QThread):
    def __init__(self,*args):
        super().__init__()
        self.args = args
        self.error = ''
        self.result = None

    def run(self):
        try:
            self.result = analyze_study(*self.args)
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.args = ()


class StudyDialog(QDialog):
    def __init__(self,parent):
        super().__init__(parent)
        self.setWindowTitle('个人几何实验   /   仅本机研究')
        self.resize(810,570)
        self.index = parent.index.value()
        self.profile = parent.profile
        self.focal = parent.focal.value()
        self.xyz = parent.exp.xyz
        self.base = template()
        self.worker = self.report = None
        self.previous = self.candidates = None
        self.closing = False
        self.sweep,self.points = Sweep(),{}
        layout = QVBoxLayout(self)
        self.header = QLabel()
        self.header.setStyleSheet('font-size:17px;color:#51ddcd')
        layout.addWidget(self.header)
        self.header.setText(f'摄像头 {self.index}    /    '+('已加载标定参数' if self.profile else '假设焦距 · 建议先加载标定参数'))
        self.plot = Plot(self)
        layout.addWidget(self.plot,1)
        self.info = QLabel('正对镜头，点击开始后单人入镜。转头跟随金圈，停稳后自动采集。\n'
                           '采集 16 个拟合视角，再采 8 个验证视角。不会保存原始画面或上传数据。')
        self.info.setWordWrap(True)
        self.info.setMinimumHeight(85)
        self.info.setTextFormat(Qt.PlainText)
        layout.addWidget(self.info)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        def button(label,callback):
            b = QPushButton(label)
            b.setAutoDefault(False)
            buttons.addWidget(b)
            b.clicked.connect(callback)
            return b
        self.start = button('开始采集',self.begin)
        self.stop = button('停止并清空',self.cancel)
        self.save = button('保存汇总 JSON',self.persist)
        self.export_shape = button('另存个人参数',self.save_shape)
        self.export_shape.setToolTip('仅限实测内参且通过留出像素筛选的候选。包含个人脸型系数。')
        self.compare = button('载入参数复验',self.choose_previous)
        self.compare.setToolTip('需先加载相机内参。下一轮将用新验证视角独立检查旧参数。')
        self.compare.setEnabled(self.profile is not None)
        self.summary_button = button('对比汇总',self.compare_reports)
        self.export_shape.setEnabled(False)
        button('关闭',self.reject)
        self.save.setEnabled(False)
        self.stop.setEnabled(False)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

    def begin(self):
        self.start.setEnabled(False)
        self.summary_button.setEnabled(False)
        self.save.setEnabled(False)
        self.compare.setEnabled(False)
        self.export_shape.setEnabled(False)
        self.candidates = None
        self.stop.setEnabled(True)
        self.report = None
        self.sweep,self.points = Sweep(),{}
        self.plot.update()
        self.info.setText('等待相机，请正视镜头…')
        self.header.setText('准备采集')
        self.worker = Capture(self.index,self.xyz,self.focal,self.profile)
        self.worker.finished.connect(self.released)
        self.last = time.monotonic()
        self.worker.start()
        self.timer.start(30)

    def poll(self):
        now = time.monotonic()
        if now-self.last > .6:
            self.sweep.interrupt()
            self.info.setText('等待新帧…')
            if now-self.last>3:
                self.sweep = Sweep()
                self.header.setText('视频中断，重新采集')
            self.plot.update()
        try:
            stamp,size,frame = self.worker.frames.get_nowait()
        except Empty:
            return
        if now-stamp>.6:
            return
        self.size_px = size
        self.last = stamp
        message = self.sweep.feed(frame,size)
        n = len(self.sweep.views)
        stage = f'拟合 {n}/16' if n<TRAIN else f'验证 {n-TRAIN}/8'
        self.header.setText(f'{stage}    /    {size[0]}×{size[1]}    /    '+('标定内参' if self.profile else '假设焦距'))
        self.info.setText(message+'\n请保持自然表情，转头或轻微抬头、低头。若更换人员，请停止并清空。')
        self.plot.update()
        if self.sweep.complete:
            self.stop.setEnabled(False)
            self.timer.stop()
            self.worker.requestInterruption()
            self.info.setText('采集完成，正在释放相机并比较模型…')

    def cancel(self):
        self.timer.stop()
        self.sweep = Sweep()
        self.plot.update()
        self.stop.setEnabled(False)
        self.worker.requestInterruption()

    def released(self):
        self.timer.stop()
        old,self.worker = self.worker,None
        old.deleteLater()
        self.stop.setEnabled(False)
        if self.closing:
            super().reject()
            return
        if old.error or not self.sweep.complete:
            self.clear_previous()
            self.summary_button.setEnabled(True)
            self.sweep = Sweep()
            self.plot.update()
            self.header.setText('采集结束')
            self.info.setText(old.error or '本轮已清空')
            self.start.setEnabled(True)
            return
        self.worker = AnalyzeThread(self.sweep.views,self.size_px,self.index,self.profile,self.focal,self.previous)
        self.previous = None
        self.sweep = Sweep()
        self.worker.finished.connect(self.finished_analysis)
        self.worker.start()

    def finished_analysis(self):
        worker,self.worker = self.worker,None
        worker.deleteLater()
        if self.closing:
            super().reject()
            return
        self.start.setEnabled(True)
        self.summary_button.setEnabled(True)
        self.clear_previous()
        self.start.setText('重新采集')
        if worker.error:
            self.header.setText('分析未完成')
            self.info.setText(worker.error)
            return
        self.report,self.points,self.candidates = worker.result
        self.export_shape.setEnabled(self.candidates is not None)
        self.plot.update()
        self.save.setEnabled(True)
        r = self.report
        self.header.setText('分析完成   /   '+r['guidance'])
        def focal(value):
            return '未求得' if value is None else f'{value:.1f} px'
        lines = [f"水平焦距 {focal(r['fx'])}    |    盲估三参数 {focal(r['blind_three']['focal'])}    ·    八参数 {focal(r.get('blind_eight_px'))}"]
        for name,key in [('三参数','three'),('八参数','eight')]:
            item = r[key]
            errors = item.get('median_px')
            score = '标准 → 候选   %.2f → %.2f px    ' % tuple(errors) if errors else ''
            lines.append(name+'    '+score+item.get('reason',item.get('error','')))
        for key,item in r.get('recheck',{}).items():
            label = '三参数' if key=='three' else '八参数'
            score = '%.2f → %.2f px    ' % tuple(item['median_px']) if item['median_px'] else ''
            lines.append('旧'+label+'复验    '+score+item['reason'])
        lines.append('盲估仅供研究，三参数焦距筛选'+('通过' if r['passed_three'] else '未通过')+'。不改变实时设置。')
        self.info.setText('\n'.join(lines))

    def clear_previous(self):
        self.previous = None
        self.compare.setText('载入参数复验')
        self.compare.setEnabled(self.profile is not None)

    def compare_reports(self):
        files,_ = QFileDialog.getOpenFileNames(self,'选择同一人、同一配置的汇总（可多选）','','JSON (*.json)')
        if files:
            name,_ = QFileDialog.getSaveFileName(self,'保存本地对比报告','geometry-report.html','HTML (*.html)')
            if name:
                try:
                    save_report(files,name)
                    QMessageBox.information(self,'已保存','请用浏览器打开本地 HTML 文件查看对比。')
                except (OSError,ValueError) as exc:
                    QMessageBox.warning(self,'无法生成报告',str(exc))

    def choose_previous(self):
        if self.previous is not None:
            self.clear_previous()
            return
        name,_ = QFileDialog.getOpenFileName(self,'选择之前另存的个人参数','','JSON (*.json)')
        if not name:
            return
        try:
            data = load_candidates(name,self.profile,self.index)
        except (ValueError,OSError,RecursionError) as exc:
            QMessageBox.warning(self,'无法复验',str(exc))
            return
        if QMessageBox.question(self,'下一轮复验',
                '请确认是同一人，眼镜、镜头、对焦和裁剪设置一致。仅对下一轮的 8 个验证视角复验。继续？',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.previous = data
            self.compare.setText('取消下轮复验')

    def save_shape(self):
        if not self.candidates:
            return
        models = '、'.join('三参数' if k=='three' else '八参数' for k in self.candidates['models'])
        if QMessageBox.question(self,'个人参数仅供本地复验',
                f'将保存{models}候选。文件包含个人脸型系数，未加密。请保存在本人设备的非同步目录，勿上传或转发。确认另存？',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.save_as(self.candidates,'个人参数','geometry-private.json')

    def persist(self):
        self.save_as(self.report,'汇总','geometry-study.json')

    def save_as(self,data,label,default):
        name,_ = QFileDialog.getSaveFileName(self,'另存'+label+'到新文件',default,'JSON (*.json)')
        if name:
            try:
                write_new(name,data)
                self.header.setText('已保存'+label+'   /   '+self.report['guidance'])
            except (ValueError,OSError) as exc:
                QMessageBox.warning(self,'无法保存',str(exc))

    def reject(self):
        if self.worker:
            self.closing = True
            self.setEnabled(False)
            self.cancel()
        else:
            super().reject()

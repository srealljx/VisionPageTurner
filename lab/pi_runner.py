"""Headless eye-gaze runner. Default output is local events only."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import platform
import signal
import time

from capture_data import make_frame
from core import TriggerGate
from feature_models import expanded_features
from perception import analyze_faces
from replay import numeric_model
from turner import Turner


def load_model(path, expected, task, glasses):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('识别模型 SHA-256 不匹配')
    data = json.loads(raw)
    model = numeric_model(data)
    context = data['context']
    trained = ((data.get('dataset') or {}).get('manifest',{}).get('glasses')
               or data.get('profile',{}).get('glasses'))
    minimum = context.get('min_open')
    if (trained != glasses or context.get('feature_version') != 1
            or context.get('model_sha256') != hashlib.sha256(task.read_bytes()).hexdigest()
            or type(minimum) not in (float,int) or not 0 < minimum < 1):
        raise ValueError('眼镜条件、特征版本、睁眼阈值或人脸模型不匹配')
    return model, minimum


class Pipeline:
    def __init__(self, model, minimum, gate):
        self.model = model
        self.minimum = minimum
        self.gate = gate
        self.event = 0

    def process(self, result, frame, now, timestamp_ms):
        height,width = frame.shape[:2]
        base, quality = analyze_faces(result.face_landmarks,width,height,self.minimum)
        sample = make_frame(result,base,quality,width,height,now,timestamp_ms)
        full = expanded_features(sample['landmarks'],width,height,sample['pose'],self.minimum,base)
        label,_,reason = self.model.diagnose(full,quality)
        if self.gate.update(label,now,allow_unknown=reason=='AMBIGUOUS'):
            self.event += 1
            return self.event
        return None


def metrics():
    values = {'platform':platform.machine()}
    for name,path in [('temperature_c','/sys/class/thermal/thermal_zone0/temp'),
                      ('rss_kb','/proc/self/status')]:
        try:
            raw = Path(path).read_text()
            if name=='rss_kb':
                values[name] = int(raw.split('VmRSS:')[1].split()[0])
            else:
                values[name] = int(raw)/1000
        except (OSError,ValueError,IndexError):
            pass
    return values


def emit(**data):
    print(json.dumps(dict(t=round(time.monotonic(),3),**data),ensure_ascii=False),flush=True)


def check_device(device):
    for r in device.drain():
        emit(phase=r.phase,sid=r.session,request=r.request,event=r.event)
        if r.phase in ('rejected','unknown','failed'):
            raise RuntimeError('设备拒绝、连接异常或结果未知，已停止，不自动重试')
    if device.state in ('off','unknown','failed','rejected','stopping'):
        raise RuntimeError('设备已离线或锁定')


def start_device(device, port):
    if not device.connect(port):
        raise RuntimeError('设备已连接')
    deadline = time.monotonic()+15
    while device.state!='ready':
        check_device(device)
        if time.monotonic()>=deadline:
            raise TimeoutError('等待设备就绪超时')
        if port and device.state=='disarmed':
            if not device.control('arm'):
                raise RuntimeError('启用失败')
        time.sleep(.02)


def self_test(task, simulate=False):
    """No camera, serial, personal model or network access."""
    import cv2
    import mediapipe as mp
    import numpy as np
    import serial
    from feature_models import FEATURE_VERSION, NAMES, SCHEMES

    blank = np.zeros((480,640,3),dtype=np.uint8)
    options = mp.tasks.vision.FaceLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(task)),
        running_mode=mp.tasks.vision.RunningMode.VIDEO, num_faces=2,
        output_facial_transformation_matrixes=True)
    model = numeric_model(dict(schema_version=1,feature_version=FEATURE_VERSION,
        classifier='nearest_centroid_v1',scheme='A',feature_names=[NAMES[i] for i in SCHEMES['A'][1]],
        scale=[1]*6,centers=[[0]*6,[1]*6],radii=[1,1]))
    pipeline = Pipeline(model,.12,TriggerGate())
    with mp.tasks.vision.FaceLandmarker.create_from_options(options) as detector:
        image = mp.Image(image_format=mp.ImageFormat.SRGB,data=cv2.cvtColor(blank,cv2.COLOR_BGR2RGB))
        for i in range(3):
            result = detector.detect_for_video(image,100*i)
            if result.face_landmarks or pipeline.process(result,blank,i*.1,i*100):
                raise RuntimeError('空白输入误检')
    if simulate:
        device = Turner()
        try:
            start_device(device,'')
            if not device.trial():
                raise RuntimeError('模拟器未接受试运行')
            deadline = time.monotonic()+6
            while device.state!='ready':
                check_device(device)
                if time.monotonic()>deadline:
                    raise TimeoutError('模拟动作超时')
                time.sleep(.02)
            if device.snapshot().counts!=(1,1,0,0):
                raise RuntimeError('模拟动作次数不符')
        finally:
            if not device.close():
                raise RuntimeError('模拟器未退出')
    emit(self_test='passed',blank_frames=3,simulated=int(simulate),mediapipe=mp.__version__,
         opencv=cv2.__version__,numpy=np.__version__,pyserial=serial.__version__,**metrics())


def run(args):
    import cv2
    import mediapipe as mp
    model,minimum = load_model(args.model,args.sha256,args.task,args.glasses)
    gate = TriggerGate(args.dwell,args.release,args.cooldown,unknown_grace=args.grace)
    pipeline = Pipeline(model,minimum,gate)
    options = mp.tasks.vision.FaceLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(args.task)),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,num_faces=2,
        output_facial_transformation_matrixes=True)
    device = Turner() if args.simulate or args.port else None
    camera = cv2.VideoCapture(args.camera)
    try:
        if not camera.isOpened():
            raise OSError('摄像头无法打开')
        with mp.tasks.vision.FaceLandmarker.create_from_options(options) as detector:
            started = False
            last_ms = -1
            count = 0
            start = report = time.monotonic()
            emit(output='serial' if args.port else 'simulation' if device else 'record',**metrics())
            while True:
                ok,frame = camera.read()
                if not ok or frame is None:
                    raise OSError('摄像头读取失败')
                timestamp = max(last_ms+1,int((time.monotonic()-start)*1000))
                last_ms = timestamp
                image = mp.Image(image_format=mp.ImageFormat.SRGB,data=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB))
                result = detector.detect_for_video(image,timestamp)
                if device and not started:
                    started = True
                    start_device(device,args.port)
                    continue
                if device:
                    check_device(device)
                now = time.monotonic()
                event = pipeline.process(result,frame,now,timestamp)
                if event:
                    emit(event=event)
                    if device and not device.submit(event):
                        raise RuntimeError('设备忙，本次请求未发送')
                count += 1
                if now-report >= 5:
                    emit(fps=round(count/(now-report),2),events=pipeline.event,**metrics())
                    report,count = now,0
                if args.seconds and now-start >= args.seconds:
                    break
    finally:
        try:
            if device:
                stopped = device.close(timeout=12)
                for r in device.drain():
                    emit(phase=r.phase,sid=r.session,request=r.request,event=r.event)
                if not stopped:
                    emit(warning='设备线程未退出，请人工核对')
        finally:
            camera.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--self-test',action='store_true')
    parser.add_argument('--model',type=Path)
    parser.add_argument('--sha256')
    parser.add_argument('--task',type=Path,required=True)
    parser.add_argument('--glasses',choices=['yes','no'])
    parser.add_argument('--camera',type=int,default=0)
    for key,default in [('dwell',.5),('release',.4),('cooldown',2.5),('grace',0.),('seconds',0.)]:
        parser.add_argument('--'+key,type=float,default=default)
    output = parser.add_mutually_exclusive_group()
    output.add_argument('--simulate',action='store_true')
    output.add_argument('--port',default='')
    parser.add_argument('--allow-motion',action='store_true')
    args = parser.parse_args()
    if args.self_test:
        if args.allow_motion or args.port:
            parser.error('自检禁止串口和实机动作')
        self_test(args.task,args.simulate)
        return
    if not (args.model and args.sha256 and args.glasses):
        parser.error('运行识别须指定 --model、--sha256 和 --glasses')
    if bool(args.port)!=args.allow_motion:
        parser.error('实机联动必须同时指定 --port 与 --allow-motion')
    if args.camera<0 or not math.isfinite(args.seconds) or args.seconds<0:
        parser.error('无效设备编号或时长')
    signal.signal(signal.SIGTERM,signal.default_int_handler)
    try:
        run(args)
    except KeyboardInterrupt:
        emit(stopped=True)


if __name__=='__main__':
    main()

# 从网页到源码复测

[项目首页](../README.md) · [离线实验室](../lab.html) · [研究记录](research.md) · [控制与训练架构](system.md)

## 先从问题入手

| 想检查的问题 | 在哪里观察 | 实现与测试 |
| --- | --- | --- |
| 头眼动作能否重复 | 双点校准、独立复验 | [拟合与判定](../lab/geometry_two_point.py) · [窗口](../lab/geometry_two_point_dialog.py) · [测试](../lab/test_geometry_two_point.py) |
| 头部转动和相机移动能否区分 | 切换仅头动，比较机位异常 | [动作反例](../lab/geometry_intent_benchmark.py) · [五种方法](../lab/geometry_two_point_benchmark.py) |
| 换人、换视角、局部偏移有什么影响 | 三维实验室及离线研究 | [个体建模](../lab/geometry_shape.py) · [初始化](../lab/geometry_reference.py) · [局部复核](../lab/geometry_regions.py) · [环境脚本](../lab/geometry_environment_benchmark.py) |
| 识别结果能否复查 | 同一份记录导出逐帧轨迹 | [特征组](../lab/feature_models.py) · [参数搜索](../lab/replay.py) · [数据划分](../lab/datasets.py) |
| 停止请求与正在写入的命令相遇时会怎样 | 观察请求编号及状态变化 | [桌面控制](../lab/turner.py) · [并发测试](../lab/test_turner.py) · [主机协议](../firmware/host/turner_link.py) |
| 电脑没有收到回复，舵机是否会再动 | 离线页的故障回放 | [丢包和复位](../firmware/tests/test_host_link.py) · [设备入口](../firmware/stm32/main.c) · [ARM 回归](../firmware/verification/arm_runtime.py) |
| 手机断线、另一台手机接管怎么办 | 采集、标注与回执 | [会话和命令](../web/remote.js) · [隔离测试](../web/test_remote.js) |
| 两个进程同时发布版本怎么办 | 锁、心跳、撤回与恢复 | [发布存储](../web/release_store.js) · [隔离测试](../web/test_releases.js) |

## 1　不用摄像头的复现路径

解压后打开 `index.html` 或 `lab.html`，无需安装。网页从本地读取预计算数据。要重新运行，先按首页配置基础 Python 环境与 GCC。以下命令均从仓库根目录执行，示例采用 PowerShell。

```powershell
python check.py
python lab/replay_example.py tmp/replay-01
```

第二条命令生成 151 帧合成会话，含闭眼和人工标注切换。查看 `traces/frames.csv` 对照三个停留时间，再看 `grid/comparison.json` 的六种参数组合。网格只搜索明确标为验证用途的数据。再次运行请换新目录。网页上的 32 秒样例单独检验时间门控，两段输入不同。

## 2　运行完整几何实验室

另建 Python 3.12 环境，避免混装两套 OpenCV。需要桌面图形环境。自行从 [MediaPipe 模型地址](https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task) 获取 Face Landmarker，放在 `lab/face_landmarker.task`。展示包不附模型。

```powershell
python -m venv .research
$p = ".research/Scripts/python.exe"
& $p -m pip install -r lab/requirements.txt
if ((Get-FileHash lab/face_landmarker.task).Hash -ne '64184E229B263107BC2B804C6625DB1341FF2BB731874B0BCC2FE6544E0BC9FF') { throw '模型不匹配' }
& $p lab/geometry_viewer.py
```

点击「双点动作校准」→「合成演示」。约 20 秒后观察第一次模拟请求。读谱 A、翻页 B 各示范两次，后两段只检验一致性。真实相机模式需手动开启，个人参数只应保存到仓库外的本地目录。实验室不发送舵机命令。

### 五种算法的对照协议

两组各有 12 张合成脸，按种子隔离。每张脸分别在正面、左右 22°、上下 18° 重新标定，测试头眼协同、仅眼、仅头、反向四种动作。每配置有标准与扰动目标、短看、扫谱、看键盘、前倾、单眼偏移、部分动作、相机绕动九段。前八段按固定机位计分，第九段单独统计。校准失败照样进入分母。

| 方法 | 验证命中 / 固定误触 | 冻结命中 / 固定误触 | 冻结拒判帧 | 冻结机位异常触发 / 240 |
| --- | ---: | ---: | ---: | ---: |
| 原六维 | 471 / 59 | 480 / 57 | 14.9% | 60 |
| 仅头部 | 356 / 0 | 360 / 0 | 42.5% | 120 |
| 仅眼部 | 353 / 0 | 360 / 0 | 37.7% | 0 |
| 固定组合 | 120 / 0 | 120 / 0 | 29.1% | 0 |
| 联合双点 | 479 / 0 | 480 / 0 | 24.3% | 60 |

每组 480 次目标机会，固定非目标累计 5,904 秒。联合双点命中延迟中位数 0.6 秒。冻结组的 60 次异常触发均出现在仅头动校准中。验证组一次漏触源于读谱被打断。生成器直接构造虹膜和关键点，未检验反光、疲劳及自然扫谱。各方法使用的信息和拒判条件不同，无法把所有提升归给单一算法。

```powershell
New-Item -Type Directory -Force tmp
& $p lab/geometry_two_point_benchmark.py --start 140010 --count 12 --workers 4 tmp/validation.json
& $p lab/geometry_two_point_benchmark.py --start 150010 --count 12 --workers 4 tmp/frozen.json
& $p export_lab.py tmp/validation.json tmp/frozen.json
& $p -m unittest discover -s lab
& $p lab/pi_runner.py --self-test --task lab/face_landmarker.task --simulate
```

两个输出文件必须事先不存在。导出器复跑六组设备测试和双点分类网格，将结果及分组摘要写入 `assets/lab-data.js`。本次复测使用 Windows x64、NumPy 2.5.5、OpenCV 4.14.0、MediaPipe 0.10.35。树莓派入口只在此电脑以空白帧与 C 模拟器自检，未在树莓派验收。

## 3　ARM 指令级验证

Windows 下将 Arm GNU Toolchain 的 bin 加入 PATH。可给每条构建命令追加 `-ToolchainBin` 指定目录。本次使用 xPack 14.2.1 和 Unicorn 2.1.4。

```powershell
python -m pip install unicorn==2.1.4
./firmware/build_arm.ps1
./firmware/build_arm.ps1 -Wokwi
./firmware/build_arm.ps1 -Persistent
python firmware/verification/arm_runtime.py
```

普通版、仿真接收版和持久化版均在 Cortex-M3 指令模拟器内执行。回归检查按键消抖、串口与看门狗、1500 → 1900 → 1500 μs 对应寄存器写入、跨页保存以及坏记录回退。模拟器手动注入时钟与中断，不能测量实际波形、电源、掉电完整性、机械负载或纸张结果。保留 [Wokwi 电路](../firmware/diagram.json) 和[波形检查](../firmware/verification/check_waveform.py)，本轮未在 Wokwi 网页采集波形。

## 4　手机、训练与软件发布

[手机页面](../web/site/srtp-remote.html)支持模拟采集、取消、评估标注和查看回执。[训练页面](../web/site/srtp-training.html)可以展开任务，查看数据划分和模型发布状态。两者沿用原前端，使用[本地模拟响应](../web/site/fixture.js)。示例记录互不关联，不读取真实账号或上传数据。

使用 Node.js 和 Python 运行下列隔离测试。服务测试只监听本机随机端口，使用模拟身份和临时目录。请勿把测试入口部署到公网。

```powershell
Get-ChildItem web/test_*.js | ForEach-Object {
  node $_.FullName
  if ($LASTEXITCODE) { throw $_.Name }
}
```

六套界面测试覆盖资料库、训练选集、任务与模型、手机遥控、下载和版本管理。两套服务测试覆盖遥控租约与命令去重，以及分片上传、版本撤回和写锁。没有连接生产服务。

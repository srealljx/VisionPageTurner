# SRTPVision 界面导览

[首页](../README.md) · [系统设计](system.md) · [三维定位研究](research.md)

以下画面由桌面程序和独立实验室使用模拟输入生成。动图省略了部分等待时间，计时请以实验数据为准。展示包只提供离线交互页和精选源码。

## 演奏者看到什么？

日常模式集中显示运行状态。切到识别界面后，可以对照关键点、分类输出和翻页计数，判断是视觉没识别到，还是停留时间不够。

![日常模式](../assets/screens/daily.png)
![实时识别界面](../assets/screens/recognition.png)

## 怎样检查一次误触？

采集时区分读谱和目标样本。评估时将人工标签与算法输出分开记录，便于用同一段输入比较参数。[离线对照](experiments.md#replay)给出可以重跑的例子。

![采集界面](../assets/screens/capture.png)
![评估和回放界面](../assets/screens/evaluation.png)

## 怎样分开检查设备和视觉？

调试界面连接本地 C 模拟器，检查设备状态和动作回执。独立实验室则用三维视图检查相机位置和重投影偏差。两者均可脱离翻页机构观察。

![模拟设备调试](../assets/screens/device.png)
![独立三维实验室](../assets/screens/lab.png)

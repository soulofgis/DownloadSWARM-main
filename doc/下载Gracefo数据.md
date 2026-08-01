# 下载Gracefo数据

## 下载地址：

[Index of /grace-fo/Level-1B/JPL/INSTRUMENT/RL04](https://isdc-data.gfz.de/grace-fo/Level-1B/JPL/INSTRUMENT/RL04/)

## 下载顺序：

下面以下载2025年5月10日的数据为例子，当前日期为2025年的第150天。同时是GPS周2368周。为了确保我做需要的下载数据的齐全，这里我下载gracefo-c与d卫星的，原始观测文件与参考轨道数据，还有姿态数据。其中文件夹的数据，具体形式最后所示：

- 进入上述下载地址之后，会看到伴随着年份的不同文件夹。

- 检索到文件名为：`gracefo_1B_2025-05-30_RL04.ascii.noLRI.tgz 2025-06-24 22:18 136M` 的文件信息，并下载

- 下载解压后，从解压的文件夹中检索关键词（其中数据类型与卫星可选参数），开头为：
  
  - GPS1B，具体（以D星为例）为GPS1B_2025-05-30_D_04.rnx，这个便是原始的数据观测文件。如果要下载C星，则为GPS1B_2025-05-30_C_04.rnx。直接提取即可
  
  - GNV1B，具体（以D星为例）为GNV1B_2025-05-30_D_04.txt，这个便是约化轨道计算得到的参考轨道文件，需要转换成sp3文件，程序中的GNV2SP3.py可以直接使用，但是可能不太稳定，需要调试。
  
  - SCA1B，这个为姿态文件，也是需要的文件，以D星为例为：SCA1B_2025-05-30_D_04.txt，直接提取即可

---

### 🛰️ 核心测量数据

| 代码        | 全称                                      | 含义                        |
| --------- | --------------------------------------- | ------------------------- |
| **ACC1B** | Accelerometer (Level-1B)                | 线性加速度和角加速度原始数据（仅GRACE）    |
| **ACT1B** | Accelerometer Corrected (Level-1B)      | 经过校正后的线性和角加速度数据           |
| **KBR1B** | K-Band Ranging (Level-1B)               | K波段测距数据（两颗星之间的精密距离测量）     |
| **LRI1B** | Laser Ranging Interferometer (Level-1B) | 激光干涉测距数据（GRACE-FO新增，精度更高） |
| **LSM1B** | LRI Steering Mirror (Level-1B)          | LRI 转向镜数据                 |

---

### 📡 GPS / 导航数据

| 代码        | 全称                                     | 含义                 |
| --------- | -------------------------------------- | ------------------ |
| **GPS1B** | GPS flight data (Level-1B)             | GPS 飞行数据（用于精密定轨）   |
| **GNI1B** | Trajectory states in Inertial Frame    | 惯性坐标系下的轨道状态（位置/速度） |
| **GNV1B** | Trajectory states in Earth-Fixed Frame | 地球固定坐标系下的轨道状态      |
| **CLK1B** | Clock offsets (Receiver to GPS Time)   | 接收机时钟与GPS系统时间的偏差   |
| **TIM1B** | Clock mapping (OBC to Receiver Time)   | 星载计算机时钟与接收机时间的映射   |

---

### 🧭 姿态与参考系数据

| 代码        | 全称                                   | 含义                     |
| --------- | ------------------------------------ | ---------------------- |
| **SCA1B** | Star Camera Assembly (Level-1B)      | 星敏感器处理后的最终姿态数据         |
| **QSA1B** | Quaternion (SCF to SRF)              | 从卫星本体坐标系到科学参考坐标系的旋转四元数 |
| **QCP1B** | Quaternion (SCA "pilot" to KBR)      | 从星敏感器框架到KBR指向框架的旋转     |
| **IMU1B** | Inertial Measurement Unit (Level-1B) | 惯性测量单元数据               |

---

### 🎯 几何偏移矢量（用于精密建模）

| 代码        | 含义                  |
| --------- | ------------------- |
| **VCM1B** | 卫星质心偏移矢量            |
| **VKB1B** | KBR天线相位中心偏移矢量       |
| **VGN1B** | GPS主天线偏移矢量          |
| **VGB1B** | GPS备用导航天线偏移矢量       |
| **VGO1B** | GPS掩星天线偏移矢量         |
| **VSL1B** | SLR（卫星激光测距）角反射器偏移矢量 |

---

### 🔧 工程与辅助数据（Housekeeping）

| 代码        | 含义                             |
| --------- | ------------------------------ |
| **AHK1B** | 加速度计 housekeeping 数据（温度、电压等状态） |
| **IHK1B** | IPU（仪器处理单元）housekeeping 数据     |
| **LHK1B** | LRI（激光干涉仪）housekeeping 数据      |
| **LLK1B** | LRI 时钟与 GPS 时间的转换偏移            |
| **MAG1B** | 磁力计和磁力矩器数据（用于姿态控制）             |
| **MAS1B** | 航天器及燃料质量数据（用于质心修正）             |
| **THR1B** | 推进器点火数据                        |
| **TNK1B** | 气罐传感器数据                        |
| **USO1B** | 超稳振荡器及K波段频率数据                  |
| **HRT1B** | 高分辨率温度数据                       |

---











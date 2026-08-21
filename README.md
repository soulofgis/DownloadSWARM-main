# DownloadSWARM

GNSS / LEO 数据下载工具集。统一用各脚本顶部的 `CFG` 字典配置日期与产品，在仓库根目录运行。

| 模块 | 脚本 | 数据源 | 输出 |
|------|------|--------|------|
| LEO Swarm | `download_leo/download_swarm.py` | ESA Swarm FTPS | `data/swarm/` |
| LEO GRACE-FO | `download_leo/download_gracefo.py` | GFZ ISDC HTTPS | `data/gracefo/` |
| 测站观测 | `download_Station/download_StationObs.py` | 武大 IGS 镜像 FTP | `data/station_obs/` |
| 测站 SINEX | `download_Station/download_StationSNX.py` | 武大 IGS 镜像 FTP | `data/station_snx/` |
| 精密星历 | `download_eph/download_precise.py` | 武大 IGS 镜像 FTP | `data/eph/{中心}/` |
| 广播星历 | `download_eph/download_broadcast.py` | 武大 IGS 镜像 FTP | `data/eph/broadcast/` |

## 依赖

- Python 3.9+（核心为标准库）
- 测站观测若遇 `.21d.gz` / `.crx.gz`：需 `pip install hatanaka`（或系统 `crx2rnx`）
- 测站 SINEX（`.snx.Z`）：需 `pip install unlzw3`
- Swarm：需 [ESA EO Sign-in](https://eo-sso-idp.eo.esa.int/) 账号，并已开通 Swarm 访问权限
- GRACE-FO / 精密 / 广播星历：公开下载，无需账号

日期一律使用 `YYYY-MM-DD`（月、日须两位，如 `2025-06-01`，不能写成 `2025-6-1`）。

## 目录结构

```text
download_leo/download_swarm.py      # Swarm 观测 / POD
download_leo/download_gracefo.py    # GRACE-FO 观测 / POD / 姿态
download_Station/download_StationObs.py  # IGS 测站日观测
download_Station/download_StationSNX.py  # IGS 周解 SINEX 站坐标
download_eph/download_precise.py    # WUM / WMC / CODE 精密产品
download_eph/download_broadcast.py  # BRDM 多系统广播星历
tools/GNV2SP3.py                    # GNV1B -> SP3-d
doc/                                # 说明文档
data/
├── swarm/
│   ├── obs/
│   └── pod/
├── gracefo/
│   ├── obs/                        # GPS1B RINEX
│   ├── pod/                        # GNV1B 转 SP3-d
│   └── att/                        # SCA1B 姿态
├── station_obs/{年}/{DOY}/         # 测站短名 .yyo
├── station_snx/{GPS周}/            # igs21P{week}.snx
└── eph/
    ├── download_eph.log
    ├── WUM|WMC|CODE/{时效}/{YYYYDOY}/
    └── broadcast/{年}/{月}/
tests/
```

---

## 1. Swarm 观测与 POD

编辑 `download_leo/download_swarm.py` 顶部 `CFG`：

```python
CFG = {
    "username": "your.name@example.com",
    "password": "your-password",  # 也可留空，运行时交互输入
    "host": "swarm-diss.eo.esa.int",
    "observation_root": "Level1b/Latest_baselines/GPSx_RO",
    "pod_root": "Level2daily/Latest_baselines/POD/RD",
    "output_root": "data/swarm",
    "start": "2025-06-01",
    "end": "2025-06-05",
    "satellites": ["SWMA", "SWMB", "SWMC"],
    "products": ["obs"],  # 或 ["pod"] / ["obs", "pod"]
    "insecure_skip_verify": False,
}
```

```bash
python download_leo/download_swarm.py
```

也可在代码中覆盖部分配置：

```python
from download_leo.download_swarm import main

main({
    "username": "your.name@example.com",
    "password": "your-password",
    "start": "2025-06-04",
    "end": "2025-06-04",
    "satellites": ["SWMA"],
    "products": ["pod"],
})
```

| 键 | 说明 |
|---|---|
| `username` / `password` | ESA 账号；也可用环境变量 `SWARM_FTP_USERNAME` / `SWARM_FTP_PASSWORD` |
| `start` / `end` | UTC 日期，含首尾 |
| `satellites` | `SWMA` / `SWMB` / `SWMC` |
| `products` | `obs`（Level-1b RINEX）、`pod`（Level-2 SP3） |
| `insecure_skip_verify` | TLS 证书无法校验且已获授权时设为 `True` |

输出命名：

```text
data/swarm/
├── obs/swma1550.25o           # {星小写}{DOY}0.{年两位数}o
└── pod/SWMA_2025155_POD.sp3   # {星}_{年}{DOY}_POD.sp3
```

- 只解压、校验格式并重命名，不改写文件内容。
- 官方 SP3 中 Swarm-A/B/C 卫星号为 `L47` / `L48` / `L49`。
- 目标已存在且校验通过则跳过；压缩包下到临时目录，标准化后删除。

---

## 2. GRACE-FO 观测 / 参考轨道 / 姿态

编辑 `download_leo/download_gracefo.py` 顶部 `CFG`：

```python
CFG = {
    "base_url": "https://isdc-data.gfz.de/grace-fo/Level-1B/JPL/INSTRUMENT/RL04",
    "release": "RL04",
    "archive_tag": "ascii.noLRI",  # 或 ascii.LRI / ascii.ACX2
    "output_root": "data/gracefo",
    "start": "2025-05-10",
    "end": "2025-05-10",
    "satellites": ["GRCC", "GRCD"],
    "products": ["obs", "pod", "att"],  # GPS1B / GNV1B→SP3 / SCA1B
    "sp3_interval": 5,
    "sp3_sat_ids": {"GRCC": "333", "GRCD": "334"},
}
```

```bash
python download_leo/download_gracefo.py
```

输出：

```text
data/gracefo/
├── obs/grcc1300.25o              # GPS1B RINEX
├── pod/GRCC_2025130_POD.sp3      # GNV1B 转 SP3-d（卫星号 333）
└── att/GRCC_2025130_SCA.txt      # SCA1B 姿态
```

卫星简称：`GRCC`（号 333）、`GRCD`（号 334）。

- 按日下载 `gracefo_1B_YYYY-MM-DD_RL04.ascii.noLRI.tgz`，只提取所需成员，**不保留 tgz**。
- `pod` 经 `tools/GNV2SP3.py` 转为 **SP3-d**（`#dV`，时间系统 GPS）。
- 说明见 `doc/下载Gracefo数据.md`。

---

## 3. 测站日观测（IGS daily）

编辑 `download_Station/download_StationObs.py` 顶部 `CFG`（默认 2021 DOY 210–212、88 站）：

```python
CFG = {
    "host": "igs.gnsswhu.cn",
    "ftp_base": "pub/gps/data/daily",
    "output_root": "data/station_obs",
    "log_path": "data/station_obs/download_station_obs.log",
    "start": "2021-07-29",  # DOY 210
    "end": "2021-07-31",    # DOY 212
    "stations": ["hers", "nklg", "..."],  # 4 字符站名
}
```

```bash
pip install hatanaka   # .21d.gz / .crx.gz 需要
python download_Station/download_StationObs.py
```

远端目录：`{ftp_base}/{年}/{DOY}/{yy}o` 与 `{yy}d`。优先 `.yyo.gz`，否则 `.yyd.gz` / 长名 `.crx.gz`；解压后统一为短名，**不保留压缩包**。

```text
data/station_obs/2021/210/hers2100.21o
```

---

## 4. 测站 SINEX 周解坐标

编辑 `download_Station/download_StationSNX.py` 顶部 `CFG`：

```python
CFG = {
    "host": "igs.gnsswhu.cn",
    "products_root": "pub/gps/products",
    "output_root": "data/station_snx",
    "gps_weeks": [2168, 2169],
    "filename_template": "igs21P{week}.snx",
    # 或: "files": ["igs21P2168.snx", "igs21P2169.snx"],
}
```

```bash
pip install unlzw3   # .snx.Z 需要
python download_Station/download_StationSNX.py
```

远端：`pub/gps/products/{week}/igs21P{week}.snx.Z`，解压为 `.snx`，不保留 `.Z`。

```text
data/station_snx/2168/igs21P2168.snx
data/station_snx/2169/igs21P2169.snx
```

---

## 5. 精密星历产品（WUM / WMC / CODE）

编辑 `download_eph/download_precise.py` 顶部 `CFG`：

```python
CFG = {
    "host": "igs.gnsswhu.cn",
    "wum_root": "pub/whu/phasebias",
    "products_root": "pub/gps/products",
    "output_root": "data/eph",
    "log_path": "data/eph/download_eph.log",
    "start": "2025-06-24",
    "end": "2025-06-25",
    "centers": ["WUM", "WMC", "CODE"],
    "sol_type": "RAP",   # WUM 无 FIN；WMC 仅 FIN/RAP
    "contents": "ALL",   # 或 ["osb","clk","sp3","erp","att"]
}
```

```bash
python download_eph/download_precise.py
```

| 键 | 说明 |
|---|---|
| `centers` | `WUM` / `WMC`（`phasebias`，文件前缀分别为 `WUM` / `WMC`）、`CODE`（`gps/products/{GPS周}`，前缀 `COD`） |
| `sol_type` | 产品时效；**WUM 无 FIN**，**WMC 仅 FIN/RAP**，CODE 可选 FIN/RAP/ULT 等 |
| `contents` | `osb` / `clk` / `sp3` / `erp` / `att`，或 `ALL` |

输出示例：

```text
data/eph/
├── WUM/RAP/2025175/*.BIA *.CLK *.SP3 *.ERP *.OBX
├── WMC/RAP/2025175/
└── CODE/RAP/2025175/
```

- 下载后解压，不保留 `.gz`。
- 无匹配文件写入 `data/eph/download_eph.log` 并继续。
- CODE 长文件名规范自 **2022-11-27（GPS 周 2238）** 起；更早日期会跳过并记日志。
- 部分中心/时效组合本身不提供全部五类产品，属正常缺失。

更细的目录约定见 `doc/精密星历及其产品下载脚本.md`。

---

## 6. 广播星历（BRDM）

编辑 `download_eph/download_broadcast.py` 顶部 `CFG`：

```python
CFG = {
    "host": "igs.gnsswhu.cn",
    "ftp_base": "pub/gps/data/daily",
    "output_root": "data/eph/broadcast",
    "start": "2025-06-01",
    "end": "2025-06-04",
    "filename_template": "BRDM00DLR_S_{yyyyddd}0000_01D_MN.rnx.gz",
}
```

```bash
python download_eph/download_broadcast.py
```

输出：`data/eph/broadcast/{年}/{月}/BRDM00DLR_S_*.rnx.gz`（保留压缩包；已存在则跳过）。

---

## 测试

```bash
python -m unittest tests.test_download_swarm tests.test_download_eph -v
```

## 常见问题

1. **Swarm 提示未提供账号**  
   填写 `CFG['username']` 或环境变量 `SWARM_FTP_USERNAME`。

2. **Swarm TLS 证书校验失败**  
   检查本机 CA；确认环境允许后再设 `insecure_skip_verify=True`。

3. **`Invalid isoformat string`**  
   日期必须是 `YYYY-MM-DD`（如 `2025-05-20`，不是 `2025-5-20`）。

4. **精密产品提示缺失**  
   查看 `data/eph/download_eph.log`；可能是该中心/时效当日未发布，或产品类型本身不存在。

5. **只想重下某一天**  
   删除对应本地文件后重新运行即可。

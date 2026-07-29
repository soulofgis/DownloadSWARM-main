# DownloadSWARM

从 ESA Swarm FTP 下载 GNSS 观测（RINEX）与 POD 参考轨道（SP3），解压校验后按 PPP 工作流约定重命名。

## 依赖

- Python 3.9+（仅标准库，无需额外安装包）
- [ESA EO Sign-in](https://eo-sso-idp.eo.esa.int/) 账号，并已开通 Swarm 数据访问权限

## 快速开始

编辑 `scripts/download_swarm.py` 顶部的 `CFG` 字典：

```python
CFG = {
    "username": "your.name@example.com",
    "password": "your-password",  # 也可留空，运行时交互输入
    "host": "swarm-diss.eo.esa.int",
    "observation_root": "Level1b/Latest_baselines/GPSx_RO",
    "pod_root": "Level2daily/Latest_baselines/POD/RD",
    "output_root": "data/swarm",
    "start": "2025-06-01",  # UTC，含首日
    "end": "2025-06-05",    # UTC，含末日
    "satellites": ["SWMA", "SWMB", "SWMC"],
    "products": ["obs"],  # 或 ["pod"] / ["obs", "pod"]
    "insecure_skip_verify": False,
}
```

然后在仓库根目录运行：

```bash
python3 scripts/download_swarm.py
```

也可在代码中传入覆盖项（未给出的键沿用模块默认 `CFG`）：

```python
from scripts.download_swarm import main

main({
    "username": "your.name@example.com",
    "password": "your-password",
    "start": "2025-06-04",
    "end": "2025-06-04",
    "satellites": ["SWMA"],
    "products": ["pod"],
})
```

默认下载 **SWMA / SWMB / SWMC** 在该日期范围内、由 `products` 指定的产品（默认可观测）：

- Level-1b GNSS 观测：`Level1b/Latest_baselines/GPSx_RO`
- Level-2 POD 精密轨道：`Level2daily/Latest_baselines/POD/RD`

输出目录默认为 `data/swarm/`。原始压缩包下载到临时目录，标准化完成后自动删除，不保留 `raw/`。

## 配置项说明

| 键 | 默认值 | 说明 |
|---|---|---|
| `username` | `""` | ESA 账号邮箱；也可用环境变量 `SWARM_FTP_USERNAME` |
| `password` | `""` | ESA 密码；也可用 `SWARM_FTP_PASSWORD`，均空则交互输入 |
| `start` / `end` | `2025-06-01` / `2025-06-05` | UTC 日期（`YYYY-MM-DD` 或 `date`），含首尾 |
| `output_root` | `data/swarm` | 输出根目录 |
| `satellites` | `["SWMA", "SWMB", "SWMC"]` | 要下载的卫星 |
| `products` | `["obs"]` | 下载类型：`obs` / `pod`，可只选一种 |
| `host` | `swarm-diss.eo.esa.int` | FTP 主机 |
| `observation_root` | `Level1b/Latest_baselines/GPSx_RO` | 观测产品目录 |
| `pod_root` | `Level2daily/Latest_baselines/POD/RD` | POD 产品目录 |
| `insecure_skip_verify` | `False` | 仅在证书链无法验证且已获授权时设为 `True` |

## 输出结构与命名

```text
data/swarm/
├── obs/                          # 解压后的 RINEX 观测
│   └── swma1550.25o              # {星小写}{DOY}0.{年两位数}o
└── pod/                          # 解压后的 SP3 轨道
    └── SWMA_2025155_POD.sp3      # {星}_{年}{DOY}_POD.sp3
```

说明：

- 脚本**不改写** SP3/RINEX 内容，只解压、校验格式、按约定命名。
- Swarm-A/B/C 在官方 SP3 中的卫星号分别为 `L47` / `L48` / `L49`（本地文件名使用 `SWMA` / `SWMB` / `SWMC`）。
- 若目标文件已存在且格式校验通过，会跳过下载（`跳过已验证文件`）。

## 测试

```bash
python3 -m unittest tests.test_download_swarm -v
```

## 常见问题

1. **提示未提供账号**  
   在 `CFG['username']` 或环境变量 `SWARM_FTP_USERNAME` 中填写。

2. **TLS 证书校验失败**  
   先检查本机 CA 证书；确认环境允许时再将 `insecure_skip_verify` 设为 `True`。

3. **某日产品缺失 / 找到多个文件**  
   脚本要求每星每天在官方目录中恰好匹配一个产品；缺数或重名会报错退出。

4. **只想重新下载某个产品**  
   删除对应 `obs/` 或 `pod/` 文件后重新运行即可。

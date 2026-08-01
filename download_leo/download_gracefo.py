#!/usr/bin/env python3
"""从 GFZ ISDC 下载 GRACE-FO Level-1B（观测 / 参考轨道 / 姿态）并标准化输出。"""

from __future__ import annotations

import copy
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Literal, Mapping, Sequence

# 保证从仓库根目录可导入 tools.GNV2SP3
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools.GNV2SP3 import gnv1b2sp3, resolve_sat_id  # noqa: E402


ProductKind = Literal["obs", "pod", "att"]
DEFAULT_SATELLITES = ("GRCC", "GRCD")
DEFAULT_PRODUCTS: tuple[ProductKind, ...] = ("obs", "pod", "att")
VALID_PRODUCTS: frozenset[str] = frozenset({"obs", "pod", "att"})
VALID_SATELLITES: frozenset[str] = frozenset(DEFAULT_SATELLITES)

# 本地简称 -> 档案内字母代号；SP3 卫星号 GRCC=333、GRCD=334
SAT_LETTER = {"GRCC": "C", "GRCD": "D"}

# ---------------------------------------------------------------------------
# 使用时直接改这个字典，然后运行: python download_leo/download_gracefo.py
# ---------------------------------------------------------------------------
CFG: dict[str, Any] = {
    "base_url": "https://isdc-data.gfz.de/grace-fo/Level-1B/JPL/INSTRUMENT/RL04",
    "release": "RL04",
    # 档案后缀：ascii.noLRI（文档默认）/ ascii.LRI / ascii.ACX2
    "archive_tag": "ascii.noLRI",
    "output_root": "data/gracefo",
    "start": "2025-05-10",  # UTC，含首日；须 YYYY-MM-DD
    "end": "2025-05-10",  # UTC，含末日
    "satellites": ["GRCC", "GRCD"],
    # obs=GPS1B, pod=GNV1B->SP3, att=SCA1B
    "products": ["obs", "pod", "att"],
    # GNV 下采样间隔（秒）；None 表示 1 Hz 全量
    "sp3_interval": 5,
    # SP3 卫星号：GRCC=333，GRCD=334
    "sp3_sat_ids": {"GRCC": "333", "GRCD": "334"},
}


class ProductFormatError(ValueError):
    """产品内容无法识别为目标格式。"""


def _parse_cfg_date(value: date | datetime | str, key: str) -> date:
    """将 cfg 日期字段规范为 date。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise TypeError(
        f"cfg['{key}'] 应为 YYYY-MM-DD 字符串或 date，实际为 {type(value).__name__}"
    )


def daterange(start: date, end: date) -> Iterator[date]:
    """返回包含首尾的逐日序列。"""
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def resolve_cfg(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """
    合并并校验配置。

    参数:
        cfg: 用户配置；None 时使用模块 CFG。

    返回:
        规范化后的配置字典。
    """
    resolved = copy.deepcopy(CFG if cfg is None else {**CFG, **dict(cfg)})
    satellites = tuple(
        str(name).upper() for name in resolved.get("satellites", DEFAULT_SATELLITES)
    )
    if not satellites:
        raise ValueError("cfg['satellites'] 不能为空")
    for name in satellites:
        if name not in VALID_SATELLITES:
            raise ValueError(f"不支持的卫星: {name}；可选 GRCC / GRCD")

    products = tuple(
        str(kind).lower() for kind in resolved.get("products", DEFAULT_PRODUCTS)
    )
    if not products:
        raise ValueError("cfg['products'] 不能为空")
    for kind in products:
        if kind not in VALID_PRODUCTS:
            raise ValueError(f"不支持的产品类型: {kind}；可选 obs/pod/att")
    products = tuple(dict.fromkeys(products))  # type: ignore[assignment]

    start = _parse_cfg_date(resolved["start"], "start")
    end = _parse_cfg_date(resolved["end"], "end")
    if end < start:
        raise ValueError("cfg['end'] 不能早于 cfg['start']")

    interval_raw = resolved.get("sp3_interval", 5)
    if interval_raw is None or interval_raw == "":
        sp3_interval: float | None = None
    else:
        sp3_interval = float(interval_raw)
        if sp3_interval <= 0:
            raise ValueError("cfg['sp3_interval'] 须为正数或 None")

    sat_ids_cfg = dict(resolved.get("sp3_sat_ids") or {})
    sat_ids = {
        name: resolve_sat_id(name, sat_ids_cfg.get(name)) for name in satellites
    }

    return {
        "base_url": str(resolved["base_url"]).rstrip("/"),
        "release": str(resolved["release"]),
        "archive_tag": str(resolved["archive_tag"]),
        "output_root": Path(resolved["output_root"]),
        "start": start,
        "end": end,
        "satellites": satellites,
        "products": products,
        "sp3_interval": sp3_interval,
        "sp3_sat_ids": sat_ids,
    }


def output_filename(kind: ProductKind, satellite: str, day: date) -> str:
    """
    按与 Swarm 类似的约定生成本地文件名。

    obs: grcc1500.25o；pod: GRCC_2025150_POD.sp3；att: GRCC_2025150_SCA.txt
    """
    satellite = satellite.upper()
    doy = day.timetuple().tm_yday
    if kind == "obs":
        return f"{satellite.lower()}{doy:03d}0.{day.year % 100:02d}o"
    if kind == "pod":
        return f"{satellite}_{day.year}{doy:03d}_POD.sp3"
    if kind == "att":
        return f"{satellite}_{day.year}{doy:03d}_SCA.txt"
    raise ValueError(f"不支持的产品类型: {kind}")


def remote_archive_name(day: date, release: str, archive_tag: str) -> str:
    """构造远端日归档文件名。"""
    return f"gracefo_1B_{day.isoformat()}_{release}.{archive_tag}.tgz"


def remote_archive_url(base_url: str, day: date, release: str, archive_tag: str) -> str:
    """构造完整下载 URL：{base}/{year}/{filename}。"""
    name = remote_archive_name(day, release, archive_tag)
    return f"{base_url}/{day.year}/{name}"


def member_basename(kind: ProductKind, day: date, letter: str) -> str:
    """档案内目标成员基名。"""
    stamp = day.isoformat()
    if kind == "obs":
        return f"GPS1B_{stamp}_{letter}_04.rnx"
    if kind == "pod":
        return f"GNV1B_{stamp}_{letter}_04.txt"
    if kind == "att":
        return f"SCA1B_{stamp}_{letter}_04.txt"
    raise ValueError(kind)


def _is_rinex_observation(payload: bytes) -> bool:
    header = payload[:200_000].decode("ascii", errors="replace")
    return (
        "RINEX VERSION / TYPE" in header
        and "OBSERVATION DATA" in header
        and "END OF HEADER" in header
    )


def _is_sp3(payload: bytes) -> bool:
    lines = payload[:200_000].decode("ascii", errors="replace").splitlines()
    return bool(lines) and lines[0].startswith("#") and any(
        line.startswith("*") for line in lines
    )


def _is_sca(payload: bytes) -> bool:
    text = payload[:200_000].decode("ascii", errors="replace")
    return "SCA1B" in text or "End of YAML header" in text or "quaternion" in text.lower()


def download_url(url: str, local_path: Path) -> None:
    """
    HTTP(S) 下载到本地，先写临时文件再替换。

    参数:
        url: 远端 URL。
        local_path: 本地目标路径。
    """
    local_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = local_path.with_name(f".{local_path.name}.part")
    request = urllib.request.Request(url, headers={"User-Agent": "DownloadSWARM/gracefo"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response, temporary.open(
            "wb"
        ) as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
    except urllib.error.HTTPError as error:
        if temporary.exists():
            temporary.unlink()
        raise RuntimeError(f"下载失败 HTTP {error.code}: {url}") from error
    except urllib.error.URLError as error:
        if temporary.exists():
            temporary.unlink()
        raise RuntimeError(f"下载失败: {url}: {error}") from error
    temporary.replace(local_path)


def extract_members(
    archive_path: Path, wanted_basenames: Sequence[str], dest_dir: Path
) -> dict[str, Path]:
    """
    从 tgz 中按 basename 提取成员，不保留压缩包外的其它文件。

    参数:
        archive_path: .tgz 路径。
        wanted_basenames: 需要的文件名列表。
        dest_dir: 解压目标目录。

    返回:
        basename -> 本地路径。
    """
    wanted = set(wanted_basenames)
    found: dict[str, Path] = {}
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            name = Path(member.name).name
            if name not in wanted:
                continue
            extracted = archive.extractfile(member)
            if extracted is None:
                continue
            target = dest_dir / name
            target.write_bytes(extracted.read())
            found[name] = target
    missing = wanted - set(found)
    if missing:
        raise RuntimeError(f"{archive_path.name} 缺少成员: {', '.join(sorted(missing))}")
    return found


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_bytes(payload)
    temporary.replace(target)


def _skip_existing(target: Path, kind: ProductKind) -> bool:
    """已存在且格式正确则跳过。"""
    if not target.exists() or target.stat().st_size <= 0:
        return False
    payload = target.read_bytes()
    if kind == "obs":
        return _is_rinex_observation(payload)
    if kind == "pod":
        return _is_sp3(payload)
    return _is_sca(payload) or len(payload) > 100


def process_day(
    day: date,
    options: Mapping[str, Any],
) -> None:
    """
    下载单日 tgz，提取所需产品并标准化命名；完成后删除压缩包。

    参数:
        day: UTC 日。
        options: resolve_cfg 结果。
    """
    products: tuple[ProductKind, ...] = options["products"]
    satellites: tuple[str, ...] = options["satellites"]
    output_root: Path = options["output_root"]

    # 若当日全部目标已就绪则不再下载大包
    pending: list[tuple[str, ProductKind, Path]] = []
    for satellite in satellites:
        for kind in products:
            target = (
                output_root
                / ("obs" if kind == "obs" else "pod" if kind == "pod" else "att")
                / output_filename(kind, satellite, day)
            )
            if _skip_existing(target, kind):
                print(f"跳过已验证文件: {target}")
            else:
                pending.append((satellite, kind, target))
    if not pending:
        return

    url = remote_archive_url(
        options["base_url"], day, options["release"], options["archive_tag"]
    )
    with tempfile.TemporaryDirectory(prefix="gracefo_dl_") as tmp:
        tmp_dir = Path(tmp)
        archive_path = tmp_dir / remote_archive_name(
            day, options["release"], options["archive_tag"]
        )
        print(f"下载 {url}")
        download_url(url, archive_path)

        wanted_names: list[str] = []
        for satellite, kind, _target in pending:
            letter = SAT_LETTER[satellite]
            # pod 需要 GNV 原文；obs/att 直接取档案成员
            src_kind: ProductKind = kind
            wanted_names.append(member_basename(src_kind, day, letter))
        # 去重
        wanted_names = list(dict.fromkeys(wanted_names))
        members = extract_members(archive_path, wanted_names, tmp_dir / "extract")

        for satellite, kind, target in pending:
            letter = SAT_LETTER[satellite]
            source_name = member_basename(kind, day, letter)
            source_path = members[source_name]
            if kind == "obs":
                payload = source_path.read_bytes()
                if not _is_rinex_observation(payload):
                    raise ProductFormatError(f"{source_name} 不是 RINEX 观测")
                _atomic_write_bytes(target, payload)
            elif kind == "att":
                payload = source_path.read_bytes()
                if not (_is_sca(payload) or len(payload) > 100):
                    raise ProductFormatError(f"{source_name} 不是可用 SCA1B")
                _atomic_write_bytes(target, payload)
            else:
                sat_id = options["sp3_sat_ids"][satellite]
                gnv1b2sp3(
                    source_path,
                    target,
                    sat_id=sat_id,
                    interval=options["sp3_interval"],
                    write_velocity=True,
                )
                if not _is_sp3(target.read_bytes()):
                    raise ProductFormatError(f"生成的 SP3 无效: {target}")
            print(f"生成 {target}")
        # TemporaryDirectory 退出时删除 tgz 与中间文件


def main(cfg: Mapping[str, Any] | None = None) -> int:
    """
    按 cfg 下载 GRACE-FO 产品。

    参数:
        cfg: 配置字典；None 时读取模块 CFG。
    """
    try:
        options = resolve_cfg(cfg)
    except (TypeError, ValueError) as error:
        print(f"失败: {error}", file=sys.stderr)
        return 1

    try:
        for day in daterange(options["start"], options["end"]):
            process_day(day, options)
    except (OSError, RuntimeError, ProductFormatError, ValueError) as error:
        print(f"失败: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

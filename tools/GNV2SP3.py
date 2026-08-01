#!/usr/bin/env python3
"""将 GRACE-FO GNV1B 轨道转换为 IGS SP3-d 格式。"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Sequence

# GNV1B 的 gps_time 为相对「UTC 2000-01-01 11:59:47」的连续秒。
# 该历元对应当时 GPST = UTC + 13 s，即 2000-01-01 12:00:00 GPST。
# 在此基础上直接累加秒数即得 GPST，勿再套用当今跳秒表（对应论文/手册时间约定）。
_DELTA_UTC2GPS_2000 = 13
_EPOCH_GPST = datetime(2000, 1, 1, 11, 59, 47) + timedelta(seconds=_DELTA_UTC2GPS_2000)
_GPS_WEEK_EPOCH = datetime(1980, 1, 6)
_MJD_EPOCH = datetime(1858, 11, 17)

# 默认 LEO 卫星号：GRCC=333，GRCD=334（本仓库约定）
DEFAULT_SAT_ID = {
    "C": "333",
    "D": "334",
    "GRCC": "333",
    "GRCD": "334",
    "GRACEC": "333",
    "GRACED": "334",
}

_BAD_CLOCK = 999999.999999


def gnv1b2sp3(
    gnv1b_file: str | Path,
    sp3_file: str | Path,
    sat_id: str = "333",
    interval: float | None = None,
    write_velocity: bool = True,
    agency: str = "WHU",
    coord_frame: str = "ITRF",
) -> int:
    """
    将 GRACE-FO GNV1B 文件转换为 SP3-d 文件。

    参数:
        gnv1b_file: GNV1B 输入路径。
        sp3_file: SP3-d 输出路径。
        sat_id: SP3 卫星标识，3 字符；GRCC=333、GRCD=334。
        interval: 输出采样间隔（秒）；None 表示保留原始采样。
        write_velocity: True 时写 V 记录，首行 Pos/Vel 标志为 V。
        agency: 首行 Agency 字段（4 字符）。
        coord_frame: 首行 Coordinate Sys 字段（5 字符）。

    返回:
        写入的历元数。
    """
    sat_id = _normalise_sat_id(sat_id)
    records = _read_gnv1b(Path(gnv1b_file), interval)
    if not records:
        raise ValueError(f"GNV1B 无有效地固系轨道记录: {gnv1b_file}")
    _write_sp3d(
        records,
        Path(sp3_file),
        sat_id=sat_id,
        write_velocity=write_velocity,
        agency=agency,
        coord_frame=coord_frame,
    )
    return len(records)


def resolve_sat_id(satellite: str, override: str | None = None) -> str:
    """
    由本地卫星名解析 SP3 sat_id。

    参数:
        satellite: 如 GRCC / GRCD / C / D。
        override: 非空时优先使用。

    返回:
        3 字符 SP3 卫星号（如 333 / 334）。
    """
    if override:
        return _normalise_sat_id(override)
    key = satellite.strip().upper()
    if key in DEFAULT_SAT_ID:
        return DEFAULT_SAT_ID[key]
    if len(key) == 1 and key in "CD":
        return DEFAULT_SAT_ID[key]
    raise ValueError(f"无法解析卫星号: {satellite}")


def _normalise_sat_id(sat_id: str) -> str:
    """
    校验并规范为 3 字符卫星 ID。

    支持纯数字（333/334）或字母+两位（L33）；本仓库 GRACE-FO 默认用 333/334。
    """
    text = sat_id.strip().upper()
    if len(text) != 3:
        raise ValueError(f"非法 SP3 sat_id: {sat_id}；须为 3 字符，如 333 或 L33")
    if text.isdigit():
        return text
    if text[0].isalpha() and text[1:].isdigit():
        return f"{text[0]}{int(text[1:]):02d}"
    raise ValueError(f"非法 SP3 sat_id: {sat_id}；须为 3 字符，如 333 或 L33")


def _parse_gnv_data_line(
    parts: Sequence[str],
) -> tuple[float, str, float, float, float, float, float, float] | None:
    """
    解析 GNV1B 数据行，兼容两种常见列布局。

    布局 A: time id ref x y z ex ey ez vx vy vz ...
    布局 B: time mission id ref x y z ex ey ez vx vy vz ...
    """
    try:
        gps_time = float(parts[0])
    except (ValueError, IndexError):
        return None

    if len(parts) >= 12 and parts[2].upper() in {"E", "I"}:
        try:
            return (
                gps_time,
                parts[2].upper(),
                float(parts[3]),
                float(parts[4]),
                float(parts[5]),
                float(parts[9]),
                float(parts[10]),
                float(parts[11]),
            )
        except ValueError:
            return None
    if len(parts) >= 13 and parts[3].upper() in {"E", "I"}:
        try:
            return (
                gps_time,
                parts[3].upper(),
                float(parts[4]),
                float(parts[5]),
                float(parts[6]),
                float(parts[10]),
                float(parts[11]),
                float(parts[12]),
            )
        except ValueError:
            return None
    return None


def _read_gnv1b(
    filepath: Path, interval: float | None
) -> list[tuple[datetime, float, float, float, float, float, float]]:
    """
    读取 GNV1B，仅保留地固系（coord_ref=E）记录。

    返回:
        [(gpst, x,y,z m, vx,vy,vz m/s), ...]
    """
    records: list[tuple[datetime, float, float, float, float, float, float]] = []
    data_started = False
    base_dt: datetime | None = None

    with filepath.open("r", encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = raw.strip()
            if not data_started:
                if line == "# End of YAML header":
                    data_started = True
                continue
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            parsed = _parse_gnv_data_line(parts)
            if parsed is None:
                continue
            gps_time, coord_ref, xpos, ypos, zpos, xvel, yvel, zvel = parsed
            # I=惯性系，E=地固系；SP3 需要地固系
            if coord_ref != "E":
                continue

            dt = _EPOCH_GPST + timedelta(seconds=gps_time)
            if interval is None:
                records.append((dt, xpos, ypos, zpos, xvel, yvel, zvel))
                continue
            if base_dt is None:
                base_dt = dt
                records.append((dt, xpos, ypos, zpos, xvel, yvel, zvel))
                continue
            elapsed = (dt - base_dt).total_seconds()
            # 按目标间隔取最接近整倍秒的历元
            nearest = round(elapsed / interval) * interval
            if abs(elapsed - nearest) < 0.5:
                if records and abs((dt - records[-1][0]).total_seconds()) < 1e-6:
                    continue
                records.append((dt, xpos, ypos, zpos, xvel, yvel, zvel))
    return records


def _write_sp3d(
    records: Sequence[tuple[datetime, float, float, float, float, float, float]],
    sp3_file: Path,
    sat_id: str,
    write_velocity: bool,
    agency: str,
    coord_frame: str,
) -> None:
    """按 SP3-d 列格式写入文件（含至少 5 条 + / ++ 与 4 条 /*）。"""
    first_dt = records[0][0]
    epoch_num = len(records)
    if epoch_num > 1:
        # 名义间隔取相邻中位数，兼容轻微不规则 LEO 历元
        gaps = sorted(
            (records[i + 1][0] - records[i][0]).total_seconds()
            for i in range(min(epoch_num - 1, 200))
        )
        interval = gaps[len(gaps) // 2]
        if interval <= 0:
            interval = 1.0
    else:
        interval = 1.0

    gps_week, gps_sow = _datetime_to_gps_week_sow(first_dt)
    mjd, fractional_day = _datetime_to_mjd_fraction(first_dt)
    pos_vel_flag = "V" if write_velocity else "P"
    agency4 = (agency + "    ")[:4]
    frame5 = (coord_frame + "     ")[:5]

    sp3_file.parent.mkdir(parents=True, exist_ok=True)
    temporary = sp3_file.with_name(f".{sp3_file.name}.tmp")
    with temporary.open("w", encoding="ascii", newline="\n") as handle:
        # Line 1: #d + P/V + 起始历元 + 历元数 + 描述字段
        handle.write(
            f"#d{pos_vel_flag}"
            f"{first_dt.year:4d} {first_dt.month:2d} {first_dt.day:2d} "
            f"{first_dt.hour:2d} {first_dt.minute:2d}"
            f"{_seconds_field(first_dt)}"
            f"{epoch_num:8d} "
            f"{'ORBIT':5s} {frame5:5s} {'FIT':3s} {agency4:4s}\n"
        )
        # Line 2: ## GPS 周、周内秒、间隔、MJD、日内小数天
        handle.write(
            f"## "
            f"{gps_week:4d} "
            f"{gps_sow:15.8f} "
            f"{interval:14.8f} "
            f"{mjd:5d} "
            f"{fractional_day:15.13f}\n"
        )
        _write_plus_and_accuracy(handle, [sat_id])
        # %c：时间系统 GPS；文件类型 L 表示 LEO
        handle.write("%c L  cc GPS ccc cccc cccc cccc cccc ccccc ccccc ccccc ccccc\n")
        handle.write("%c cc cc ccc ccc cccc cccc cccc cccc ccccc ccccc ccccc ccccc\n")
        handle.write("%f  1.2500000  1.025000000  0.00000000000  0.000000000000000\n")
        handle.write("%f  0.0000000  0.000000000  0.00000000000  0.000000000000000\n")
        handle.write("%i    0    0    0    0      0      0      0      0         0\n")
        handle.write("%i    0    0    0    0      0      0      0      0         0\n")
        comments = [
            "GNV1B to SP3-d converter (DownloadSWARM / gposPy)",
            f"Source: {sp3_file.name} ; sat={sat_id} ; frame=ECF(E)",
            "Time: GNV continuous seconds from 2000-01-01 mapped to GPST",
            "Pos km, Vel dm/s; clock unknown set to 999999.999999",
        ]
        for comment in comments:
            handle.write(f"/* {comment[:77]:<77s}\n")

        for dt, xpos, ypos, zpos, xvel, yvel, zvel in records:
            handle.write(_format_epoch_line(dt))
            # P 记录：位置 km，钟差未知填 999999.999999
            handle.write(
                f"P{sat_id}"
                f"{xpos / 1000.0:14.6f}"
                f"{ypos / 1000.0:14.6f}"
                f"{zpos / 1000.0:14.6f}"
                f"{_BAD_CLOCK:14.6f}\n"
            )
            if write_velocity:
                # V 记录：速度 dm/s（m/s * 10）
                handle.write(
                    f"V{sat_id}"
                    f"{xvel * 10.0:14.6f}"
                    f"{yvel * 10.0:14.6f}"
                    f"{zvel * 10.0:14.6f}"
                    f"{0.0:14.6f}\n"
                )
        handle.write("EOF\n")
    temporary.replace(sp3_file)


def _write_plus_and_accuracy(handle, sat_ids: Sequence[str]) -> None:
    """写入至少 5 行 + 卫星号与 5 行 ++ 精度指数。"""
    n_sat = len(sat_ids)
    padded: list[str] = list(sat_ids) + ["  0"] * (max(5, math.ceil(max(n_sat, 1) / 17)) * 17 - n_sat)
    n_lines = max(5, math.ceil(len(padded) / 17))
    for line_idx in range(n_lines):
        chunk = padded[line_idx * 17 : (line_idx + 1) * 17]
        ids = "".join(f"{sid:>3s}"[:3] for sid in chunk)
        if line_idx == 0:
            handle.write(f"+  {n_sat:3d}   {ids}\n")
        else:
            handle.write(f"+        {ids}\n")
    for line_idx in range(n_lines):
        acc = "".join(f"{0:3d}" for _ in range(17))
        handle.write(f"++       {acc}\n")


def _seconds_field(dt: datetime) -> str:
    """历元秒字段：列 20 空格 + F11.8。"""
    second = dt.second + dt.microsecond / 1e6
    return f"{second:12.8f}"


def _format_epoch_line(dt: datetime) -> str:
    """格式化 SP3 历元行 `*  yyyy mm dd hh mm sssssssssss`。"""
    return (
        f"*  {dt.year:4d} {dt.month:2d} {dt.day:2d} "
        f"{dt.hour:2d} {dt.minute:2d}{_seconds_field(dt)}\n"
    )


def _datetime_to_gps_week_sow(dt: datetime) -> tuple[int, float]:
    """datetime(GPST) -> (GPS 周, 周内秒)。"""
    delta = dt - _GPS_WEEK_EPOCH
    weeks = delta.days // 7
    sow = (
        (delta.days - weeks * 7) * 86400.0
        + dt.hour * 3600.0
        + dt.minute * 60.0
        + dt.second
        + dt.microsecond / 1e6
    )
    return weeks, sow


def _datetime_to_mjd_fraction(dt: datetime) -> tuple[int, float]:
    """datetime -> (MJD 整数日, 日内小数天)。"""
    delta = dt - _MJD_EPOCH
    mjd = delta.days
    fraction = (
        dt.hour * 3600.0 + dt.minute * 60.0 + dt.second + dt.microsecond / 1e6
    ) / 86400.0
    return mjd, fraction


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 3:
        print(
            "用法: python tools/GNV2SP3.py <GNV1B.txt> <out.sp3> [sat_id] [interval_s]",
            file=sys.stderr,
        )
        raise SystemExit(2)
    src = Path(sys.argv[1])
    dst = Path(sys.argv[2])
    sid = sys.argv[3] if len(sys.argv) > 3 else "333"
    iv = float(sys.argv[4]) if len(sys.argv) > 4 else None
    n = gnv1b2sp3(src, dst, sat_id=sid, interval=iv)
    print(f"Converted {n} epochs: {src} -> {dst}")

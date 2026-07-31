#!/usr/bin/env python3
"""从武大 IGS 镜像下载多系统广播星历（BRDM）。"""

from __future__ import annotations

import copy
import sys
from datetime import date, datetime, timedelta
from ftplib import FTP, all_errors, error_perm
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Mapping


# ---------------------------------------------------------------------------
# 使用时直接改这个字典，然后运行: python download_eph/download_broadcast.py
# ---------------------------------------------------------------------------
CFG: dict[str, Any] = {
    "host": "igs.gnsswhu.cn",
    "ftp_base": "pub/gps/data/daily",
    # 输出：data/eph/broadcast/{年}/{月}/
    "output_root": "data/eph/broadcast",
    "start": "2025-06-01",  # UTC，含首日；须 YYYY-MM-DD
    "end": "2025-06-04",  # UTC，含末日
    # 远端文件名模板；{yyyyddd} 为年+年积日
    "filename_template": "BRDM00DLR_S_{yyyyddd}0000_01D_MN.rnx.gz",
}


def _parse_cfg_date(value: date | datetime | str, key: str) -> date:
    """将 cfg 中的日期字段规范为 date。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise TypeError(
        f"cfg['{key}'] 应为 YYYY-MM-DD 字符串或 date，实际为 {type(value).__name__}"
    )


def resolve_cfg(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """
    合并用户 cfg 与默认值，并规范类型。

    参数:
        cfg: 用户配置字典；为 None 时使用模块级 CFG。

    返回:
        解析后的配置字典。
    """
    resolved = copy.deepcopy(CFG if cfg is None else {**CFG, **dict(cfg)})
    start = _parse_cfg_date(resolved["start"], "start")
    end = _parse_cfg_date(resolved["end"], "end")
    if end < start:
        raise ValueError("cfg['end'] 不能早于 cfg['start']")
    template = str(resolved.get("filename_template", "")).strip()
    if "{yyyyddd}" not in template:
        raise ValueError("cfg['filename_template'] 须包含 {yyyyddd} 占位符")
    return {
        "host": str(resolved["host"]),
        "ftp_base": str(resolved["ftp_base"]).strip("/"),
        "output_root": Path(resolved["output_root"]),
        "start": start,
        "end": end,
        "filename_template": template,
    }


def daterange(start: date, end: date) -> Iterator[date]:
    """返回包含首尾日期的逐日序列。"""
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def year_doy_tag(day: date) -> str:
    """返回 YYYYDDD 标记。"""
    return f"{day.year}{day.timetuple().tm_yday:03d}"


def build_remote_directory(ftp_base: str, day: date) -> str:
    """
    构建 FTP 远端日目录。

    对应论文/惯例路径: {base}/{yyyy}/{ddd}/{yy}p
    """
    doy = day.timetuple().tm_yday
    yy = day.year % 100
    return str(PurePosixPath(ftp_base) / f"{day.year}" / f"{doy:03d}" / f"{yy:02d}p")


def build_filename(template: str, day: date) -> str:
    """按模板生成广播星历文件名。"""
    return template.format(yyyyddd=year_doy_tag(day))


def build_local_path(output_root: Path, day: date, filename: str) -> Path:
    """
    生成本地路径。

    目录约定: data/eph/broadcast/{年}/{月}/{文件名}
    """
    return output_root / f"{day.year}" / f"{day.month:02d}" / filename


def connect(host: str) -> FTP:
    """建立匿名 FTP 会话（被动模式）。"""
    client = FTP(host, timeout=60)
    client.login()
    client.set_pasv(True)
    return client


def download_file(ftp: FTP, remote_path: str, local_path: Path) -> None:
    """二进制下载一个文件，先写临时文件再替换。"""
    local_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = local_path.with_name(f".{local_path.name}.part")
    with temporary.open("wb") as handle:
        ftp.retrbinary(f"RETR {remote_path}", handle.write)
    temporary.replace(local_path)


def download_one_day(
    ftp: FTP,
    day: date,
    ftp_base: str,
    output_root: Path,
    filename_template: str,
) -> bool:
    """
    下载单天广播星历。

    参数:
        ftp: 已登录 FTP。
        day: UTC 日。
        ftp_base / output_root / filename_template: 路径与命名配置。

    返回:
        True 表示成功或已存在跳过；False 表示失败。
    """
    filename = build_filename(filename_template, day)
    remote_dir = build_remote_directory(ftp_base, day)
    remote_path = str(PurePosixPath(remote_dir) / filename)
    local_path = build_local_path(output_root, day, filename)

    if local_path.exists() and local_path.stat().st_size > 0:
        print(f"  [跳过] 已存在: {local_path}")
        return True

    try:
        print(f"  [下载] {remote_path}")
        download_file(ftp, remote_path, local_path)
        print(f"  [生成] {local_path}")
        return True
    except error_perm as error:
        print(f"  [错误] FTP 权限/文件不存在: {error}", file=sys.stderr)
    except all_errors + (OSError,) as error:
        print(f"  [错误] 下载失败 {filename}: {error}", file=sys.stderr)

    if local_path.exists() and local_path.stat().st_size == 0:
        local_path.unlink()
    part = local_path.with_name(f".{local_path.name}.part")
    if part.exists():
        part.unlink()
    return False


def main(cfg: Mapping[str, Any] | None = None) -> int:
    """
    按 cfg 下载日期范围内的广播星历。

    参数:
        cfg: 配置字典；为 None 时读取模块顶部的 CFG。
    """
    try:
        options = resolve_cfg(cfg)
    except (TypeError, ValueError) as error:
        print(f"失败: {error}", file=sys.stderr)
        return 1

    start: date = options["start"]
    end: date = options["end"]
    days = list(daterange(start, end))
    print(f"=== 广播星历下载 [{start} ~ {end}]，共 {len(days)} 天 ===")
    print(f"=== 存储路径: {options['output_root']} ===\n")

    ftp: FTP | None = None
    success_cnt = 0
    fail_list: list[date] = []
    try:
        ftp = connect(options["host"])
        print(f"已连接 FTP: {options['host']}\n")
        for day in days:
            print(f"[{day}]  DOY={day.timetuple().tm_yday:03d}")
            ok = download_one_day(
                ftp,
                day,
                options["ftp_base"],
                options["output_root"],
                options["filename_template"],
            )
            if ok:
                success_cnt += 1
            else:
                fail_list.append(day)
    except all_errors + (OSError,) as error:
        print(f"\n[错误] FTP 连接异常: {error}", file=sys.stderr)
        return 1
    finally:
        if ftp is not None:
            try:
                ftp.quit()
            except all_errors:
                try:
                    ftp.close()
                except all_errors:
                    pass

    print(f"\n=== 下载完成：成功 {success_cnt}/{len(days)} 天 ===")
    if fail_list:
        print("以下日期下载失败：", file=sys.stderr)
        for day in fail_list:
            print(
                f"  - {day}  (DOY={day.timetuple().tm_yday:03d})",
                file=sys.stderr,
            )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

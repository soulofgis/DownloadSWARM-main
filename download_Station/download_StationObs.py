#!/usr/bin/env python3
"""从武大 IGS 镜像批量下载测站日观测（RINEX），解压为短文件名 .yyo。"""

from __future__ import annotations

import copy
import gzip
import logging
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from ftplib import FTP, all_errors, error_perm
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Mapping, Sequence


# ---------------------------------------------------------------------------
# 使用时直接改这个字典，然后运行: python download_StationObs/download_StationObs.py
# ---------------------------------------------------------------------------
CFG: dict[str, Any] = {
    "host": "igs.gnsswhu.cn",
    "ftp_base": "pub/gps/data/daily",
    # 输出：data/station_obs/{年}/{DOY}/
    "output_root": "data/station_obs",
    "log_path": "data/station_obs/download_station_obs.log",
    "start": "2021-08-01",  # UTC，含首日；对应 2021 DOY 210
    "end": "2021-08-01",  # UTC，含末日；对应 2021 DOY 212
    # 4 字符测站名（小写）；也可在运行时覆盖
    "stations": [
        "hers", "nklg", "nya2", "ons1", "jctw", "orid", "kiru", "mbar", "nico", "syog",
        "mal2", "djig", "aruc", "abpo", "cztg", "sey2", "reun", "ural", "maw1", "kit3",
        "krgg", "dgar", "bik0", "iisc", "dav1", "lhaz", "cpnm", "badg", "bako", "jog2",
        "cas1", "hksl", "pert", "ptgg", "daej", "gamg", "darw", "cedu", "dumg", "guam",
        "mobs", "tow2", "pngm", "mcil", "mac1", "kouc", "arht", "ous2", "maju", "laut",
        "ftna", "owmg", "tong", "ckis", "kokv", "gcgo", "gamb", "chwk", "jplm", "yell",
        "amc4", "mdo1", "flin", "glps", "kuj2", "gods", "scub", "bogt", "areg", "sant",
        "thu2", "rgdg", "sch2", "unb3", "cro1", "palm", "kour", "stj3", "poal", "bele",
        "qaq1", "enao", "cpvg", "reyk", "mas1", "hofn", "ascg", "roag",
    ],
}

# 长文件名 RINEX3：AAAA00CCC_R_YYYYDDD..._MO.crx.gz
_LONG_NAME_RE = re.compile(
    r"^(?P<sta>[A-Za-z0-9]{4})[0-9]{2}[A-Za-z0-9]{3}_[A-Z]_"
    r"(?P<yyyyddd>\d{7}).*_MO\.(?P<ext>crx|rnx)(?:\.(?P<comp>gz|GZ|Z|z))?$",
    re.IGNORECASE,
)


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
    合并用户 cfg 与默认值，并规范类型。

    参数:
        cfg: 用户配置；None 时使用模块 CFG。

    返回:
        规范化配置字典。
    """
    resolved = copy.deepcopy(CFG if cfg is None else {**CFG, **dict(cfg)})
    stations = tuple(
        str(name).strip().lower() for name in resolved.get("stations", [])
    )
    if not stations:
        raise ValueError("cfg['stations'] 不能为空")
    for name in stations:
        if len(name) != 4 or not name.isalnum():
            raise ValueError(f"测站名须为 4 位字母数字: {name}")

    start = _parse_cfg_date(resolved["start"], "start")
    end = _parse_cfg_date(resolved["end"], "end")
    if end < start:
        raise ValueError("cfg['end'] 不能早于 cfg['start']")

    return {
        "host": str(resolved["host"]),
        "ftp_base": str(resolved["ftp_base"]).strip("/"),
        "output_root": Path(resolved["output_root"]),
        "log_path": Path(resolved["log_path"]),
        "start": start,
        "end": end,
        "stations": tuple(dict.fromkeys(stations)),
    }


def setup_logger(log_path: Path) -> logging.Logger:
    """配置 UTF-8 文件日志（终端进度用 print）。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("download_station_obs")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    return logger


def connect(host: str) -> FTP:
    """建立匿名 FTP 被动会话。"""
    client = FTP(host, timeout=120)
    client.login()
    client.set_pasv(True)
    return client


def output_filename(station: str, day: date) -> str:
    """生成本地短文件名：{sta}{ddd}0.{yy}o。"""
    doy = day.timetuple().tm_yday
    return f"{station.lower()}{doy:03d}0.{day.year % 100:02d}o"


def output_path(output_root: Path, day: date, station: str) -> Path:
    """本地路径：data/station_obs/{年}/{DOY}/{短文件名}。"""
    doy = day.timetuple().tm_yday
    return output_root / f"{day.year}" / f"{doy:03d}" / output_filename(station, day)


def remote_obs_dir(ftp_base: str, day: date, kind: str) -> str:
    """
    构造远端日目录。

    kind: 'o' -> {yy}o（已是观测），'d' -> {yy}d（Hatanaka）。
    """
    doy = day.timetuple().tm_yday
    yy = day.year % 100
    return str(PurePosixPath(ftp_base) / f"{day.year}" / f"{doy:03d}" / f"{yy:02d}{kind}")


def _list_remote_names(ftp: FTP, directory: str) -> list[str]:
    """列出远端目录 basename；目录不存在则返回空列表。"""
    try:
        return [PurePosixPath(item).name for item in ftp.nlst(directory)]
    except error_perm:
        return []
    except all_errors as error:
        raise RuntimeError(f"无法列出 FTP 目录 {directory}: {error}") from error


def select_remote_file(
    station: str,
    day: date,
    names_o: Sequence[str],
    names_d: Sequence[str],
) -> tuple[str, str] | None:
    """
    为测站/日期选择最优远端文件。

    优先级：
      1. {yy}o/{sta}{ddd}0.{yy}o[.gz]
      2. {yy}d/{sta}{ddd}0.{yy}d[.gz|.Z]
      3. {yy}d/ 长文件名 {STA}.._{yyyy}{ddd}.._MO.crx.gz

    返回:
        (子目录 kind 'o'|'d', basename)；无匹配则 None。
    """
    sta = station.lower()
    doy = day.timetuple().tm_yday
    yy = day.year % 100
    yyyyddd = f"{day.year}{doy:03d}"
    short_o = f"{sta}{doy:03d}0.{yy:02d}o"
    short_d = f"{sta}{doy:03d}0.{yy:02d}d"

    # 1) 已解 Hatanaka 的观测（仅需 gunzip）
    for name in names_o:
        lower = name.lower()
        if lower == short_o or lower == f"{short_o}.gz":
            return "o", name

    # 2) 短名 Hatanaka（优先 .gz，.Z 最后再考虑）
    for name in names_d:
        if name.lower() == f"{short_d}.gz":
            return "d", name

    # 3) RINEX3 长文件名 crx/rnx
    long_hits: list[str] = []
    for name in names_d:
        match = _LONG_NAME_RE.match(name)
        if match is None:
            continue
        if match.group("sta").lower() != sta:
            continue
        if match.group("yyyyddd") != yyyyddd:
            continue
        long_hits.append(name)
    if long_hits:
        long_hits.sort(
            key=lambda n: (
                0 if n.lower().endswith(".crx.gz") else 1 if ".crx" in n.lower() else 2,
                n.lower(),
            )
        )
        return "d", long_hits[0]

    # 4) 短名 .yyD / .yyD.Z（无 .gz / 长名时的兜底）
    for suffix in (short_d, f"{short_d}.z"):
        for name in names_d:
            if name.lower() == suffix:
                return "d", name
    return None


def download_file(ftp: FTP, remote_path: str, local_path: Path) -> None:
    """二进制下载，先写临时文件再替换。"""
    local_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = local_path.with_name(f".{local_path.name}.part")
    with temporary.open("wb") as handle:
        ftp.retrbinary(f"RETR {remote_path}", handle.write)
    temporary.replace(local_path)


def _gunzip_bytes(payload: bytes) -> bytes:
    """解压 gzip 字节流。"""
    return gzip.decompress(payload)


def _hatanaka_to_rinex(payload: bytes) -> bytes:
    """
    Hatanaka（.crx / .yyD）还原为 RINEX 文本。

    优先使用可选依赖 hatanaka；否则尝试系统 crx2rnx / CRX2RNX。
    """
    try:
        from hatanaka import crx2rnx  # type: ignore

        restored = crx2rnx(payload, skip_strange_epochs=True)
        if isinstance(restored, str):
            return restored.encode("ascii", errors="replace")
        return bytes(restored)
    except ImportError:
        pass

    for cmd in ("crx2rnx", "CRX2RNX"):
        if shutil.which(cmd) is None:
            continue
        with tempfile.TemporaryDirectory(prefix="crx_") as tmp:
            src = Path(tmp) / "in.crx"
            src.write_bytes(payload)
            # RNXCMP：crx2rnx 就地生成同名 .rnx 或替换扩展名
            result = subprocess.run(
                [cmd, str(src)],
                capture_output=True,
                text=True,
                check=False,
            )
            candidates = list(Path(tmp).glob("*.rnx")) + list(Path(tmp).glob("*.*o"))
            if result.returncode == 0 and candidates:
                return candidates[0].read_bytes()
            raise RuntimeError(
                f"{cmd} 失败: {result.stderr.strip() or result.stdout.strip()}"
            )

    raise RuntimeError(
        "需要 Hatanaka 解压：请 pip install hatanaka，或安装 RNXCMP 并将 crx2rnx 加入 PATH"
    )


def _is_rinex_obs(payload: bytes) -> bool:
    """粗检是否为 RINEX 观测文件。"""
    head = payload[:8000].decode("ascii", errors="replace")
    return "RINEX VERSION / TYPE" in head and "OBSERVATION DATA" in head


def decompress_to_obs(source: Path, target: Path) -> None:
    """
    将远端下载的压缩/紧凑观测解压为最终 .yyo 文件。

    支持：.o / .o.gz / .d / .d.gz / .crx / .crx.gz / .rnx / .rnx.gz
    不支持单独的 Unix compress(.Z)（无对应 .gz 时会失败并提示）。
    """
    name = source.name.lower()
    payload = source.read_bytes()

    if name.endswith(".z") and not name.endswith(".gz"):
        raise RuntimeError(f"不支持 UNIX compress (.Z): {source.name}；请改用 .gz 源")

    if name.endswith(".gz"):
        payload = _gunzip_bytes(payload)
        name = name[:-3]

    # Hatanaka 紧凑格式
    if name.endswith(".crx") or re.search(r"\.\d{2}d$", name):
        payload = _hatanaka_to_rinex(payload)
    elif name.endswith(".rnx") or re.search(r"\.\d{2}o$", name):
        pass
    else:
        # 无扩展名时若已是 RINEX 则直接用
        if not _is_rinex_obs(payload):
            raise RuntimeError(f"无法识别的观测封装: {source.name}")

    if not _is_rinex_obs(payload):
        raise RuntimeError(f"解压结果不是 RINEX 观测: {source.name}")

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_bytes(payload)
    temporary.replace(target)


def main(cfg: Mapping[str, Any] | None = None) -> int:
    """
    按 cfg 批量下载测站日观测并解压为短文件名。

    参数:
        cfg: 配置字典；None 时读取模块顶部 CFG。
    """
    try:
        options = resolve_cfg(cfg)
    except (TypeError, ValueError) as error:
        print(f"失败: {error}", file=sys.stderr)
        return 1

    logger = setup_logger(options["log_path"])
    days = list(daterange(options["start"], options["end"]))
    stations: tuple[str, ...] = options["stations"]
    print(
        f"=== 测站观测下载 [{options['start']} ~ {options['end']}] "
        f"{len(days)} 天 × {len(stations)} 站 ==="
    )
    print(f"=== 输出: {options['output_root']} ===\n")
    logger.info(
        "开始: %s ~ %s, stations=%d, days=%d",
        options["start"],
        options["end"],
        len(stations),
        len(days),
    )

    ftp: FTP | None = None
    ok_cnt = 0
    skip_cnt = 0
    fail_cnt = 0
    try:
        ftp = connect(options["host"])
        print(f"已连接 FTP: {options['host']}\n")
        for day in days:
            dir_o = remote_obs_dir(options["ftp_base"], day, "o")
            dir_d = remote_obs_dir(options["ftp_base"], day, "d")
            names_o = _list_remote_names(ftp, dir_o)
            names_d = _list_remote_names(ftp, dir_d)
            print(
                f"[{day}] DOY={day.timetuple().tm_yday:03d}  "
                f"目录 {dir_o} ({len(names_o)}) / {dir_d} ({len(names_d)})"
            )
            for station in stations:
                target = output_path(options["output_root"], day, station)
                if target.exists() and target.stat().st_size > 0:
                    try:
                        if _is_rinex_obs(target.read_bytes()[:12000]):
                            print(f"  [跳过] {target.name}")
                            skip_cnt += 1
                            continue
                    except OSError:
                        pass

                selected = select_remote_file(station, day, names_o, names_d)
                if selected is None:
                    msg = f"缺失 {day.isoformat()} {station}: 无匹配远端文件"
                    print(f"  [缺失] {station}", file=sys.stderr)
                    logger.warning(msg)
                    fail_cnt += 1
                    continue

                kind, remote_name = selected
                remote_dir = dir_o if kind == "o" else dir_d
                remote_path = str(PurePosixPath(remote_dir) / remote_name)
                try:
                    with tempfile.TemporaryDirectory(prefix="sta_obs_") as tmp:
                        raw_path = Path(tmp) / remote_name
                        print(f"  [下载] {remote_path}")
                        download_file(ftp, remote_path, raw_path)
                        decompress_to_obs(raw_path, target)
                    print(f"  [生成] {target}")
                    logger.info("生成 %s <- %s", target, remote_path)
                    ok_cnt += 1
                except (OSError, RuntimeError) + all_errors as error:
                    msg = f"失败 {day.isoformat()} {station}: {error}"
                    print(f"  [错误] {station}: {error}", file=sys.stderr)
                    logger.error(msg)
                    fail_cnt += 1
                    if target.exists() and target.stat().st_size == 0:
                        target.unlink()
    except all_errors + (OSError, RuntimeError) as error:
        print(f"\n[错误] FTP 异常: {error}", file=sys.stderr)
        logger.error("FTP 异常: %s", error)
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

    summary = (
        f"完成: 新下载 {ok_cnt}，跳过 {skip_cnt}，失败/缺失 {fail_cnt}；"
        f"日志 {options['log_path']}"
    )
    print(f"\n=== {summary} ===")
    logger.info(summary)
    return 1 if fail_cnt and ok_cnt == 0 and skip_cnt == 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())

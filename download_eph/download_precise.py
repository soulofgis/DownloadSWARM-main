#!/usr/bin/env python3
"""从武大 IGS 镜像下载 WUM / WMC / CODE 精密星历及其产品并解压。"""

from __future__ import annotations

import copy
import gzip
import logging
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from ftplib import FTP, all_errors
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Literal, Mapping, Sequence


# ---------------------------------------------------------------------------
# 使用时直接改这个字典，然后运行: python download_eph/download_precise.py
# ---------------------------------------------------------------------------
CFG: dict[str, Any] = {
    "host": "igs.gnsswhu.cn",
    # WUM / WMC 均在 phasebias；CODE 在 gps/products
    "wum_root": "pub/whu/phasebias",
    "products_root": "pub/gps/products",
    # 输出：data/eph/{中心}/{时效}/{YYYYDOY}/
    "output_root": "data/eph",
    "log_path": "data/eph/download_eph.log",
    "start": "2025-06-24",  # UTC，含首日；须 YYYY-MM-DD
    "end": "2025-06-25",  # UTC，含末日
    # 分析中心：WUM（无 FIN）/ WMC（仅 FIN、RAP）/ CODE，可多选
    "centers": ["WUM", "WMC", "CODE"],
    # 产品时效；WUM 勿用 FIN，WMC 仅 FIN/RAP
    "sol_type": "RAP",
    # 内容类型：ALL 或 ["osb","clk","sp3","erp","att"] 子集
    "contents": "ALL",
}


Center = Literal["WUM", "WMC", "CODE"]
ContentKind = Literal["osb", "clk", "sp3", "erp", "att"]

DEFAULT_CENTERS: tuple[Center, ...] = ("WUM", "WMC", "CODE")
DEFAULT_CONTENTS: tuple[ContentKind, ...] = ("osb", "clk", "sp3", "erp", "att")
VALID_CENTERS: frozenset[str] = frozenset(DEFAULT_CENTERS)
VALID_CONTENTS: frozenset[str] = frozenset(DEFAULT_CONTENTS)
VALID_SOL_TYPES: frozenset[str] = frozenset(
    {"FIN", "RAP", "ULT", "NRT", "RTS", "PRD", "SNX"}
)
# 各中心支持的时效；未列出的中心表示支持全部 VALID_SOL_TYPES
CENTER_ALLOWED_SOL: dict[str, frozenset[str]] = {
    "WUM": frozenset(VALID_SOL_TYPES - {"FIN"}),  # WUM 无 FIN
    "WMC": frozenset({"FIN", "RAP"}),  # 组合产品仅 FIN / RAP
}

# CODE 长文件名新规范起点（含当日）；更早数据命名不同，本脚本不支持
LONG_NAME_EPOCH = date(2022, 11, 27)
GPS_EPOCH = date(1980, 1, 6)

# 走 phasebias 年目录的中心（WUM / WMC）
PHASEBIAS_CENTERS: frozenset[str] = frozenset({"WUM", "WMC"})

# 内容类型 -> 文件名中的 CNT.FMT
CONTENT_MARKERS: dict[ContentKind, tuple[str, str]] = {
    "osb": ("OSB", "BIA"),
    "clk": ("CLK", "CLK"),
    "sp3": ("ORB", "SP3"),
    "erp": ("ERP", "ERP"),
    "att": ("ATT", "OBX"),
}

# 中心在文件名前缀中的 AC 代码（CODE 产品实际为 COD）
CENTER_AC_PREFIX: dict[Center, str] = {
    "WUM": "WUM",
    "WMC": "WMC",
    "CODE": "COD",
}

# 采样间隔优先级（数值越小越优先）；未列出的排在后面
_SAMPLE_RANK: dict[ContentKind, dict[str, int]] = {
    "sp3": {"05M": 0, "15M": 1},
    "clk": {"30S": 0, "05S": 1, "05M": 2},
    "att": {"30S": 0},
    "erp": {"01D": 0, "12H": 1},
    "osb": {"01D": 0, "05M": 1},
}

# IGS 长文件名：AAAVPPPTTT_YYYYDDDHHMM_LEN_SMP_CNT.FMT[.gz]
_LONG_NAME_RE = re.compile(
    r"^(?P<ac>[A-Z]{3})(?P<ver>\d)(?P<project>[A-Z]{3})(?P<sol>[A-Z]{3})"
    r"_(?P<yyyyddd>\d{7})(?P<hhmm>\d{4})"
    r"_(?P<length>\d{2}[A-Z])_(?P<sample>\d{2}[A-Z])"
    r"_(?P<content>[A-Z]{3})\.(?P<fmt>[A-Z0-9]+)(?:\.(?P<comp>gz|GZ))?$"
)




@dataclass(frozen=True)
class RemoteProduct:
    """待下载的远端精密产品及其本地目标。"""

    remote_path: str
    center: Center
    day: date
    content: ContentKind
    remote_name: str


def gps_week_dow(day: date) -> tuple[int, int]:
    """
    计算 GPS 周与周内日。

    参数:
        day: UTC 日历日。

    返回:
        (gps_week, day_of_week)，周日为 0。
    """
    delta = (day - GPS_EPOCH).days
    if delta < 0:
        raise ValueError(f"日期早于 GPS 历元: {day.isoformat()}")
    return divmod(delta, 7)


def year_doy_tag(day: date) -> str:
    """返回 IGS 长文件名中的 YYYYDDD 标记。"""
    return f"{day.year}{day.timetuple().tm_yday:03d}"


def daterange(start: date, end: date) -> Iterator[date]:
    """返回包含首尾日期的逐日序列。"""
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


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


def _normalise_contents(raw: Any) -> tuple[ContentKind, ...]:
    """将 contents 配置规范为内容类型元组。"""
    if raw is None or (isinstance(raw, str) and raw.strip().upper() == "ALL"):
        return DEFAULT_CONTENTS
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, Sequence):
        items = list(raw)
    else:
        raise TypeError("cfg['contents'] 应为 'ALL' 或内容类型序列")
    contents: list[ContentKind] = []
    for item in items:
        kind = str(item).strip().lower()
        if kind not in VALID_CONTENTS:
            raise ValueError(
                f"不支持的内容类型: {item}；可选 osb/clk/sp3/erp/att 或 ALL"
            )
        contents.append(kind)  # type: ignore[arg-type]
    if not contents:
        raise ValueError("cfg['contents'] 不能为空")
    return tuple(dict.fromkeys(contents))  # type: ignore[return-value]


def resolve_cfg(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """
    合并用户 cfg 与默认值，并规范类型。

    参数:
        cfg: 用户配置字典；为 None 时使用模块级 CFG。

    返回:
        解析后的配置字典。
    """
    resolved = copy.deepcopy(CFG if cfg is None else {**CFG, **dict(cfg)})
    centers = tuple(
        str(name).upper() for name in resolved.get("centers", DEFAULT_CENTERS)
    )
    if not centers:
        raise ValueError("cfg['centers'] 不能为空")
    for name in centers:
        if name not in VALID_CENTERS:
            raise ValueError(f"不支持的分析中心: {name}；可选 WUM/WMC/CODE")

    sol_type = str(resolved.get("sol_type", "RAP")).strip().upper()
    if sol_type not in VALID_SOL_TYPES:
        raise ValueError(
            f"不支持的产品时效: {sol_type}；"
            f"可选 {', '.join(sorted(VALID_SOL_TYPES))}"
        )
    for name in centers:
        allowed = CENTER_ALLOWED_SOL.get(name)
        if allowed is not None and sol_type not in allowed:
            raise ValueError(
                f"{name} 不支持时效 {sol_type}；"
                f"可选 {', '.join(sorted(allowed))}"
            )

    start = _parse_cfg_date(resolved["start"], "start")
    end = _parse_cfg_date(resolved["end"], "end")
    if end < start:
        raise ValueError("cfg['end'] 不能早于 cfg['start']")

    return {
        "host": str(resolved["host"]),
        "wum_root": str(resolved["wum_root"]).strip("/"),
        "products_root": str(resolved["products_root"]).strip("/"),
        "output_root": Path(resolved["output_root"]),
        "log_path": Path(resolved["log_path"]),
        "start": start,
        "end": end,
        "centers": centers,
        "sol_type": sol_type,
        "contents": _normalise_contents(resolved.get("contents", "ALL")),
    }


def setup_logger(log_path: Path) -> logging.Logger:
    """
    配置同时写文件与 stderr 的 logger。

    参数:
        log_path: 日志文件路径。

    返回:
        名为 download_eph 的 Logger。
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("download_eph")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    # 仅写入 UTF-8 日志文件；终端进度用 print，避免 Windows 控制台编码乱码
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    return logger


def connect(host: str) -> FTP:
    """
    建立匿名 FTP 会话（被动模式）。

    参数:
        host: FTP 主机名。

    返回:
        已登录的 FTP 客户端。
    """
    client = FTP(host, timeout=120)
    client.login()
    client.set_pasv(True)
    return client


def _list_remote_names(ftp: FTP, directory: str) -> list[str]:
    """列出远端目录下的文件名（仅 basename）。"""
    try:
        entries = ftp.nlst(directory)
    except all_errors as error:
        raise RuntimeError(f"无法列出 FTP 目录 {directory}: {error}") from error
    return [PurePosixPath(item).name for item in entries]


def _parse_long_name(name: str) -> dict[str, str] | None:
    """解析 IGS 长文件名；不符合则返回 None。"""
    match = _LONG_NAME_RE.match(name)
    if match is None:
        return None
    return match.groupdict()


def _content_kind_of(parsed: Mapping[str, str]) -> ContentKind | None:
    """由 CNT/FMT 映射到内部内容类型。"""
    marker = (parsed["content"], parsed["fmt"])
    for kind, expected in CONTENT_MARKERS.items():
        if marker == expected:
            return kind
    return None


def _rank_candidate(parsed: Mapping[str, str], content: ContentKind) -> tuple:
    """
    多候选时的排序键（越小越优先）。

    优先：会话时刻 0000、产品跨度 01D、更常用采样率。
    """
    sample_map = _SAMPLE_RANK.get(content, {})
    sample_rank = sample_map.get(parsed["sample"], 100)
    hhmm_rank = 0 if parsed["hhmm"] == "0000" else 1
    length_rank = 0 if parsed["length"] == "01D" else 1
    # CODE 的 OPS 优先；WUM 为 MGX，WMC 组合产品为 DEM
    project_rank = {"OPS": 0, "MGX": 1, "DEM": 2}.get(parsed["project"], 9)
    return (hhmm_rank, length_rank, sample_rank, project_rank, parsed["sample"])


def select_remote_file(
    names: Sequence[str],
    center: Center,
    day: date,
    sol_type: str,
    content: ContentKind,
) -> str | None:
    """
    从目录清单中选出唯一最优产品文件名。

    参数:
        names: 远端 basename 列表。
        center: 分析中心。
        day: 产品日（UTC）。
        sol_type: 时效标号，如 RAP。
        content: 内容类型。

    返回:
        选中的 basename；无匹配则 None。
    """
    ac = CENTER_AC_PREFIX[center]
    yyyyddd = year_doy_tag(day)
    cnt, fmt = CONTENT_MARKERS[content]
    candidates: list[tuple[tuple, str]] = []
    for name in names:
        parsed = _parse_long_name(name)
        if parsed is None:
            continue
        if parsed["ac"] != ac:
            continue
        if parsed["sol"] != sol_type:
            continue
        if parsed["yyyyddd"] != yyyyddd:
            continue
        if parsed["content"] != cnt or parsed["fmt"] != fmt:
            continue
        candidates.append((_rank_candidate(parsed, content), name))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    # 同一最优键若仍有多个，取字典序最小以保证稳定
    best_key = candidates[0][0]
    best_names = [name for key, name in candidates if key == best_key]
    return sorted(best_names)[0]


def _phasebias_subdir_for(content: ContentKind) -> str:
    """phasebias 下内容类型对应的子目录（WUM / WMC 共用）。"""
    if content == "osb":
        return "bias"
    if content == "clk":
        return "clock"
    return "orbit"


def local_output_path(
    output_root: Path,
    center: Center,
    sol_type: str,
    day: date,
    remote_name: str,
) -> Path:
    """
    生成本地解压后目标路径。

    目录约定: data/eph/{中心}/{时效}/{YYYYDOY}/{去压缩后缀的原名}
    """
    stem = remote_name
    if stem.lower().endswith(".gz"):
        stem = stem[:-3]
    return (
        output_root
        / center
        / sol_type
        / year_doy_tag(day)
        / stem
    )


def discover_products(
    ftp: FTP,
    wum_root: str,
    products_root: str,
    centers: Sequence[Center],
    start: date,
    end: date,
    sol_type: str,
    contents: Sequence[ContentKind],
    logger: logging.Logger,
) -> list[RemoteProduct]:
    """
    按日期与配置定位待下载精密产品。

    参数:
        ftp: 已登录 FTP。
        wum_root: WUM/WMC 所用 phasebias 根路径。
        products_root: CODE 产品根路径。
        centers / start / end / sol_type / contents: 检索范围。
        logger: 用于记录缺失项。

    返回:
        待下载产品列表（已存在本地的仍会列入，由下载阶段跳过）。
    """
    directory_cache: dict[str, list[str]] = {}
    found: list[RemoteProduct] = []

    for day in daterange(start, end):
        week, _dow = gps_week_dow(day)
        for center in centers:
            if center == "CODE" and day < LONG_NAME_EPOCH:
                msg = (
                    f"{day.isoformat()} {center}: 早于 {LONG_NAME_EPOCH.isoformat()}，"
                    "长文件名规范不适用，已跳过"
                )
                logger.warning(msg)
                print(msg, file=sys.stderr)
                continue

            for content in contents:
                if center in PHASEBIAS_CENTERS:
                    directory = str(
                        PurePosixPath(wum_root)
                        / f"{day.year}"
                        / _phasebias_subdir_for(content)
                    )
                else:
                    directory = str(PurePosixPath(products_root) / f"{week}")

                try:
                    names = directory_cache.setdefault(
                        directory, _list_remote_names(ftp, directory)
                    )
                except RuntimeError as error:
                    logger.error(str(error))
                    msg = (
                        f"缺失 {day.isoformat()} {center} {sol_type} {content}: "
                        f"无法访问目录 {directory}"
                    )
                    logger.warning(msg)
                    print(msg, file=sys.stderr)
                    continue

                remote_name = select_remote_file(
                    names, center, day, sol_type, content  # type: ignore[arg-type]
                )
                if remote_name is None:
                    msg = (
                        f"缺失 {day.isoformat()} {center} {sol_type} {content}: "
                        f"目录 {directory} 无匹配文件"
                    )
                    logger.warning(msg)
                    print(msg, file=sys.stderr)
                    continue
                remote_path = str(PurePosixPath(directory) / remote_name)
                found.append(
                    RemoteProduct(
                        remote_path=remote_path,
                        center=center,  # type: ignore[arg-type]
                        day=day,
                        content=content,
                        remote_name=remote_name,
                    )
                )
    return found


def download_file(ftp: FTP, remote_path: str, local_path: Path) -> None:
    """二进制下载一个文件，先写临时文件再替换。"""
    local_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = local_path.with_name(f".{local_path.name}.part")
    with temporary.open("wb") as handle:
        ftp.retrbinary(f"RETR {remote_path}", handle.write)
    temporary.replace(local_path)


def decompress_product(source: Path, target: Path) -> None:
    """
    解压 gzip 产品到目标路径；非 gzip 则原样复制。

    解压后不保留原始压缩包（由调用方使用临时目录保证）。
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    if source.suffix.lower() == ".gz" or source.name.lower().endswith(".gz"):
        with gzip.open(source, "rb") as src, temporary.open("wb") as dst:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
    else:
        temporary.write_bytes(source.read_bytes())
    temporary.replace(target)


def main(cfg: Mapping[str, Any] | None = None) -> int:
    """
    按 cfg 下载并解压精密星历产品。

    参数:
        cfg: 配置字典；为 None 时读取模块顶部的 CFG。
    """
    try:
        options = resolve_cfg(cfg)
    except (TypeError, ValueError) as error:
        print(f"失败: {error}", file=sys.stderr)
        return 1

    logger = setup_logger(options["log_path"])
    logger.info(
        "开始下载: %s ~ %s, centers=%s, sol_type=%s, contents=%s",
        options["start"],
        options["end"],
        ",".join(options["centers"]),
        options["sol_type"],
        ",".join(options["contents"]),
    )

    ftp: FTP | None = None
    products: list[RemoteProduct] = []
    downloaded = 0
    skipped = 0
    try:
        ftp = connect(options["host"])
        products = discover_products(
            ftp,
            options["wum_root"],
            options["products_root"],
            options["centers"],
            options["start"],
            options["end"],
            options["sol_type"],
            options["contents"],
            logger,
        )
        output_root: Path = options["output_root"]
        for product in products:
            target = local_output_path(
                output_root,
                product.center,
                options["sol_type"],
                product.day,
                product.remote_name,
            )
            if target.exists() and target.stat().st_size > 0:
                logger.info("跳过已存在文件: %s", target)
                print(f"跳过已存在文件: {target}")
                skipped += 1
                continue
            with tempfile.TemporaryDirectory(prefix="eph_dl_") as tmp_dir:
                raw_path = Path(tmp_dir) / product.remote_name
                logger.info("下载 %s", product.remote_path)
                print(f"下载 {product.remote_path}")
                download_file(ftp, product.remote_path, raw_path)
                decompress_product(raw_path, target)
            logger.info("生成 %s", target)
            print(f"生成 {target}")
            downloaded += 1
    except all_errors + (OSError, RuntimeError) as error:
        logger.error("失败: %s", error)
        print(f"失败: {error}", file=sys.stderr)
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

    logger.info(
        "完成: 匹配 %d 项，新下载 %d，跳过 %d；缺失项见日志 %s",
        len(products),
        downloaded,
        skipped,
        options["log_path"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

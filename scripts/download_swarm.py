#!/usr/bin/env python3
"""从 ESA Swarm FTP 下载 GNSS 观测与 POD 参考轨道并标准化命名。"""

from __future__ import annotations

import bz2
import copy
import getpass
import gzip
import lzma
import os
import re
import ssl
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from ftplib import FTP_TLS, all_errors
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Literal, Mapping, Sequence


ProductKind = Literal["obs", "pod"]
DEFAULT_SATELLITES = ("SWMA", "SWMB", "SWMC")
DEFAULT_PRODUCTS: tuple[ProductKind, ...] = ("obs",)
VALID_PRODUCTS: frozenset[str] = frozenset({"obs", "pod"})

# ---------------------------------------------------------------------------
# 使用时直接改这个字典，然后运行: python3 scripts/download_swarm.py
# ---------------------------------------------------------------------------
CFG: dict[str, Any] = {
    # ESA EO Sign-in；也可用环境变量 SWARM_FTP_USERNAME / SWARM_FTP_PASSWORD
    "username": "",
    "password": "",
    "host": "swarm-diss.eo.esa.int",
    "observation_root": "Level1b/Latest_baselines/GPSx_RO",
    "pod_root": "Level2daily/Latest_baselines/POD/RD",
    # 输出目录：None 时分别落到 output_root/obs 与 output_root/pod
    "obs_dirname": None,
    "sp3_dirname": None,
    "output_root": "data/swarm",
    "start": "2025-06-01",  # UTC，含首日
    "end": "2025-06-05",  # UTC，含末日
    "satellites": ["SWMA", "SWMB", "SWMC"],
    # 可选产品：仅观测 ["obs"]、仅 POD ["pod"]、或两者 ["obs", "pod"]
    "products": ["obs"],
    # 仅在已获授权且 ESA 证书链无法验证时设为 True
    "insecure_skip_verify": False,
}


class ProductFormatError(ValueError):
    """下载文件无法安全识别为目标产品格式。"""


@dataclass(frozen=True)
class RemoteProduct:
    """待下载的远端产品及其标准化目标。"""

    remote_path: str
    satellite: str
    day: date
    kind: ProductKind


def output_filename(kind: ProductKind, satellite: str, doy: int, year: int) -> str:
    """按 PPP 工作流约定生成最终观测或 POD 文件名。"""
    satellite = satellite.upper()
    if satellite not in DEFAULT_SATELLITES:
        raise ValueError(f"不支持的 Swarm 卫星: {satellite}")
    if kind == "obs":
        return f"{satellite.lower()}{doy:03d}0.{year % 100:02d}o"
    if kind == "pod":
        return f"{satellite}_{year}{doy:03d}_POD.sp3"
    raise ValueError(f"不支持的产品类型: {kind}")


def _optional_dirname(value: Any) -> Path | None:
    """
    将可选目录配置规范为 Path；None / 空字符串表示使用默认目录。

    参数:
        value: cfg 中的目录字段，可为 None、str 或 Path。

    返回:
        有效 Path，或 None（表示未指定）。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() == "none":
        return None
    return Path(text)


def resolve_output_dir(
    kind: ProductKind,
    output_root: Path,
    obs_dirname: Path | None,
    sp3_dirname: Path | None,
) -> Path:
    """
    解析观测或 POD 的最终输出目录。

    参数:
        kind: 产品类型 "obs" 或 "pod"。
        output_root: 默认输出根目录。
        obs_dirname: 观测自定义目录；为 None 时使用 output_root/obs。
        sp3_dirname: POD/SP3 自定义目录；为 None 时使用 output_root/pod。

    返回:
        目标输出目录 Path。
    """
    if kind == "obs":
        return obs_dirname if obs_dirname is not None else output_root / "obs"
    if kind == "pod":
        return sp3_dirname if sp3_dirname is not None else output_root / "pod"
    raise ValueError(f"不支持的产品类型: {kind}")


def _read_payload(path: Path, kind: ProductKind) -> bytes:
    """读取常见压缩或 ZIP 封装的目标文本产品内容。"""
    suffix = path.suffix.lower()
    if suffix == ".zip":
        wanted_suffix = ".rnx" if kind == "obs" else ".sp3"
        with zipfile.ZipFile(path) as archive:
            members = [
                name
                for name in archive.namelist()
                if name.lower().endswith(wanted_suffix)
            ]
            if len(members) != 1:
                raise ProductFormatError(
                    f"{path} 中应有且仅有一个 {wanted_suffix} 文件，实际为 {len(members)} 个"
                )
            return archive.read(members[0])
    if suffix == ".gz":
        with gzip.open(path, "rb") as handle:
            return handle.read()
    if suffix == ".bz2":
        with bz2.open(path, "rb") as handle:
            return handle.read()
    if suffix in {".xz", ".lzma"}:
        with lzma.open(path, "rb") as handle:
            return handle.read()
    if suffix == ".z":
        raise ProductFormatError("不支持 UNIX compress (.Z)；请先解压后重新运行")
    return path.read_bytes()


def _is_rinex_observation(payload: bytes) -> bool:
    header = payload[:200_000].decode("ascii", errors="replace")
    return (
        "RINEX VERSION / TYPE" in header
        and "OBSERVATION DATA" in header
        and "END OF HEADER" in header
    )


def _is_sp3(payload: bytes) -> bool:
    lines = payload[:200_000].decode("ascii", errors="replace").splitlines()
    return (
        bool(lines)
        and lines[0].startswith("#")
        and any(line.startswith("*") for line in lines)
    )


def normalise_product(source: Path, target: Path, kind: ProductKind) -> None:
    """解压并校验产品内容后原子写入目标文件，禁止仅改扩展名。"""
    payload = _read_payload(source, kind)
    valid = _is_rinex_observation(payload) if kind == "obs" else _is_sp3(payload)
    expected = "RINEX 观测" if kind == "obs" else "SP3 轨道"
    if not valid:
        raise ProductFormatError(f"{source} 不是可写入的 {expected} 文件")

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_bytes(payload)
    temporary.replace(target)


def daterange(start: date, end: date) -> Iterator[date]:
    """返回包含首尾日期的逐日序列。"""
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


REMOTE_SATELLITE_DIRECTORY = {"SWMA": "Sat_A", "SWMB": "Sat_B", "SWMC": "Sat_C"}


def _matches_daily_product(name: str, kind: ProductKind, day: date) -> bool:
    """按 ESA 产品名中的有效时间判断该文件所属 UTC 日。"""
    match = re.search(r"(?<!\d)(\d{8})T\d{6}_(\d{8})T\d{6}_", name)
    if match is None:
        return False
    start_day, end_day = match.groups()
    expected = day.strftime("%Y%m%d")
    return start_day == expected if kind == "obs" else end_day == expected


def _product_directory(root: str, satellite: str) -> str:
    try:
        return str(PurePosixPath(root) / REMOTE_SATELLITE_DIRECTORY[satellite])
    except KeyError as error:
        raise ValueError(f"不支持的 Swarm 卫星: {satellite}") from error


def _list_remote_files(
    ftp: FTP_TLS, directory: str
) -> list[tuple[str, dict[str, str]]]:
    """列出一个官方卫星产品目录，供多天筛选复用。"""
    try:
        return list(ftp.mlsd(directory))
    except all_errors as error:
        raise RuntimeError(f"无法列出 FTP 目录 {directory}: {error}") from error


def _daily_remote_file(
    entries: list[tuple[str, dict[str, str]]],
    directory: str,
    kind: ProductKind,
    day: date,
) -> str:
    """从已缓存的官方目录清单选择唯一覆盖指定日的产品文件。"""
    candidates = [
        name
        for name, facts in entries
        if facts.get("type") == "file" and _matches_daily_product(name, kind, day)
    ]
    if len(candidates) != 1:
        status = "缺失" if not candidates else f"找到 {len(candidates)} 个"
        raise RuntimeError(f"{directory} {day.isoformat()} {kind}: {status}")
    return str(PurePosixPath(directory) / candidates[0])


def discover_products(
    ftp: FTP_TLS,
    observation_root: str,
    pod_root: str,
    satellites: tuple[str, ...],
    start: date,
    end: date,
    products: Sequence[ProductKind] = DEFAULT_PRODUCTS,
) -> list[RemoteProduct]:
    """
    从 ESA 官方目录定位每星每天的唯一产品文件。

    参数:
        ftp: 已登录的 FTPS 客户端。
        observation_root: GNSS 观测产品根目录。
        pod_root: POD 产品根目录。
        satellites: 本地卫星代号，如 ("SWMA", "SWMB")。
        start / end: UTC 日期范围（含首尾）。
        products: 要检索的产品类型序列，仅 "obs" 和/或 "pod"。

    返回:
        待下载产品列表。
    """
    kind_roots: dict[ProductKind, str] = {"obs": observation_root, "pod": pod_root}
    found: list[RemoteProduct] = []
    directory_cache: dict[str, list[tuple[str, dict[str, str]]]] = {}
    for satellite in satellites:
        for kind in products:
            root = kind_roots[kind]
            directory = _product_directory(root, satellite)
            entries = directory_cache.setdefault(
                directory, _list_remote_files(ftp, directory)
            )
            for day in daterange(start, end):
                remote_path = _daily_remote_file(entries, directory, kind, day)
                found.append(RemoteProduct(remote_path, satellite, day, kind))
    return found


def download_file(ftp: FTP_TLS, remote_path: str, local_path: Path) -> None:
    """二进制下载一个文件并以临时文件避免不完整结果被误用。"""
    local_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = local_path.with_name(f".{local_path.name}.part")
    with temporary.open("wb") as handle:
        ftp.retrbinary(f"RETR {remote_path}", handle.write)
    temporary.replace(local_path)


def connect(
    username: str, password: str, host: str, verify_certificate: bool = True
) -> FTP_TLS:
    """建立 ESA 要求的显式 TLS、被动模式 FTP 会话。"""
    context = (
        ssl.create_default_context()
        if verify_certificate
        else ssl._create_unverified_context()
    )
    client = FTP_TLS(context=context)
    client.connect(host)
    client.login(username, password)
    client.prot_p()
    client.set_pasv(True)
    return client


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
        解析后的配置字典，含 date / Path / tuple 等运行时类型。
    """
    resolved = copy.deepcopy(CFG if cfg is None else {**CFG, **dict(cfg)})
    username = str(
        resolved.get("username") or os.environ.get("SWARM_FTP_USERNAME") or ""
    ).strip()
    password = str(
        resolved.get("password") or os.environ.get("SWARM_FTP_PASSWORD") or ""
    )
    satellites = tuple(
        str(name).upper() for name in resolved.get("satellites", DEFAULT_SATELLITES)
    )
    if not satellites:
        raise ValueError("cfg['satellites'] 不能为空")
    for name in satellites:
        if name not in DEFAULT_SATELLITES:
            raise ValueError(f"不支持的 Swarm 卫星: {name}")

    products = tuple(
        str(kind).lower() for kind in resolved.get("products", DEFAULT_PRODUCTS)
    )
    if not products:
        raise ValueError(
            "cfg['products'] 不能为空；请设为 ['obs']、['pod'] 或 ['obs', 'pod']"
        )
    for kind in products:
        if kind not in VALID_PRODUCTS:
            raise ValueError(f"不支持的产品类型: {kind}；仅支持 obs / pod")
    # 去重并保持 cfg 中的声明顺序
    products = tuple(dict.fromkeys(products))  # type: ignore[assignment]

    start = _parse_cfg_date(resolved["start"], "start")
    end = _parse_cfg_date(resolved["end"], "end")
    if end < start:
        raise ValueError("cfg['end'] 不能早于 cfg['start']")

    return {
        "username": username,
        "password": password,
        "host": str(resolved["host"]),
        "observation_root": str(resolved["observation_root"]),
        "pod_root": str(resolved["pod_root"]),
        "output_root": Path(resolved["output_root"]),
        "obs_dirname": _optional_dirname(resolved.get("obs_dirname")),
        "sp3_dirname": _optional_dirname(resolved.get("sp3_dirname")),
        "start": start,
        "end": end,
        "satellites": satellites,
        "products": products,
        "insecure_skip_verify": bool(resolved.get("insecure_skip_verify", False)),
    }


def main(cfg: Mapping[str, Any] | None = None) -> int:
    """
    按 cfg 字典下载并标准化 Swarm 产品。

    参数:
        cfg: 配置字典；为 None 时读取模块顶部的 CFG。
    """
    try:
        options = resolve_cfg(cfg)
    except (TypeError, ValueError) as error:
        print(f"失败: {error}", file=sys.stderr)
        return 1

    if not options["username"]:
        print(
            "失败: 请在 CFG['username'] 或环境变量 SWARM_FTP_USERNAME 中提供 ESA 账号",
            file=sys.stderr,
        )
        return 1

    password = options["password"] or getpass.getpass("ESA EO Sign-in password: ")
    ftp: FTP_TLS | None = None
    try:
        if options["insecure_skip_verify"]:
            print("警告：本次连接已按授权跳过 TLS 证书校验", file=sys.stderr)
        ftp = connect(
            options["username"],
            password,
            options["host"],
            verify_certificate=not options["insecure_skip_verify"],
        )
        products = discover_products(
            ftp,
            options["observation_root"],
            options["pod_root"],
            options["satellites"],
            options["start"],
            options["end"],
            options["products"],
        )
        output_root: Path = options["output_root"]
        for product in products:
            doy = product.day.timetuple().tm_yday
            output_dir = resolve_output_dir(
                product.kind,
                output_root,
                options["obs_dirname"],
                options["sp3_dirname"],
            )
            target = output_dir / output_filename(
                product.kind, product.satellite, doy, product.day.year
            )
            if target.exists():
                try:
                    normalise_product(target, target, product.kind)
                    print(f"跳过已验证文件: {target}")
                    continue
                except ProductFormatError:
                    target.unlink()
            # 下载到临时目录，标准化后自动删除原始压缩包
            with tempfile.TemporaryDirectory(prefix="swarm_dl_") as tmp_dir:
                raw_path = Path(tmp_dir) / PurePosixPath(product.remote_path).name
                print(f"下载 {product.remote_path}")
                download_file(ftp, product.remote_path, raw_path)
                normalise_product(raw_path, target, product.kind)
            print(f"生成 {target}")
    except all_errors + (OSError, ProductFormatError, RuntimeError) as error:
        print(f"失败: {error}", file=sys.stderr)
        return 1
    finally:
        if ftp is not None:
            try:
                ftp.quit()
            except all_errors:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

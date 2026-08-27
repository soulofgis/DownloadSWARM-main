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
import time
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from ftplib import FTP_TLS, Error as FtpError, all_errors, error_perm
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Literal, Mapping, Sequence


ProductKind = Literal["obs", "pod"]
DEFAULT_SATELLITES = ("SWMA", "SWMB", "SWMC")
DEFAULT_PRODUCTS: tuple[ProductKind, ...] = ("obs",)
VALID_PRODUCTS: frozenset[str] = frozenset({"obs", "pod"})
DEFAULT_FTP_TIMEOUT_S = 120.0
DEFAULT_DOWNLOAD_RETRIES = 5

# ---------------------------------------------------------------------------
# 使用时直接改这个字典，然后运行: python download_leo/download_swarm.py
# ---------------------------------------------------------------------------
CFG: dict[str, Any] = {
    # ESA EO Sign-in；也可用环境变量 SWARM_FTP_USERNAME / SWARM_FTP_PASSWORD
    "username": "",
    "password": "",
    "host": "swarm-diss.eo.esa.int",
    "observation_root": "Level1b/Latest_baselines/GPSx_RO",
    "pod_root": "Level2daily/Latest_baselines/POD/RD",
    "output_root": "data/swarm",
    "start": "2026-01-01",  # UTC，含首日）个位数也需要填到两位数：05-20，不是5-20
    "end": "2026-08-26",  # UTC，含末日
    "satellites": ["SWMA", "SWMB", "SWMC"],
    # 可选产品：仅观测 ["obs"]、仅 POD ["pod"]、或两者 ["obs", "pod"]
    "products": ["obs", "pod"],
    # 仅在已获授权且 ESA 证书链无法验证时设为 True
    "insecure_skip_verify": True,
    # 长批次下载时控制连接易被服务器断开；超时与重试可调
    "ftp_timeout_s": DEFAULT_FTP_TIMEOUT_S,
    "download_retries": DEFAULT_DOWNLOAD_RETRIES,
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


def _swarm_file_version(name: str) -> int:
    """
    解析 Swarm 文件名末尾 File_Version。

    对应 ESA 约定：末尾四位中前两位为 Product Baseline，后两位为 File Counter；
    数值越大表示越新。解析失败时返回 -1。
    """
    match = re.search(r"_(\d{4})(?:\.[A-Za-z0-9]+)?$", PurePosixPath(name).name)
    if match is None:
        return -1
    return int(match.group(1))


def _candidate_rank(name: str) -> tuple[int, int, str]:
    """同日多文件排序键：优先更高 File_Version，其次优先可下载压缩包。"""
    suffix = PurePosixPath(name).suffix.lower()
    archive_priority = 1 if suffix in {".zip", ".gz", ".bz2", ".xz", ".lzma"} else 0
    return (_swarm_file_version(name), archive_priority, name)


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
) -> str | None:
    """
    从已缓存的官方目录清单选择覆盖指定日的产品文件。

    同日若存在多个 File_Version（如 _0201 与 _0202），取版本号最大者。
    当日无匹配文件时返回 None（近实时延迟或断档属常见情况）。
    """
    candidates = [
        name
        for name, facts in entries
        if facts.get("type") == "file" and _matches_daily_product(name, kind, day)
    ]
    if not candidates:
        return None
    # Latest_baselines 偶发保留同日多计数版本，按 File_Version 取最新
    chosen = max(candidates, key=_candidate_rank)
    return str(PurePosixPath(directory) / chosen)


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
    从 ESA 官方目录定位每星每天的产品文件（同日多版本时取最新 File_Version）。

    参数:
        ftp: 已登录的 FTPS 客户端。
        observation_root: GNSS 观测产品根目录。
        pod_root: POD 产品根目录。
        satellites: 本地卫星代号，如 ("SWMA", "SWMB")。
        start / end: UTC 日期范围（含首尾）。
        products: 要检索的产品类型序列，仅 "obs" 和/或 "pod"。

    返回:
        待下载产品列表；远端尚未发布的日期会跳过并打印警告。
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
                if remote_path is None:
                    print(
                        f"跳过缺失: {directory} {day.isoformat()} {kind}",
                        file=sys.stderr,
                    )
                    continue
                found.append(RemoteProduct(remote_path, satellite, day, kind))
    return found


def download_file(ftp: FTP_TLS, remote_path: str, local_path: Path) -> None:
    """二进制下载一个文件并以临时文件避免不完整结果被误用。"""
    local_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = local_path.with_name(f".{local_path.name}.part")
    try:
        with temporary.open("wb") as handle:
            ftp.retrbinary(f"RETR {remote_path}", handle.write)
        temporary.replace(local_path)
    except Exception:
        if temporary.exists():
            temporary.unlink(missing_ok=True)
        raise


def connect(
    username: str,
    password: str,
    host: str,
    verify_certificate: bool = True,
    timeout: float = DEFAULT_FTP_TIMEOUT_S,
) -> FTP_TLS:
    """建立 ESA 要求的显式 TLS、被动模式 FTP 会话。"""
    context = (
        ssl.create_default_context()
        if verify_certificate
        else ssl._create_unverified_context()
    )
    client = FTP_TLS(context=context, timeout=timeout)
    client.connect(host, timeout=timeout)
    client.login(username, password)
    client.prot_p()
    client.set_pasv(True)
    return client


def _format_error(error: BaseException) -> str:
    """格式化异常，避免 EOFError 等空消息导致日志只剩「失败:」。"""
    text = str(error).strip()
    name = type(error).__name__
    return f"{name}: {text}" if text else name


def _is_transient_transfer_error(error: BaseException) -> bool:
    """判断是否为可重连重试的瞬时网络/会话错误。"""
    if isinstance(error, error_perm):
        return False
    if isinstance(
        error,
        (
            EOFError,
            TimeoutError,
            ConnectionError,
            BrokenPipeError,
            ssl.SSLError,
            zipfile.BadZipFile,
        ),
    ):
        return True
    if isinstance(error, OSError):
        return True
    # ftplib 在控制连接断开时常抛出空消息的 Error
    if isinstance(error, FtpError) and not str(error).strip():
        return True
    return False


def _close_ftp_quietly(ftp: FTP_TLS | None) -> None:
    """尽量关闭 FTP，忽略断开时的二次异常。"""
    if ftp is None:
        return
    try:
        ftp.quit()
    except Exception:
        try:
            ftp.close()
        except Exception:
            pass


def _download_product_with_retry(
    ftp: FTP_TLS,
    *,
    username: str,
    password: str,
    host: str,
    verify_certificate: bool,
    timeout: float,
    retries: int,
    remote_path: str,
    target: Path,
    kind: ProductKind,
) -> FTP_TLS:
    """
    下载并标准化单个产品；会话断开时重连重试。

    返回:
        当前可用的 FTP_TLS（可能已换新连接）。
    """
    last_error: BaseException | None = None
    for attempt in range(1, retries + 1):
        try:
            # 长批次中定期探活，尽早发现已死的控制连接
            try:
                ftp.voidcmd("NOOP")
            except all_errors + (OSError, EOFError):
                raise EOFError("FTP 控制连接已断开")
            with tempfile.TemporaryDirectory(prefix="swarm_dl_") as tmp_dir:
                raw_path = Path(tmp_dir) / PurePosixPath(remote_path).name
                print(f"下载 {remote_path}")
                download_file(ftp, remote_path, raw_path)
                normalise_product(raw_path, target, kind)
            return ftp
        except ProductFormatError:
            raise
        except all_errors + (OSError, zipfile.BadZipFile) as error:
            last_error = error
            if not _is_transient_transfer_error(error) or attempt >= retries:
                break
            print(
                f"警告：传输中断（{_format_error(error)}），"
                f"第 {attempt}/{retries} 次后重连重试…",
                file=sys.stderr,
            )
            _close_ftp_quietly(ftp)
            time.sleep(min(2 * attempt, 10))
            ftp = connect(
                username,
                password,
                host,
                verify_certificate=verify_certificate,
                timeout=timeout,
            )
    assert last_error is not None
    raise RuntimeError(
        f"{remote_path} 多次重试仍失败（{_format_error(last_error)}）"
    ) from last_error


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
        "start": start,
        "end": end,
        "satellites": satellites,
        "products": products,
        "insecure_skip_verify": bool(resolved.get("insecure_skip_verify", False)),
        "ftp_timeout_s": float(
            resolved.get("ftp_timeout_s", DEFAULT_FTP_TIMEOUT_S)
        ),
        "download_retries": max(
            1, int(resolved.get("download_retries", DEFAULT_DOWNLOAD_RETRIES))
        ),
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
        verify_certificate = not options["insecure_skip_verify"]
        ftp = connect(
            options["username"],
            password,
            options["host"],
            verify_certificate=verify_certificate,
            timeout=options["ftp_timeout_s"],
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
        if not products:
            print(
                "失败: 指定日期范围内未找到任何可下载产品"
                f"（{options['start'].isoformat()} ~ {options['end'].isoformat()}）",
                file=sys.stderr,
            )
            return 1
        output_root: Path = options["output_root"]
        for product in products:
            doy = product.day.timetuple().tm_yday
            output_dir = output_root / ("obs" if product.kind == "obs" else "pod")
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
            ftp = _download_product_with_retry(
                ftp,
                username=options["username"],
                password=password,
                host=options["host"],
                verify_certificate=verify_certificate,
                timeout=options["ftp_timeout_s"],
                retries=options["download_retries"],
                remote_path=product.remote_path,
                target=target,
                kind=product.kind,
            )
            print(f"生成 {target}")
    except all_errors + (OSError, ProductFormatError, RuntimeError) as error:
        print(f"失败: {_format_error(error)}", file=sys.stderr)
        return 1
    finally:
        _close_ftp_quietly(ftp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

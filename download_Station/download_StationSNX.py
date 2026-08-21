#!/usr/bin/env python3
"""从武大 IGS 镜像下载指定 GPS 周的 IGS 周解 SINEX 站坐标并解压。"""

from __future__ import annotations

import copy
import gzip
import re
import sys
import tempfile
from ftplib import FTP, all_errors, error_perm
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence


# ---------------------------------------------------------------------------
# 使用时直接改这个字典，然后运行: python download_Station/download_StationSNX.py
# ---------------------------------------------------------------------------
CFG: dict[str, Any] = {
    "host": "igs.gnsswhu.cn",
    "products_root": "pub/gps/products",
    # 输出：data/station_snx/{GPS周}/
    "output_root": "data/station_snx",
    # 要下载的 GPS 周（周解 SINEX：igs21P{week}.snx）
    "gps_weeks": [2168, 2169],
    # 远端/本地基名模板；{week} 为 GPS 周
    "filename_template": "igs21P{week}.snx",
    # 也可直接给出完整基名列表（含 .snx）；非空时优先生效
    # "files": ["igs21P2168.snx", "igs21P2169.snx"],
}


_WEEK_IN_NAME_RE = re.compile(
    r"^(?P<prefix>igs\d{2}[Pp])(?P<week>\d{4})(?P<suffix>.*)\.snx$",
    re.IGNORECASE,
)


def resolve_cfg(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """
    合并用户 cfg 与默认值，并规范类型。

    参数:
        cfg: 用户配置；None 时使用模块 CFG。

    返回:
        含 files: list[tuple[week, basename]] 的配置字典。
    """
    resolved = copy.deepcopy(CFG if cfg is None else {**CFG, **dict(cfg)})
    template = str(resolved.get("filename_template", "igs21P{week}.snx"))
    if "{week}" not in template:
        raise ValueError("cfg['filename_template'] 须包含 {week}")

    files_cfg = resolved.get("files")
    targets: list[tuple[int, str]] = []
    if files_cfg:
        for item in files_cfg:
            name = str(item).strip()
            if name.lower().endswith(".z") or name.lower().endswith(".gz"):
                name = Path(name).stem  # 去掉一层压缩后缀
            if not name.lower().endswith(".snx"):
                name = f"{name}.snx"
            match = _WEEK_IN_NAME_RE.match(name)
            if match is None:
                raise ValueError(f"无法从文件名解析 GPS 周: {item}")
            targets.append((int(match.group("week")), name))
    else:
        weeks = resolved.get("gps_weeks", [])
        if not weeks:
            raise ValueError("cfg['gps_weeks'] 或 cfg['files'] 不能都为空")
        for week in weeks:
            week_i = int(week)
            if week_i < 0:
                raise ValueError(f"非法 GPS 周: {week}")
            targets.append((week_i, template.format(week=week_i)))

    if not targets:
        raise ValueError("没有可下载的 SINEX 目标")

    # 去重并保持顺序
    unique: list[tuple[int, str]] = []
    seen: set[str] = set()
    for week, name in targets:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append((week, name))

    return {
        "host": str(resolved["host"]),
        "products_root": str(resolved["products_root"]).strip("/"),
        "output_root": Path(resolved["output_root"]),
        "targets": unique,
    }


def connect(host: str) -> FTP:
    """建立匿名 FTP 被动会话。"""
    client = FTP(host, timeout=120)
    client.login()
    client.set_pasv(True)
    return client


def remote_week_dir(products_root: str, week: int) -> str:
    """构造 GPS 周产品目录。"""
    return str(PurePosixPath(products_root) / f"{week}")


def _list_remote_names(ftp: FTP, directory: str) -> list[str]:
    """列出远端目录 basename。"""
    try:
        return [PurePosixPath(item).name for item in ftp.nlst(directory)]
    except error_perm as error:
        raise RuntimeError(f"无法访问目录 {directory}: {error}") from error
    except all_errors as error:
        raise RuntimeError(f"无法列出 FTP 目录 {directory}: {error}") from error


def select_remote_archive(names: Sequence[str], basename: str) -> str | None:
    """
    在周目录中选择 SINEX 压缩包。

    优先顺序：{name}.gz > {name}.Z > {name}
    """
    lower_map = {n.lower(): n for n in names}
    for suffix in (".gz", ".z", ".Z", ""):
        key = f"{basename}{suffix}".lower()
        if key in lower_map:
            return lower_map[key]
    # 大小写不敏感再扫一遍 basename
    base_l = basename.lower()
    for name in names:
        stem = name
        low = name.lower()
        if low.endswith(".gz"):
            stem = name[:-3]
        elif low.endswith(".z"):
            stem = name[:-2]
        if stem.lower() == base_l:
            return name
    return None


def download_file(ftp: FTP, remote_path: str, local_path: Path) -> None:
    """二进制下载，先写临时文件再替换。"""
    local_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = local_path.with_name(f".{local_path.name}.part")
    with temporary.open("wb") as handle:
        ftp.retrbinary(f"RETR {remote_path}", handle.write)
    temporary.replace(local_path)


def _decompress_unix_z(payload: bytes) -> bytes:
    """解压 UNIX compress (.Z)。"""
    try:
        from unlzw3 import unlzw  # type: ignore
    except ImportError as error:
        raise RuntimeError(
            "需要解压 .Z：请执行 pip install unlzw3"
        ) from error
    return bytes(unlzw(payload))


def decompress_snx(source: Path, target: Path) -> None:
    """
    解压 SINEX 到目标路径，不保留压缩包。

    支持：.snx / .snx.gz / .snx.Z
    """
    name = source.name
    payload = source.read_bytes()
    lower = name.lower()
    if lower.endswith(".gz"):
        payload = gzip.decompress(payload)
    elif lower.endswith(".z"):
        payload = _decompress_unix_z(payload)

    text_head = payload[:200].decode("ascii", errors="replace")
    if not text_head.lstrip().startswith("%"):
        # SINEX 通常以 %=SNX 开头
        if "SNX" not in text_head.upper() and "FILE/REFERENCE" not in text_head.upper():
            raise RuntimeError(f"解压结果不像 SINEX: {source.name}")

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_bytes(payload)
    temporary.replace(target)


def output_path(output_root: Path, week: int, basename: str) -> Path:
    """本地路径：data/station_snx/{week}/{basename}。"""
    return output_root / f"{week}" / basename


def main(cfg: Mapping[str, Any] | None = None) -> int:
    """
    按 cfg 下载并解压周解 SINEX。

    参数:
        cfg: 配置字典；None 时读取模块顶部 CFG。
    """
    try:
        options = resolve_cfg(cfg)
    except (TypeError, ValueError) as error:
        print(f"失败: {error}", file=sys.stderr)
        return 1

    targets: list[tuple[int, str]] = options["targets"]
    print(f"=== IGS SINEX 下载，共 {len(targets)} 个文件 ===")
    print(f"=== 输出: {options['output_root']} ===\n")

    ftp: FTP | None = None
    ok_cnt = 0
    skip_cnt = 0
    fail_cnt = 0
    dir_cache: dict[int, list[str]] = {}
    try:
        ftp = connect(options["host"])
        print(f"已连接 FTP: {options['host']}\n")
        for week, basename in targets:
            target = output_path(options["output_root"], week, basename)
            if target.exists() and target.stat().st_size > 0:
                print(f"[跳过] {target}")
                skip_cnt += 1
                continue

            directory = remote_week_dir(options["products_root"], week)
            try:
                names = dir_cache.setdefault(week, _list_remote_names(ftp, directory))
            except RuntimeError as error:
                print(f"[错误] {basename}: {error}", file=sys.stderr)
                fail_cnt += 1
                continue

            remote_name = select_remote_archive(names, basename)
            if remote_name is None:
                print(f"[缺失] {directory}/{basename}[.gz|.Z]", file=sys.stderr)
                fail_cnt += 1
                continue

            remote_path = str(PurePosixPath(directory) / remote_name)
            try:
                with tempfile.TemporaryDirectory(prefix="snx_dl_") as tmp:
                    raw_path = Path(tmp) / remote_name
                    print(f"[下载] {remote_path}")
                    download_file(ftp, remote_path, raw_path)
                    decompress_snx(raw_path, target)
                print(f"[生成] {target}")
                ok_cnt += 1
            except (OSError, RuntimeError) + all_errors as error:
                print(f"[错误] {basename}: {error}", file=sys.stderr)
                fail_cnt += 1
                if target.exists() and target.stat().st_size == 0:
                    target.unlink()
    except all_errors + (OSError, RuntimeError) as error:
        print(f"\n[错误] FTP 异常: {error}", file=sys.stderr)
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

    print(f"\n=== 完成: 新下载 {ok_cnt}，跳过 {skip_cnt}，失败/缺失 {fail_cnt} ===")
    return 1 if fail_cnt and ok_cnt == 0 and skip_cnt == 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())

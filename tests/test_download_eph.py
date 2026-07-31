"""精密星历下载脚本的单元测试。"""

from __future__ import annotations

import gzip
import tempfile
import unittest
from datetime import date
from pathlib import Path

from download_eph.download_precise import (
    decompress_product,
    gps_week_dow,
    local_output_path,
    resolve_cfg,
    select_remote_file,
    year_doy_tag,
)


class GpsTimeTest(unittest.TestCase):
    def test_gps_week_for_doc_example(self) -> None:
        # 文档示例：2026-06-24 -> GPS 周 2424，年积日 175
        week, dow = gps_week_dow(date(2026, 6, 24))
        self.assertEqual(week, 2424)
        self.assertEqual(year_doy_tag(date(2026, 6, 24)), "2026175")
        self.assertEqual(dow, 3)

    def test_long_name_epoch_week(self) -> None:
        week, _ = gps_week_dow(date(2022, 11, 27))
        self.assertEqual(week, 2238)


class ResolveCfgTest(unittest.TestCase):
    def test_contents_all_expands(self) -> None:
        options = resolve_cfg(
            {
                "start": "2025-06-24",
                "end": "2025-06-24",
                "contents": "ALL",
                "centers": ["WUM"],
                "sol_type": "RAP",
            }
        )
        self.assertEqual(options["contents"], ("osb", "clk", "sp3", "erp", "att"))
        self.assertEqual(options["sol_type"], "RAP")

    def test_rejects_bad_date_format(self) -> None:
        with self.assertRaises(ValueError):
            resolve_cfg({"start": "2025-6-24", "end": "2025-06-24"})

    def test_rejects_wum_fin(self) -> None:
        with self.assertRaisesRegex(ValueError, "WUM 不支持时效 FIN"):
            resolve_cfg(
                {
                    "start": "2025-06-24",
                    "end": "2025-06-24",
                    "centers": ["WUM"],
                    "sol_type": "FIN",
                }
            )

    def test_rejects_wmc_ult(self) -> None:
        with self.assertRaisesRegex(ValueError, "WMC 不支持时效 ULT"):
            resolve_cfg(
                {
                    "start": "2025-06-24",
                    "end": "2025-06-24",
                    "centers": ["WMC"],
                    "sol_type": "ULT",
                }
            )

    def test_rejects_igs_center(self) -> None:
        with self.assertRaisesRegex(ValueError, "不支持的分析中心: IGS"):
            resolve_cfg(
                {
                    "start": "2025-06-24",
                    "end": "2025-06-24",
                    "centers": ["IGS"],
                    "sol_type": "RAP",
                }
            )


class SelectRemoteFileTest(unittest.TestCase):
    def test_prefers_30s_clock_and_0000_session(self) -> None:
        names = [
            "COD0OPSRAP_20251750600_01D_30S_CLK.CLK.gz",
            "COD0OPSRAP_20251750000_01D_05M_CLK.CLK.gz",
            "COD0OPSRAP_20251750000_01D_30S_CLK.CLK.gz",
            "COD0OPSRAP_20251750000_01D_01D_SUM.SUM.gz",
        ]
        chosen = select_remote_file(names, "CODE", date(2025, 6, 24), "RAP", "clk")
        self.assertEqual(chosen, "COD0OPSRAP_20251750000_01D_30S_CLK.CLK.gz")

    def test_wum_osb_match(self) -> None:
        names = [
            "WUM0MGXRAP_20251750000_01D_01D_OSB.BIA.gz",
            "WMC0DEMRAP_20251750000_01D_01D_OSB.BIA.gz",
        ]
        chosen = select_remote_file(names, "WUM", date(2025, 6, 24), "RAP", "osb")
        self.assertEqual(chosen, "WUM0MGXRAP_20251750000_01D_01D_OSB.BIA.gz")

    def test_wmc_fin_match(self) -> None:
        names = [
            "WUM0MGXRAP_20251750000_01D_05M_ORB.SP3.gz",
            "WMC0DEMFIN_20251750000_01D_05M_ORB.SP3.gz",
            "WMC0DEMRAP_20251750000_01D_05M_ORB.SP3.gz",
        ]
        chosen = select_remote_file(names, "WMC", date(2025, 6, 24), "FIN", "sp3")
        self.assertEqual(chosen, "WMC0DEMFIN_20251750000_01D_05M_ORB.SP3.gz")

    def test_missing_returns_none(self) -> None:
        chosen = select_remote_file(
            ["COD0OPSRAP_20251750000_01D_15M_ORB.SP3.gz"],
            "CODE",
            date(2025, 6, 24),
            "RAP",
            "osb",
        )
        self.assertIsNone(chosen)


class LocalPathAndDecompressTest(unittest.TestCase):
    def test_local_output_path_layout(self) -> None:
        path = local_output_path(
            Path("data/eph"),
            "WUM",
            "RAP",
            date(2025, 6, 24),
            "WUM0MGXRAP_20251750000_01D_05M_ORB.SP3.gz",
        )
        self.assertEqual(
            path,
            Path("data/eph/WUM/RAP/2025175/WUM0MGXRAP_20251750000_01D_05M_ORB.SP3"),
        )

    def test_decompress_gzip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "a.SP3.gz"
            target = Path(directory) / "a.SP3"
            payload = b"#cP test orbit\n"
            with gzip.open(raw, "wb") as handle:
                handle.write(payload)
            decompress_product(raw, target)
            self.assertEqual(target.read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()

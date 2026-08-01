"""GNV1B -> SP3-d 转换的单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tools.GNV2SP3 import (
    _datetime_to_mjd_fraction,
    _normalise_sat_id,
    _write_sp3d,
    gnv1b2sp3,
    resolve_sat_id,
)


class SatIdTest(unittest.TestCase):
    def test_gracefo_ids(self) -> None:
        self.assertEqual(_normalise_sat_id("333"), "333")
        self.assertEqual(resolve_sat_id("GRCC"), "333")
        self.assertEqual(resolve_sat_id("GRCD"), "334")


class Sp3dHeaderTest(unittest.TestCase):
    def test_header_uses_sp3d_and_fractional_day(self) -> None:
        dt0 = datetime(2025, 5, 10, 0, 0, 0)
        dt1 = datetime(2025, 5, 10, 0, 0, 5)
        records = [
            (dt0, 6.5e6, 1.0e6, 2.0e6, 100.0, -200.0, 50.0),
            (dt1, 6.5e6, 1.0e6, 2.0e6, 100.0, -200.0, 50.0),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sp3"
            _write_sp3d(
                records,
                path,
                sat_id="333",
                write_velocity=True,
                agency="WHU",
                coord_frame="ITRF",
            )
            lines = path.read_text(encoding="ascii").splitlines()

        self.assertTrue(lines[0].startswith("#dV2025  5 10"))
        self.assertIn("ORBIT", lines[0])
        self.assertTrue(lines[1].startswith("## "))
        # MJD 小数天而非秒：0 时应接近 0
        mjd, frac = _datetime_to_mjd_fraction(dt0)
        self.assertEqual(mjd, 60805)
        self.assertAlmostEqual(frac, 0.0, places=12)
        self.assertTrue(any(line.startswith("+  ") for line in lines[:8]))
        self.assertGreaterEqual(sum(1 for line in lines if line.startswith("/*")), 4)
        self.assertTrue(any(line.startswith("%c L") for line in lines))
        self.assertTrue(any(line.startswith("P333") for line in lines))
        self.assertTrue(any(line.startswith("V333") for line in lines))
        self.assertEqual(lines[-1], "EOF")

    def test_gnv_sample_roundtrip(self) -> None:
        sample = """# End of YAML header
0.0 C E 6500000.0 1000000.0 2000000.0 0.1 0.1 0.1 100.0 -200.0 50.0 0 0 0
5.0 GRACEFO C E 6500001.0 1000001.0 2000001.0 0.1 0.1 0.1 101.0 -201.0 51.0 0 0 0
10.0 C I 1.0 2.0 3.0 0.1 0.1 0.1 1.0 2.0 3.0 0 0 0
"""
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / "GNV1B.txt"
            dst = Path(directory) / "out.sp3"
            src.write_text(sample, encoding="ascii")
            n = gnv1b2sp3(src, dst, sat_id="333", interval=5)
            self.assertEqual(n, 2)
            text = dst.read_text(encoding="ascii")
            self.assertIn("#dV", text)
            self.assertIn("P333", text)


if __name__ == "__main__":
    unittest.main()

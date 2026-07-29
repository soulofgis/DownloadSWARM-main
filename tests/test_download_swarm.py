"""Swarm 下载与格式标准化的回归测试。"""

from __future__ import annotations

import gzip
import io
import os
import ssl
import tempfile
from datetime import date
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from scripts import download_swarm
from scripts.download_swarm import (
    ProductFormatError,
    discover_products,
    normalise_product,
    output_filename,
    resolve_cfg,
)


RINEX = (
    "     3.04           OBSERVATION DATA    M                   RINEX VERSION / TYPE\n"
    "                                                            END OF HEADER\n"
    "> 2025 06 01 00 00  0.0000000  0  0\n"
)
SP3 = (
    "#cP2025 06 01 00 00 00.00000000      96 ORBIT IGS14 HLM  0 0\n"
    "## 2368 0.00000000   900.00000000 60731 0.0000000000000\n"
    "*  2025 06 01 00 00 00.00000000\n"
    "PSWA   1234.000000   2345.000000   3456.000000      0.000000\n"
)


class NamingTest(unittest.TestCase):
    def test_output_filename_uses_requested_conventions(self) -> None:
        self.assertEqual(output_filename("obs", "SWA", 152, 2025), "swa1520.25o")
        self.assertEqual(
            output_filename("pod", "SWC", 156, 2025), "SWC_2025156_POD.sp3"
        )


class NormaliseProductTest(unittest.TestCase):
    def test_normalise_gzip_rinex_to_observation_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "source.rnx.gz"
            target = Path(directory) / "swa1520.25o"
            with gzip.open(raw, "wt", encoding="ascii") as handle:
                handle.write(RINEX)

            normalise_product(raw, target, "obs")

            self.assertEqual(target.read_text(encoding="ascii"), RINEX)

    def test_normalise_zip_rinex_to_observation_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "source.ZIP"
            target = Path(directory) / "swa1520.25o"
            with zipfile.ZipFile(raw, "w") as archive:
                archive.writestr("product.HDR", "metadata")
                archive.writestr("product.rnx", RINEX)

            normalise_product(raw, target, "obs")

            self.assertEqual(target.read_text(encoding="ascii"), RINEX)

    def test_normalise_sp3_to_pod_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "source.sp3"
            target = Path(directory) / "SWA_2025152_POD.sp3"
            raw.write_text(SP3, encoding="ascii")

            normalise_product(raw, target, "pod")

            self.assertEqual(target.read_text(encoding="ascii"), SP3)

    def test_rejects_non_sp3_pod_instead_of_renaming_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "source.txt"
            target = Path(directory) / "SWA_2025152_POD.sp3"
            raw.write_text("not an orbit product\n", encoding="ascii")

            with self.assertRaises(ProductFormatError):
                normalise_product(raw, target, "pod")

            self.assertFalse(target.exists())


class ProductDiscoveryTest(unittest.TestCase):
    def test_discovers_observation_and_pod_from_their_official_directories(self) -> None:
        class FakeFTP:
            def mlsd(self, directory: str):
                satellite = {"Sat_A": "A", "Sat_B": "B", "Sat_C": "C"}[directory.rsplit("/", 1)[1]]
                if "GPSx_RO" in directory:
                    return [(
                        f"SW_OPER_GPS{satellite}_RO_1B_20250601T000000_20250601T235959_0602.ZIP",
                        {"type": "file"},
                    )]
                return [(
                    f"SW_OPER_SP3{satellite}COM_2__20250531T235942_20250601T235942_0201.ZIP",
                    {"type": "file"},
                )]

        products = discover_products(
            FakeFTP(),
            "Level1b/Latest_baselines/GPSx_RO",
            "Level2daily/Latest_baselines/POD/RD",
            ("SWA", "SWB", "SWC"),
            date(2025, 6, 1),
            date(2025, 6, 1),
        )

        self.assertEqual(len(products), 6)
        self.assertTrue(any(product.remote_path.endswith("GPSA_RO_1B_20250601T000000_20250601T235959_0602.ZIP") for product in products))
        self.assertTrue(any(product.remote_path.endswith("SP3CCOM_2__20250531T235942_20250601T235942_0201.ZIP") for product in products))


class ProductDiscoveryCachingTest(unittest.TestCase):
    def test_lists_each_satellite_product_directory_once_for_multiple_days(self) -> None:
        class FakeFTP:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def mlsd(self, directory: str):
                self.calls.append(directory)
                satellite = {"Sat_A": "A"}[directory.rsplit("/", 1)[1]]
                if "GPSx_RO" in directory:
                    return [
                        (
                            f"SW_OPER_GPS{satellite}_RO_1B_2025060{day}T000000_2025060{day}T235959_0602.ZIP",
                            {"type": "file"},
                        )
                        for day in range(1, 6)
                    ]
                return [
                    (
                        f"SW_OPER_SP3{satellite}COM_2__202505{30 + day:02d}T235942_2025060{day}T235942_0201.ZIP",
                        {"type": "file"},
                    )
                    for day in range(1, 6)
                ]

        ftp = FakeFTP()
        products = discover_products(
            ftp,
            "Level1b/Latest_baselines/GPSx_RO",
            "Level2daily/Latest_baselines/POD/RD",
            ("SWA",),
            date(2025, 6, 1),
            date(2025, 6, 5),
        )

        self.assertEqual(len(products), 10)
        self.assertEqual(len(ftp.calls), 2)


class CfgResolveTest(unittest.TestCase):
    def test_default_cfg_uses_raw_observation_product(self) -> None:
        options = resolve_cfg({"username": "test@example.com", "password": "secret"})

        self.assertEqual(options["observation_root"], "Level1b/Latest_baselines/GPSx_RO")
        self.assertEqual(options["start"], date(2025, 6, 1))
        self.assertEqual(options["end"], date(2025, 6, 5))
        self.assertEqual(options["satellites"], ("SWA", "SWB", "SWC"))
        self.assertEqual(options["output_root"], Path("data/swarm"))

    def test_cfg_override_merges_with_defaults(self) -> None:
        options = resolve_cfg(
            {
                "username": "test@example.com",
                "password": "secret",
                "start": "2025-06-04",
                "end": date(2025, 6, 4),
                "satellites": ["SWA"],
            }
        )

        self.assertEqual(options["start"], date(2025, 6, 4))
        self.assertEqual(options["end"], date(2025, 6, 4))
        self.assertEqual(options["satellites"], ("SWA",))
        self.assertEqual(options["pod_root"], "Level2daily/Latest_baselines/POD/RD")


class TLSConfigurationTest(unittest.TestCase):
    def test_insecure_connection_uses_unverified_context_only_when_requested(self) -> None:
        client = mock.Mock()
        insecure_context = mock.sentinel.insecure_context
        with mock.patch("scripts.download_swarm.FTP_TLS", return_value=client) as ftp_tls, mock.patch(
            "scripts.download_swarm.ssl._create_unverified_context", return_value=insecure_context
        ) as unverified_context:
            result = download_swarm.connect(
                "test@example.com", "test-password", "example.test", verify_certificate=False
            )

        self.assertIs(result, client)
        unverified_context.assert_called_once_with()
        ftp_tls.assert_called_once_with(context=insecure_context)
        client.connect.assert_called_once_with("example.test")
        client.login.assert_called_once_with("test@example.com", "test-password")
        client.prot_p.assert_called_once_with()
        client.set_pasv.assert_called_once_with(True)


class MainErrorHandlingTest(unittest.TestCase):
    def test_certificate_error_returns_failure_without_cleanup_error(self) -> None:
        stderr = io.StringIO()
        certificate_error = ssl.SSLCertVerificationError("untrusted issuer")
        with mock.patch(
            "scripts.download_swarm.connect", side_effect=certificate_error
        ), mock.patch("sys.stderr", stderr):
            result = download_swarm.main(
                {
                    "username": "test@example.com",
                    "password": "test-password",
                }
            )

        self.assertEqual(result, 1)
        self.assertIn("untrusted issuer", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

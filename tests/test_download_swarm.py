"""Swarm 下载与格式标准化的回归测试。"""

from __future__ import annotations

import gzip
import io
import ssl
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest import mock

from download_leo import download_swarm
from download_leo.download_swarm import (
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
        self.assertEqual(output_filename("obs", "SWMA", 152, 2025), "swma1520.25o")
        self.assertEqual(
            output_filename("pod", "SWMC", 156, 2025), "SWMC_2025156_POD.sp3"
        )


class NormaliseProductTest(unittest.TestCase):
    def test_normalise_gzip_rinex_to_observation_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "source.rnx.gz"
            target = Path(directory) / "swma1520.25o"
            with gzip.open(raw, "wt", encoding="ascii") as handle:
                handle.write(RINEX)

            normalise_product(raw, target, "obs")

            self.assertEqual(target.read_text(encoding="ascii"), RINEX)

    def test_normalise_zip_rinex_to_observation_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "source.ZIP"
            target = Path(directory) / "swma1520.25o"
            with zipfile.ZipFile(raw, "w") as archive:
                archive.writestr("product.HDR", "metadata")
                archive.writestr("product.rnx", RINEX)

            normalise_product(raw, target, "obs")

            self.assertEqual(target.read_text(encoding="ascii"), RINEX)

    def test_normalise_sp3_to_pod_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "source.sp3"
            target = Path(directory) / "SWMA_2025152_POD.sp3"
            raw.write_text(SP3, encoding="ascii")

            normalise_product(raw, target, "pod")

            self.assertEqual(target.read_text(encoding="ascii"), SP3)

    def test_rejects_non_sp3_pod_instead_of_renaming_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "source.txt"
            target = Path(directory) / "SWMA_2025152_POD.sp3"
            raw.write_text("not an orbit product\n", encoding="ascii")

            with self.assertRaises(ProductFormatError):
                normalise_product(raw, target, "pod")

            self.assertFalse(target.exists())


class ProductDiscoveryTest(unittest.TestCase):
    def test_discovers_only_requested_product_kinds(self) -> None:
        class FakeFTP:
            def mlsd(self, directory: str):
                satellite = {"Sat_A": "A", "Sat_B": "B", "Sat_C": "C"}[
                    directory.rsplit("/", 1)[1]
                ]
                if "GPSx_RO" in directory:
                    return [
                        (
                            f"SW_OPER_GPS{satellite}_RO_1B_20250601T000000_20250601T235959_0602.ZIP",
                            {"type": "file"},
                        )
                    ]
                return [
                    (
                        f"SW_OPER_SP3{satellite}COM_2__20250531T235942_20250601T235942_0201.ZIP",
                        {"type": "file"},
                    )
                ]

        obs_only = discover_products(
            FakeFTP(),
            "Level1b/Latest_baselines/GPSx_RO",
            "Level2daily/Latest_baselines/POD/RD",
            ("SWMA", "SWMB", "SWMC"),
            date(2025, 6, 1),
            date(2025, 6, 1),
            ("obs",),
        )
        self.assertEqual(len(obs_only), 3)
        self.assertTrue(all(product.kind == "obs" for product in obs_only))
        self.assertTrue(
            any(
                product.remote_path.endswith(
                    "GPSA_RO_1B_20250601T000000_20250601T235959_0602.ZIP"
                )
                for product in obs_only
            )
        )

        both = discover_products(
            FakeFTP(),
            "Level1b/Latest_baselines/GPSx_RO",
            "Level2daily/Latest_baselines/POD/RD",
            ("SWMA", "SWMB", "SWMC"),
            date(2025, 6, 1),
            date(2025, 6, 1),
            ("obs", "pod"),
        )
        self.assertEqual(len(both), 6)
        self.assertTrue(
            any(
                product.remote_path.endswith(
                    "SP3CCOM_2__20250531T235942_20250601T235942_0201.ZIP"
                )
                for product in both
            )
        )

    def test_pod_picks_highest_file_version_when_duplicates_exist(self) -> None:
        class FakeFTP:
            def mlsd(self, directory: str):
                return [
                    (
                        "SW_OPER_SP3ACOM_2__20250122T235942_20250123T235942_0201.ZIP",
                        {"type": "file"},
                    ),
                    (
                        "SW_OPER_SP3ACOM_2__20250122T235942_20250123T235942_0202.ZIP",
                        {"type": "file"},
                    ),
                ]

        products = discover_products(
            FakeFTP(),
            "Level1b/Latest_baselines/GPSx_RO",
            "Level2daily/Latest_baselines/POD/RD",
            ("SWMA",),
            date(2025, 1, 23),
            date(2025, 1, 23),
            ("pod",),
        )
        self.assertEqual(len(products), 1)
        self.assertTrue(
            products[0].remote_path.endswith(
                "SP3ACOM_2__20250122T235942_20250123T235942_0202.ZIP"
            )
        )

    def test_skips_missing_days_instead_of_aborting(self) -> None:
        class FakeFTP:
            def mlsd(self, directory: str):
                return [
                    (
                        "SW_OPER_GPSA_RO_1B_20250601T000000_20250601T235959_0601.ZIP",
                        {"type": "file"},
                    )
                ]

        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            products = discover_products(
                FakeFTP(),
                "Level1b/Latest_baselines/GPSx_RO",
                "Level2daily/Latest_baselines/POD/RD",
                ("SWMA",),
                date(2025, 6, 1),
                date(2025, 6, 2),
                ("obs",),
            )
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0].day, date(2025, 6, 1))
        self.assertIn("跳过缺失", stderr.getvalue())
        self.assertIn("2025-06-02", stderr.getvalue())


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
            ("SWMA",),
            date(2025, 6, 1),
            date(2025, 6, 5),
            ("obs", "pod"),
        )

        self.assertEqual(len(products), 10)
        self.assertEqual(len(ftp.calls), 2)


class CfgResolveTest(unittest.TestCase):
    def test_default_paths_and_satellites(self) -> None:
        options = resolve_cfg(
            {
                "username": "test@example.com",
                "password": "secret",
                "start": "2025-06-01",
                "end": "2025-06-05",
                "products": ["obs"],
            }
        )

        self.assertEqual(options["observation_root"], "Level1b/Latest_baselines/GPSx_RO")
        self.assertEqual(options["start"], date(2025, 6, 1))
        self.assertEqual(options["end"], date(2025, 6, 5))
        self.assertEqual(options["satellites"], ("SWMA", "SWMB", "SWMC"))
        self.assertEqual(options["products"], ("obs",))
        self.assertEqual(options["output_root"], Path("data/swarm"))

    def test_cfg_override_merges_with_defaults(self) -> None:
        options = resolve_cfg(
            {
                "username": "test@example.com",
                "password": "secret",
                "start": "2025-06-04",
                "end": date(2025, 6, 4),
                "satellites": ["SWMA"],
                "products": ["pod"],
            }
        )

        self.assertEqual(options["start"], date(2025, 6, 4))
        self.assertEqual(options["end"], date(2025, 6, 4))
        self.assertEqual(options["satellites"], ("SWMA",))
        self.assertEqual(options["products"], ("pod",))
        self.assertEqual(options["pod_root"], "Level2daily/Latest_baselines/POD/RD")

    def test_rejects_legacy_satellite_names(self) -> None:
        with self.assertRaises(ValueError):
            resolve_cfg(
                {
                    "username": "test@example.com",
                    "password": "secret",
                    "satellites": ["SWA"],
                }
            )


class TLSConfigurationTest(unittest.TestCase):
    def test_insecure_connection_uses_unverified_context_only_when_requested(self) -> None:
        client = mock.Mock()
        insecure_context = mock.sentinel.insecure_context
        with mock.patch(
            "download_leo.download_swarm.FTP_TLS", return_value=client
        ) as ftp_tls, mock.patch(
            "download_leo.download_swarm.ssl._create_unverified_context",
            return_value=insecure_context,
        ) as unverified_context:
            result = download_swarm.connect(
                "test@example.com",
                "test-password",
                "example.test",
                verify_certificate=False,
            )

        self.assertIs(result, client)
        unverified_context.assert_called_once_with()
        ftp_tls.assert_called_once_with(context=insecure_context, timeout=120.0)
        client.connect.assert_called_once_with("example.test", timeout=120.0)
        client.login.assert_called_once_with("test@example.com", "test-password")
        client.prot_p.assert_called_once_with()
        client.set_pasv.assert_called_once_with(True)


class MainErrorHandlingTest(unittest.TestCase):
    def test_certificate_error_returns_failure_without_cleanup_error(self) -> None:
        stderr = io.StringIO()
        certificate_error = ssl.SSLCertVerificationError("untrusted issuer")
        with mock.patch(
            "download_leo.download_swarm.connect", side_effect=certificate_error
        ), mock.patch("sys.stderr", stderr):
            result = download_swarm.main(
                {
                    "username": "test@example.com",
                    "password": "test-password",
                }
            )

        self.assertEqual(result, 1)
        self.assertIn("untrusted issuer", stderr.getvalue())

    def test_empty_eof_error_message_is_still_reported(self) -> None:
        self.assertEqual(download_swarm._format_error(EOFError()), "EOFError")

    def test_download_retries_after_dead_control_connection(self) -> None:
        live = mock.Mock()
        dead = mock.Mock()
        dead.voidcmd.side_effect = EOFError()
        live.voidcmd.return_value = "200 OK"
        live.retrbinary.side_effect = lambda cmd, callback: callback(b"#cP\n*\n")

        target = Path(tempfile.mkdtemp()) / "SWMA_2025166_POD.sp3"
        with mock.patch(
            "download_leo.download_swarm.connect", return_value=live
        ), mock.patch(
            "download_leo.download_swarm.normalise_product"
        ) as normalise, mock.patch(
            "download_leo.download_swarm.time.sleep"
        ):
            normalise.return_value = None
            result = download_swarm._download_product_with_retry(
                dead,
                username="u",
                password="p",
                host="h",
                verify_certificate=False,
                timeout=30.0,
                retries=3,
                remote_path="Level2daily/x.ZIP",
                target=target,
                kind="pod",
            )

        self.assertIs(result, live)
        live.retrbinary.assert_called_once()


if __name__ == "__main__":
    unittest.main()

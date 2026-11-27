import json
import tempfile
import unittest
import zipfile
from email.parser import BytesParser
from email.policy import default
from urllib.error import HTTPError
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import (
    DiscordDeliveryError,
    Finding,
    ScanResult,
    _launcher_display_name,
    _record_deleted_files,
    _should_send_discord_report,
    discover_launcher_mod_folders,
    inspect_jar,
    scan_minecraft_folder,
    send_discord_report,
)


class HackCheckerTests(unittest.TestCase):
    def test_discord_report_requires_explicit_consent(self):
        webhook_url = "https://discord.com/api/webhooks/1/secret"
        self.assertFalse(_should_send_discord_report(webhook_url, False))
        self.assertFalse(_should_send_discord_report("", True))
        self.assertTrue(_should_send_discord_report(webhook_url, True))

    def test_flags_known_client_in_jar_filename(self):
        with tempfile.TemporaryDirectory() as directory:
            jar = Path(directory) / "meteor-client.jar"
            with zipfile.ZipFile(jar, "w"):
                pass

            finding = inspect_jar(jar)

            self.assertIsNotNone(finding)
            self.assertEqual(finding.names, ("meteor",))
            self.assertEqual(finding.evidence, ("File name",))

    def test_flags_fast_client_in_jar_filename(self):
        with tempfile.TemporaryDirectory() as directory:
            jar = Path(directory) / "Fast-Client.jar"
            with zipfile.ZipFile(jar, "w"):
                pass

            finding = inspect_jar(jar)

            self.assertIsNotNone(finding)
            self.assertEqual(finding.names, ("fastclient",))

    def test_flags_additional_curated_clients_in_jar_filenames(self):
        names = (
            "fdpclient",
            "konasclient",
            "kamiblue",
            "luminaclient",
            "meteorplus",
            "nightx",
            "novoline",
            "onepop",
            "pepsimod",
            "phobos",
            "rusherhack",
            "salhack",
            "seppuku",
            "thunderhack",
        )
        with tempfile.TemporaryDirectory() as directory:
            for name in names:
                jar = Path(directory) / f"{name}.jar"
                with zipfile.ZipFile(jar, "w"):
                    pass

                with self.subTest(client=name):
                    finding = inspect_jar(jar)
                    self.assertIsNotNone(finding)
                    self.assertIn(name, finding.names)

    def test_flags_known_client_in_fabric_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            jar = Path(directory) / "mod.jar"
            with zipfile.ZipFile(jar, "w") as archive:
                archive.writestr(
                    "fabric.mod.json",
                    '{"id":"example","name":"Wurst Client"}',
                )

            finding = inspect_jar(jar)

            self.assertIsNotNone(finding)
            self.assertEqual(finding.names, ("wurst",))
            self.assertEqual(finding.evidence, ("Embedded metadata (fabric.mod.json)",))

    def test_scan_reports_unreadable_archive_without_stopping(self):
        with tempfile.TemporaryDirectory() as directory:
            mods = Path(directory) / "mods"
            mods.mkdir()
            (mods / "broken.jar").write_text("not a zip", encoding="utf-8")
            with zipfile.ZipFile(mods / "ordinary.jar", "w"):
                pass

            result = scan_minecraft_folder(Path(directory))

            self.assertEqual(result.scanned, 2)
            self.assertEqual(result.findings, ())
            self.assertEqual(len(result.errors), 1)

    def test_scan_ignores_text_and_config_files(self):
        with tempfile.TemporaryDirectory() as directory:
            mods = Path(directory) / "mods"
            mods.mkdir()
            config = mods / "meteor.cfg"
            config.write_text("module=meteor", encoding="utf-8")

            result = scan_minecraft_folder(Path(directory))

            self.assertEqual(result.scanned, 0)
            self.assertEqual(result.findings, ())
            self.assertEqual(result.mod_paths, ())

    def test_scan_lists_normal_and_matched_mod_jars(self):
        with tempfile.TemporaryDirectory() as directory:
            mods = Path(directory) / "mods"
            mods.mkdir()
            normal = mods / "ordinary.jar"
            matched = mods / "meteor-client.jar"
            with zipfile.ZipFile(normal, "w"):
                pass
            with zipfile.ZipFile(matched, "w"):
                pass

            result = scan_minecraft_folder(Path(directory))

            self.assertEqual(result.scanned, 2)
            self.assertEqual(len(result.mod_paths), 2)
            self.assertEqual(len(result.findings), 1)

    def test_deleted_jar_is_logged_between_complete_scans(self):
        with tempfile.TemporaryDirectory() as directory:
            local_app_data = Path(directory) / "local"
            local_app_data.mkdir()
            mods = Path(directory) / "instance" / "mods"
            mods.mkdir(parents=True)
            removed_jar = mods / "removed.jar"
            removed_jar.touch()
            with patch.dict("os.environ", {"LOCALAPPDATA": str(local_app_data)}):
                initial = ScanResult((), 1, (), (mods,), (removed_jar,))
                deleted, baseline_created = _record_deleted_files(initial)
                self.assertEqual(deleted, ())
                self.assertTrue(baseline_created)

                removed_jar.unlink()
                next_scan = ScanResult((), 0, (), (mods,), ())
                deleted, baseline_created = _record_deleted_files(next_scan)

            self.assertEqual(deleted, (removed_jar,))
            self.assertFalse(baseline_created)
            log_path = local_app_data / "Minecraft Hack Checker" / "deleted-files.log"
            log = log_path.read_text(encoding="utf-8")
            self.assertIn("\tDISAPPEARED\t", log)
            self.assertIn(str(removed_jar), log)

    def test_incomplete_scan_does_not_record_false_deletions(self):
        with tempfile.TemporaryDirectory() as directory:
            local_app_data = Path(directory) / "local"
            local_app_data.mkdir()
            mods = Path(directory) / "instance" / "mods"
            mods.mkdir(parents=True)
            jar = mods / "mod.jar"
            jar.touch()
            with patch.dict("os.environ", {"LOCALAPPDATA": str(local_app_data)}):
                _record_deleted_files(ScanResult((), 1, (), (mods,), (jar,)))
                jar.unlink()
                incomplete = ScanResult(
                    (),
                    0,
                    (),
                    (mods,),
                    (),
                    incomplete_folders=(mods,),
                )
                deleted, _ = _record_deleted_files(incomplete)
                self.assertEqual(deleted, ())

                complete = ScanResult((), 0, (), (mods,), ())
                deleted, _ = _record_deleted_files(complete)

            self.assertEqual(deleted, (jar,))

    def test_discovers_mods_inside_known_launcher_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            roaming = Path(directory) / "roaming"
            local = Path(directory) / "local"
            mods = roaming / "PrismLauncher" / "instances" / "Example" / ".minecraft" / "mods"
            polymc_mods = roaming / "PolyMC" / "instances" / "Example" / ".minecraft" / "mods"
            fjord_mods = roaming / "FjordLauncher" / "instances" / "Example" / ".minecraft" / "mods"
            nested_config_mods = (
                roaming / "PrismLauncher" / "instances" / "Example"
                / ".minecraft" / "config" / "nested-mod" / "mods"
            )
            mods.mkdir(parents=True)
            polymc_mods.mkdir(parents=True)
            fjord_mods.mkdir(parents=True)
            nested_config_mods.mkdir(parents=True)
            local.mkdir()

            with patch.dict(
                "os.environ",
                {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)},
                clear=False,
            ), patch("app.Path.home", return_value=home):
                found = discover_launcher_mod_folders()

            self.assertIn(mods, found)
            self.assertIn(polymc_mods, found)
            self.assertIn(fjord_mods, found)
            self.assertNotIn(nested_config_mods, found)

    def test_discovers_fast_client_mod_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            roaming = Path(directory) / "roaming"
            local = Path(directory) / "local"
            mods = roaming / "FastClient" / "instances" / "Default" / "mods"
            mods.mkdir(parents=True)
            local.mkdir()

            with patch.dict(
                "os.environ",
                {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)},
                clear=False,
            ), patch("app.Path.home", return_value=home):
                found = discover_launcher_mod_folders()

            self.assertIn(mods, found)

    def test_discovers_nested_client_and_launcher_folders(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            roaming = Path(directory) / "roaming"
            local = Path(directory) / "local"
            tlauncher_mods = roaming / ".tlauncher" / "profiles" / "Default" / "mods"
            fast_client_mods = (
                local / "Programs" / "Fast Client" / "instances"
                / "Default" / "minecraft" / "mods"
            )
            fast_client_profile_mods = (
                roaming / ".fastclient" / "profiles" / "SNIPPY" / "mods"
            )
            feather_mods = roaming / ".feather" / "mods"
            liquidbounce_mods = (
                home / "LiquidBounce" / "instances" / "Default" / "mods"
            )
            lunar_mods = (
                roaming / ".lunarclient" / "offline" / "multiver"
                / "1.21" / "mods"
            )
            for mods in (
                tlauncher_mods,
                fast_client_mods,
                fast_client_profile_mods,
                feather_mods,
                liquidbounce_mods,
                lunar_mods,
            ):
                mods.mkdir(parents=True)

            with patch.dict(
                "os.environ",
                {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)},
                clear=False,
            ), patch("app.Path.home", return_value=home):
                found = discover_launcher_mod_folders()

            self.assertIn(tlauncher_mods, found)
            self.assertIn(fast_client_mods, found)
            self.assertIn(fast_client_profile_mods, found)
            self.assertIn(feather_mods, found)
            self.assertIn(liquidbounce_mods, found)
            self.assertIn(lunar_mods, found)
            self.assertEqual(
                _launcher_display_name(fast_client_profile_mods),
                "Fast Client / SNIPPY",
            )
            self.assertEqual(_launcher_display_name(tlauncher_mods), "TLauncher / Default")

    def test_discord_report_sends_full_report_as_text_attachment(self):
        private_path = Path("C:/Users/example/private-instance/mods/meteor-client.jar")
        deleted_path = Path("C:/Users/example/private-instance/mods/old-mod.jar")
        ordinary_paths = tuple(
            Path(f"C:/Users/example/private-instance/mods/ordinary-mod-{index:02}.jar")
            for index in range(30)
        )
        result = ScanResult(
            (Finding(private_path, ("meteor",), ("File name",)),),
            3,
            ("C:/Users/example/private-instance/mods/broken.jar: unreadable",),
            (Path("C:/Users/example/private-instance"),),
            (private_path, *ordinary_paths),
            deleted_paths=(deleted_path,),
        )
        with patch("app.build_opener") as mock_build_opener:
            mock_opener = mock_build_opener.return_value
            mock_opener.open.return_value.__enter__.return_value.status = 204
            send_discord_report(
                "https://discord.com/api/webhooks/123/secret-token",
                result,
            )
        self.assertEqual(mock_opener.open.call_count, 1)
        request = mock_opener.open.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "Minecraft-Hack-Checker/1.0")
        message = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + request.get_header("Content-type").encode("ascii")
            + b"\r\nMIME-Version: 1.0\r\n\r\n"
            + request.data
        )
        self.assertTrue(message.is_multipart())
        parts = list(message.iter_parts())
        payload_part = next(
            part for part in parts
            if part.get_param("name", header="content-disposition") == "payload_json"
        )
        file_part = next(
            part for part in parts
            if part.get_param("name", header="content-disposition") == "files[0]"
        )
        payload = json.loads(payload_part.get_content())
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(
            payload["content"],
            "Scan complete: 3 mod JAR(s) scanned; 1 possible match(es); "
            "1 unreadable file(s); "
            "1 JAR(s) missing from scanned folders since the previous scan. "
            "Full report attached.",
        )
        self.assertEqual(file_part.get_filename(), "minecraft-hack-check-report.txt")
        report = file_part.get_payload(decode=True)
        self.assertIn(b"Scanned installed mod JAR files: 3", report)
        self.assertIn(str(private_path).encode(), report)
        self.assertIn(str(ordinary_paths[-1]).encode(), report)
        self.assertIn(
            b"C:/Users/example/private-instance/mods/broken.jar: unreadable",
            report,
        )
        self.assertIn(b"C:/Users/example/private-instance", report)
        self.assertIn(
            b"JAR files no longer present since the previous completed scan:",
            report,
        )
        self.assertIn(str(deleted_path).encode(), report)

    def test_discord_summary_rejects_non_discord_url(self):
        with patch("app.build_opener") as mock_build_opener:
            with self.assertRaises(DiscordDeliveryError):
                send_discord_report(
                    "https://example.com/api/webhooks/123/token",
                    ScanResult((), 0, ()),
                )
        mock_build_opener.assert_not_called()

    def test_discord_report_retries_rate_limited_message(self):
        rate_limit = HTTPError(
            "https://discord.com/api/webhooks/123/token",
            429,
            "Too Many Requests",
            {"Retry-After": "0"},
            None,
        )
        with patch("app.build_opener") as mock_build_opener, patch("app.time.sleep") as mock_sleep:
            mock_opener = mock_build_opener.return_value
            response = MagicMock()
            response.status = 204
            response.__enter__.return_value = response
            mock_opener.open.side_effect = [
                rate_limit,
                response,
            ]

            send_discord_report(
                "https://discord.com/api/webhooks/123/token",
                ScanResult((), 0, ()),
            )

        self.assertEqual(mock_opener.open.call_count, 2)
        mock_sleep.assert_called_once_with(0.0)


if __name__ == "__main__":
    unittest.main()

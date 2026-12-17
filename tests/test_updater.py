from __future__ import annotations

import hashlib
from pathlib import Path
import io
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.updater import (  # noqa: E402
    Update, UpdateError, download_update, find_release_asset_url, parse_version, select_update,
)


class Response(io.BytesIO):
    def __init__(self, body, length=None):
        super().__init__(body)
        self.headers = {} if length is None else {"content-length": str(length)}


class UpdaterVersionTest(unittest.TestCase):
    body = b"MZ" + bytes(2**20)
    update = Update("v1.10.0", len(body), hashlib.sha256(body).hexdigest(), "Changes")

    def release(self, **overrides):
        asset = dict(name="TagExplorer.exe", state="uploaded", size=self.update.size,
                     digest="sha256:" + self.update.sha256, browser_download_url=self.update.url)
        asset.update(overrides)
        return dict(tag_name=self.update.tag, body=" Changes\n", assets=[{"name": "TagExplorer-Setup.exe"}, asset])

    def test_only_newer_stable_release_is_offered(self):
        data = self.release()
        self.assertEqual(select_update(data, "1.9.9"), self.update)
        self.assertIsNone(select_update(data, "1.10.0"))
        self.assertIsNone(select_update(data, "2.0.0"))
        for flag in ("draft", "prerelease"):
            self.assertIsNone(select_update({**data, flag: True}, "1.0.0"))
        for tag in (None, "", "v2.0.0-beta", 42):
            with self.subTest(tag=tag), self.assertRaises(UpdateError):
                select_update({**data, "tag_name": tag}, "1.0.0")

    def test_rejects_unverifiable_assets(self):
        for overrides in (
            dict(name="other.exe"), dict(state="starter"), dict(size=0), dict(size="large"),
            dict(digest=None), dict(digest="sha256:bad"), dict(browser_download_url="https://example.org/file"),
            dict(browser_download_url=self.update.url.replace("v1.10.0", "v1.0.0")),
        ):
            with self.subTest(overrides=overrides), self.assertRaises(UpdateError):
                select_update(self.release(**overrides), "1.0.0")

    def test_installed_update_stages_in_temporary_directory(self) -> None:
        progress = []
        with TemporaryDirectory() as tmp:
            with patch("core.updater.tempfile.tempdir", tmp), \
                 patch("core.updater.urllib.request.urlopen", return_value=Response(self.body)), \
                 patch("core.updater.run_downloaded_exe_healthcheck") as check:
                path = download_update(self.update, progress.append)
                check.assert_called_once()
                self.assertEqual(progress, sorted(progress))
                self.assertEqual(progress[-2:], [99, 100])
                self.assertEqual(path.name, "TagExplorer_new.exe")
                self.assertEqual(os.path.commonpath([tmp, str(path)]), tmp)
                self.assertEqual(path.read_bytes(), self.body)

    def test_rejects_tampering_and_incomplete_downloads_before_execution(self):
        for response in (Response(self.body, "invalid"), Response(self.body, 123),
                         Response(self.body[:-1]), Response(self.body + b"x"),
                         Response(self.body[:-1] + b"x", len(self.body))):
            with self.subTest(headers=response.headers), TemporaryDirectory() as tmp, \
                 patch("core.updater.tempfile.tempdir", tmp), \
                 patch("core.updater.urllib.request.urlopen", return_value=response), \
                 patch("core.updater.run_downloaded_exe_healthcheck") as check:
                with self.assertRaises(UpdateError):
                    download_update(self.update)
                check.assert_not_called()
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_parse_version_accepts_plain_and_v_tags(self) -> None:
        self.assertEqual(parse_version("1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("v1.2.3"), (1, 2, 3))

    def test_parse_version_rejects_unsupported_tags(self) -> None:
        self.assertIsNone(parse_version("1.2"))
        self.assertIsNone(parse_version("v1.2.3-beta"))

    def test_find_release_asset_url_returns_matching_asset(self) -> None:
        release = {
            "assets": [
                {"name": "notes.txt", "browser_download_url": "https://example.test/notes"},
                {
                    "name": "TagExplorer.exe",
                    "browser_download_url": "https://example.test/TagExplorer.exe",
                },
            ]
        }

        self.assertEqual(
            find_release_asset_url(release),
            "https://example.test/TagExplorer.exe",
        )


if __name__ == "__main__":
    unittest.main()

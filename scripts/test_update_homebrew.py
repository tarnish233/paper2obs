import json
import unittest
from unittest.mock import Mock, patch

from update_homebrew import fetch_release, update_formula

FORMULA = """class Paper2obs < Formula
  desc "Turn arXiv papers and local PDFs into paragraph-aligned bilingual Obsidian notes"
  homepage "https://github.com/tarnish233/paper2obs"
  url "https://github.com/tarnish233/paper2obs/releases/download/v{version}/paper2obs-{version}-macos-arm64.tar.gz"
  sha256 "{digest}"
  license "AGPL-3.0-only"

  livecheck do
    url "https://github.com/tarnish233/paper2obs/releases/latest"
  end
end
"""

URL_LINE = '  url "https://github.com/tarnish233/paper2obs/releases/download/v{version}/paper2obs-{version}-macos-arm64.tar.gz"\n'
SHA_LINE = '  sha256 "{digest}"\n'


def formula(version="0.1.1", digest="a" * 64):
    return FORMULA.format(version=version, digest=digest)


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.text = formula()
        self.release = {
            "tag_name": "v0.1.2", "draft": False, "prerelease": False,
            "assets": [{
                "name": "paper2obs-0.1.2-macos-arm64.tar.gz", "state": "uploaded", "size": 100,
                "browser_download_url": "https://github.com/tarnish233/paper2obs/releases/download/v0.1.2/paper2obs-0.1.2-macos-arm64.tar.gz",
                "digest": f'sha256:{"b" * 64}',
            }],
        }
        self.download = Mock(return_value="b" * 64)

    def test_fetches_exact_tag_for_the_publish_job(self):
        with patch("update_homebrew.subprocess.check_output", return_value=json.dumps(self.release)) as fetch:
            self.assertEqual(fetch_release("v0.1.2"), self.release)
            fetch.assert_called_once_with(["gh", "api", "repos/tarnish233/paper2obs/releases/tags/v0.1.2"], text=True)

    def test_manual_call_without_tag_uses_latest_stable(self):
        with patch("update_homebrew.subprocess.check_output", return_value=json.dumps(self.release)) as fetch:
            self.assertEqual(fetch_release(), self.release)
            fetch.assert_called_once_with(["gh", "api", "repos/tarnish233/paper2obs/releases/latest"], text=True)

    def test_rejects_release_detail_for_unrequested_tag(self):
        with patch("update_homebrew.subprocess.check_output", return_value=json.dumps(self.release)):
            with self.assertRaisesRegex(ValueError, "Unexpected release"):
                fetch_release("v0.1.1")

    def test_update_rewrites_url_and_checksum(self):
        result = update_formula(self.text, self.release, self.download)
        self.assertEqual(result, formula(version="0.1.2", digest="b" * 64))
        self.download.assert_called_once_with(
            "https://github.com/tarnish233/paper2obs/releases/download/v0.1.2/paper2obs-0.1.2-macos-arm64.tar.gz"
        )

    def test_update_keeps_livecheck_url(self):
        result = update_formula(self.text, self.release, self.download)
        self.assertIn('url "https://github.com/tarnish233/paper2obs/releases/latest"', result)

    def test_same_or_older_release_is_noop_without_download(self):
        for tag in ["v0.1.1", "v0.1.0"]:
            with self.subTest(tag=tag):
                self.assertEqual(update_formula(self.text, {**self.release, "tag_name": tag}, self.download), self.text)
        self.download.assert_not_called()

    def test_numeric_version_comparison(self):
        self.text = formula(version="0.1.9")
        self.release["tag_name"] = "v0.1.10"
        self.release["assets"][0]["name"] = "paper2obs-0.1.10-macos-arm64.tar.gz"
        self.release["assets"][0]["browser_download_url"] = (
            "https://github.com/tarnish233/paper2obs/releases/download/v0.1.10/paper2obs-0.1.10-macos-arm64.tar.gz"
        )
        result = update_formula(self.text, self.release, self.download)
        self.assertIn("download/v0.1.10/paper2obs-0.1.10-macos-arm64.tar.gz", result)

    def test_draft_and_prerelease_are_ignored(self):
        for flag in ["draft", "prerelease"]:
            with self.subTest(flag=flag):
                self.assertEqual(update_formula(self.text, {**self.release, flag: True}, self.download), self.text)
        self.download.assert_not_called()

    def test_unsupported_tag_is_rejected(self):
        for tag in ["0.1.2", "v0.1", "v0.1.2-rc1", "release-0.1.2"]:
            with self.subTest(tag=tag):
                with self.assertRaises(ValueError):
                    update_formula(self.text, {**self.release, "tag_name": tag}, self.download)
        self.download.assert_not_called()

    def test_missing_or_incomplete_asset_is_rejected(self):
        for assets in [[], [{**self.release["assets"][0], "state": "new"}], [{**self.release["assets"][0], "size": 0}]]:
            with self.subTest(assets=assets):
                with self.assertRaises(ValueError):
                    update_formula(self.text, {**self.release, "assets": assets}, self.download)
        self.download.assert_not_called()

    def test_reads_assets_endpoint_when_release_detail_lacks_the_archive(self):
        release = {**self.release, "id": 123, "assets": [{"name": "checksums.sha256"}]}
        with patch(
            "update_homebrew.subprocess.check_output",
            return_value=json.dumps(self.release["assets"]),
        ) as fetch:
            result = update_formula(self.text, release, self.download)
        self.assertIn("download/v0.1.2/paper2obs-0.1.2-macos-arm64.tar.gz", result)
        fetch.assert_called_once_with(
            ["gh", "api", "repos/tarnish233/paper2obs/releases/123/assets"], text=True
        )
        self.download.assert_called_once()

    def test_checksum_mismatch_is_rejected(self):
        self.download.return_value = "c" * 64
        with self.assertRaises(ValueError):
            update_formula(self.text, self.release, self.download)

    def test_unexpected_url_is_rejected(self):
        self.release["assets"][0]["browser_download_url"] = "https://example.com/paper2obs.tar.gz"
        with self.assertRaises(ValueError):
            update_formula(self.text, self.release, self.download)
        self.download.assert_not_called()

    def test_formula_without_single_download_url_is_rejected(self):
        without_url = self.text.replace(URL_LINE.format(version="0.1.1"), "")
        duplicated = self.text + URL_LINE.format(version="0.1.1")
        for text in [without_url, duplicated]:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    update_formula(text, self.release, self.download)
        self.download.assert_not_called()

    def test_formula_without_single_checksum_is_rejected(self):
        without_sha = self.text.replace(SHA_LINE.format(digest="a" * 64), "")
        duplicated = self.text + SHA_LINE.format(digest="a" * 64)
        for text in [without_sha, duplicated]:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    update_formula(text, self.release, self.download)
        self.download.assert_not_called()


if __name__ == "__main__":
    unittest.main()

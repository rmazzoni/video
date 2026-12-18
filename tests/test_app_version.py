import os
import tempfile
import unittest

from utilis.app_version import (
    APP_TITLE,
    format_window_title,
    load_app_version,
)


class AppVersionTests(unittest.TestCase):
    def test_quoted_version_is_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            _write(folder, 'version: "1.2"\n')
            self.assertEqual(load_app_version(folder), "1.2")

    def test_unquoted_version_keeps_a_trailing_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            _write(folder, "version: 1.10\n")
            self.assertEqual(load_app_version(folder), "1.10")

    def test_missing_or_blank_file_is_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(load_app_version(folder), "unknown")
            _write(folder, "version:\n")
            self.assertEqual(load_app_version(folder), "unknown")

    def test_window_title_places_the_version_after_the_name(self):
        self.assertEqual(
            format_window_title("1.2"),
            f"{APP_TITLE} - version 1.2",
        )


def _write(folder: str, text: str) -> None:
    with open(os.path.join(folder, "version.yaml"), "w", encoding="utf-8") as handle:
        handle.write(text)


if __name__ == "__main__":
    unittest.main()

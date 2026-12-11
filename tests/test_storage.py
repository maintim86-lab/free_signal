import tempfile
import unittest
from pathlib import Path

from bot import get_signal, init_db, save_signal


class SignalStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "signals.sqlite3"
        init_db(self.db_path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_signal_is_persisted_and_latest_value_replaces_previous(self) -> None:
        save_signal("free", "First watchlist", self.db_path)
        save_signal("free", "Updated watchlist", self.db_path)

        self.assertEqual(get_signal("free", self.db_path), "Updated watchlist")

    def test_empty_signal_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            save_signal("premium", "  ", self.db_path)

    def test_missing_signal_returns_none(self) -> None:
        self.assertIsNone(get_signal("premium", self.db_path))


if __name__ == "__main__":
    unittest.main()

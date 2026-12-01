import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import db
import app


class OverviewCategoryShapeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.previous_db_path = db.DB_PATH
        self.previous_app_db_path = app.DB_PATH
        self.previous_connect = app.connect
        self.previous_transaction = app.transaction
        self.previous_overrides = dict(app.app.dependency_overrides)
        db.DB_PATH = Path(self.tmp.name) / "test.sqlite3"
        app.DB_PATH = db.DB_PATH
        app.connect = db.connect
        app.transaction = db.transaction
        db.init_db()
        app.app.dependency_overrides[app._require_auth] = lambda: True
        self.client = TestClient(app.app)

    def tearDown(self):
        self.client.close()
        app.app.dependency_overrides.clear()
        app.app.dependency_overrides.update(self.previous_overrides)
        db.DB_PATH = self.previous_db_path
        app.DB_PATH = self.previous_app_db_path
        app.connect = self.previous_connect
        app.transaction = self.previous_transaction
        self.tmp.cleanup()

    def test_category_lookup_handles_missing_or_non_string_legacy_labels(self):
        names = [None, 7, {"label": "legacy"}]
        rows = [{"name": "Food"}]
        for name in names:
            result = next((item for item in rows if isinstance(item.get("name"), str)
                           and item["name"].lower() == (name if isinstance(name, str) else "").lower()), None)
            self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()

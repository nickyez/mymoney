import json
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


class CategoryCatalogTests(unittest.TestCase):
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

    def test_migration_registers_existing_values_without_rewriting_transactions(self):
        with db.transaction() as conn:
            conn.execute("INSERT INTO transactions(date,kind,amount,description,category,source,email_message_id) VALUES(?,?,?,?,?,?,?)",
                         ("2026-01-01", "expense", 10, "Old row", "legacy label", "sheet-import", "sheet:abc"))
        db.init_db()
        self.assertIn("legacy label", {item["name"] for item in self.client.get("/api/categories").json()})
        with db.connect() as conn:
            row = conn.execute("SELECT category,email_message_id FROM transactions").fetchone()
        self.assertEqual((row["category"], row["email_message_id"]), ("legacy label", "sheet:abc"))

    def test_category_lifecycle_preserves_id_and_never_deletes(self):
        original = next(item for item in self.client.get("/api/categories").json() if item["name"] == "food")
        response = self.client.put(f"/api/categories/{original['id']}", json={**original, "name": "Meals", "active": False})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["id"], original["id"])
        self.assertFalse(response.json()["active"])
        with db.connect() as conn:
            self.assertIsNotNone(conn.execute("SELECT 1 FROM categories WHERE id=?", (original["id"],)).fetchone())

    def test_rename_preserves_transaction_text_and_sync_identity(self):
        with db.transaction() as conn:
            conn.execute("INSERT INTO transactions(date,kind,amount,description,category,source,email_message_id) VALUES(?,?,?,?,?,?,?)",
                         ("2026-01-01", "expense", 10, "Old row", "food", "sheet-import", "sheet:stable-key"))
        category = next(item for item in self.client.get("/api/categories").json() if item["name"] == "food")
        response = self.client.put(f"/api/categories/{category['id']}", json={**category, "name": "Meals"})
        self.assertEqual(response.status_code, 200, response.text)
        with db.connect() as conn:
            row = conn.execute("SELECT category,email_message_id FROM transactions").fetchone()
        self.assertEqual((row["category"], row["email_message_id"]), ("food", "sheet:stable-key"))

    def test_renamed_manual_category_remains_editable_as_historical_value(self):
        with db.transaction() as conn:
            conn.execute("INSERT INTO transactions(date,kind,amount,description,category,source) VALUES(?,?,?,?,?,?)",
                         ("2026-01-01", "expense", 10, "Old manual", "food", "manual"))
        category = next(item for item in self.client.get("/api/categories").json() if item["name"] == "food")
        rename = self.client.put(f"/api/categories/{category['id']}", json={**category, "name": "Meals"})
        self.assertEqual(rename.status_code, 200, rename.text)
        with db.connect() as conn:
            tx = conn.execute("SELECT * FROM transactions WHERE description='Old manual'").fetchone()
        payload = {"date": tx["date"], "kind": tx["kind"], "amount": str(tx["amount"]),
            "description": tx["description"], "category": tx["category"],
            "payment_method": tx["payment_method"], "notes": tx["notes"]}
        response = self.client.put(f"/api/transactions/{tx['id']}", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["category"], "food")

    def test_create_rejects_case_insensitive_duplicate(self):
        response = self.client.post("/api/categories", json={"name": "Pet care", "icon": "PawPrint", "color": "#123456"})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.client.post("/api/categories", json={"name": "pet CARE"}).status_code, 409)

    def test_reorder_requires_exact_ids_and_updates_order(self):
        categories = self.client.get("/api/categories").json()
        ids = [item["id"] for item in categories]
        response = self.client.put("/api/categories/reorder", json=list(reversed(ids)))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()[0]["id"], ids[-1])
        self.assertEqual(self.client.put("/api/categories/reorder", json=ids[:-1]).status_code, 422)

    def test_new_transaction_rejects_wrong_kind_and_unknown_categories(self):
        payload = {"date":"2026-01-01","kind":"expense","amount":"10","description":"Test","category":"salary","payment_method":"Cash"}
        self.assertEqual(self.client.post("/api/transactions", json=payload).status_code, 422)
        salary = next(item for item in self.client.get("/api/categories").json() if item["name"] == "salary")
        self.assertEqual(self.client.put(f"/api/categories/{salary['id']}", json={**salary,"include_expense":True}).status_code, 200)
        self.assertEqual(self.client.post("/api/transactions", json=payload).status_code, 201)
        payload["category"] = "not-in-catalog"
        self.assertEqual(self.client.post("/api/transactions", json=payload).status_code, 422)

    def test_new_manual_transactions_cannot_choose_inactive_categories(self):
        categories = self.client.get("/api/categories").json()
        chosen = next(item for item in categories if item["name"] == "food")
        response = self.client.put(f"/api/categories/{chosen['id']}", json={**chosen, "active": False})
        self.assertEqual(response.status_code, 200, response.text)
        payload = {"date":"2026-01-01","kind":"expense","amount":"10","description":"Test","category":"food","payment_method":"Cash"}
        self.assertEqual(self.client.post("/api/transactions", json=payload).status_code, 422)
        with db.transaction() as conn:
            conn.execute("INSERT INTO transactions(date,kind,amount,description,category,source) VALUES(?,?,?,?,?,?)",
                         ("2026-01-01", "expense", 10, "Historical", "food", "manual"))
        with db.connect() as conn:
            tx = conn.execute("SELECT * FROM transactions WHERE description='Historical'").fetchone()
        payload.update({"date":tx["date"],"amount":str(tx["amount"]),"description":tx["description"],"category":tx["category"],"payment_method":tx["payment_method"],"notes":tx["notes"]})
        self.assertEqual(self.client.put(f"/api/transactions/{tx['id']}", json=payload).status_code, 200)

    def test_deactivation_cannot_remove_last_category_for_a_kind(self):
        categories = self.client.get("/api/categories").json()
        target = next(item for item in categories if item["name"] == "salary")
        for item in categories:
            if item["id"] == target["id"]:
                continue
            if item["include_income"]:
                updated = {**item, "include_income": False}
                if not updated["include_expense"]:
                    updated["include_expense"] = True
                response = self.client.put(f"/api/categories/{item['id']}", json=updated)
                self.assertEqual(response.status_code, 200, response.text)
        target = next(item for item in self.client.get("/api/categories").json() if item["id"] == target["id"])
        response = self.client.put(f"/api/categories/{target['id']}", json={**target, "active": False})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("income", response.json()["detail"].lower())
        # The final expense category is independently protected.
        categories = self.client.get("/api/categories").json()
        expense_target = next(item for item in categories if item["name"] == "food")
        for item in categories:
            if item["id"] in (target["id"], expense_target["id"]):
                continue
            if item["include_expense"]:
                updated = {**item, "include_expense": False}
                if not updated["include_income"]:
                    updated["include_income"] = True
                response = self.client.put(f"/api/categories/{item['id']}", json=updated)
                self.assertEqual(response.status_code, 200, response.text)
        expense_target = next(item for item in self.client.get("/api/categories").json() if item["id"] == expense_target["id"])
        response = self.client.put(f"/api/categories/{expense_target['id']}", json={**expense_target, "active": False})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("expense", response.json()["detail"].lower())

    def test_apply_import_registers_unknown_category_immediately_for_review(self):
        token = "a" * 64
        key = "import:unknown-category"
        preview_item = {"key": key, "status": "new", "date": "2026-01-02", "kind": "expense",
            "amount": "14.00", "description": "Unknown import", "category": "bank mystery",
            "payment_method": "", "source": "sheet-import", "email_link": ""}
        with db.transaction() as conn:
            conn.execute("INSERT INTO settings(key,value) VALUES(?,?)",
                ("sheet_sync_preview:" + token, json.dumps([preview_item])))
        response = self.client.post("/api/sheets-sync/apply", json={"preview_token": token, "apply_ids": [key]})
        self.assertEqual(response.status_code, 200, response.text)
        catalog = {item["name"]: item for item in self.client.get("/api/categories").json()}
        self.assertIn("bank mystery", catalog)
        self.assertTrue(catalog["bank mystery"]["active"])
        with db.connect() as conn:
            row = conn.execute("SELECT category,email_message_id FROM transactions WHERE description='Unknown import'").fetchone()
        self.assertEqual((row["category"], row["email_message_id"]), ("bank mystery", key))

    def test_unknown_import_category_is_registered_for_review(self):
        with db.transaction() as conn:
            conn.execute("INSERT INTO transactions(date,kind,amount,description,category,source,email_message_id) VALUES(?,?,?,?,?,?,?)",
                         ("2026-01-01", "expense", 10, "Imported", "bank mystery", "csv-import", "csv:1"))
        unknown = next(item for item in self.client.get("/api/categories").json() if item["name"] == "bank mystery")
        self.assertTrue(unknown["active"])
        self.assertTrue(unknown["include_expense"])


if __name__ == "__main__":
    unittest.main()

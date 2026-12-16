import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import database
from main import app


class TodoTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        folder = resources.enter_context(tempfile.TemporaryDirectory())
        test_db = Path(folder) / "test.db"
        resources.enter_context(patch.object(database, "DB_PATH", test_db))
        self.client = resources.enter_context(TestClient(app))
        self.user_data = {
            "login": "ira",
            "password": "test1234",
            "first_name": "Ира",
            "last_name": "Орлова",
        }

    def register(self, login="ira"):
        response = self.client.post("/register", json={**self.user_data, "login": login})
        self.assertEqual(response.status_code, 201)

    def create_task(self, title, **fields):
        response = self.client.post("/tasks", json={"title": title, **fields})
        self.assertEqual(response.status_code, 201)
        return response.json()["id"]

    def test_registration_and_login(self):
        self.assertEqual(self.client.get("/tasks").status_code, 401)
        self.register()
        self.assertEqual(self.client.post("/register", json=self.user_data).status_code, 409)
        self.client.cookies.clear()
        data = {"login": "ira", "password": "wrong123"}
        self.assertEqual(self.client.post("/login", json=data).status_code, 401)
        data["password"] = self.user_data["password"]
        self.assertEqual(self.client.post("/login", json=data).status_code, 200)
        self.assertEqual(self.client.get("/tasks").json(), [])

    def test_refresh_replaces_token(self):
        self.register()
        old_token = self.client.cookies["token"]
        self.assertEqual(self.client.post("/refresh").status_code, 200)
        self.assertNotEqual(self.client.cookies["token"], old_token)
        self.assertEqual(self.client.get("/tasks").status_code, 200)
        self.client.cookies.clear()
        self.client.cookies.set("token", old_token)
        self.assertEqual(self.client.get("/tasks").status_code, 401)

    def test_change_password(self):
        self.register()
        data = {"old_password": "wrong123", "new_password": "other123"}
        self.assertEqual(self.client.post("/password", json=data).status_code, 401)
        data["old_password"] = self.user_data["password"]
        self.assertEqual(self.client.post("/password", json=data).status_code, 200)
        self.client.cookies.clear()
        login = {"login": "ira", "password": "test1234"}
        self.assertEqual(self.client.post("/login", json=login).status_code, 401)
        login["password"] = "other123"
        self.assertEqual(self.client.post("/login", json=login).status_code, 200)

    def test_create_edit_and_delete_task(self):
        self.register()
        task_id = self.create_task("Почитать")
        url = f"/tasks/{task_id}"
        self.assertEqual(self.client.get(url).json()["title"], "Почитать")
        edit = {"title": "Прочитать главу 2", "description": "Циклы", "category": "Учёба"}
        self.assertEqual(self.client.put(url, json=edit).status_code, 200)
        task = self.client.get(url).json()
        self.assertEqual(task["title"], edit["title"])
        self.assertEqual(task["description"], "Циклы")
        self.assertEqual(task["category"], "Учёба")
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_status_and_filters(self):
        self.register()
        task_id = self.create_task("Лекция", category="Учёба")
        self.create_task("Уборка", category="Дом")
        url = f"/tasks/{task_id}/status"
        response = self.client.patch(url, params={"done": True})
        self.assertEqual(response.status_code, 200)
        task = response.json()
        self.assertIs(task["done"], True)
        self.assertGreaterEqual(task["minutes"], 1)
        filters = {"category": "Учёба", "done": False}
        self.assertEqual(self.client.get("/tasks", params=filters).json(), [])
        self.assertEqual(len(self.client.get("/tasks?done=true").json()), 1)
        self.client.patch(url, params={"done": False})
        tasks = self.client.get("/tasks", params=filters).json()
        self.assertEqual([task["title"] for task in tasks], ["Лекция"])
        self.assertIsNone(tasks[0]["minutes"])

    def test_repeated_completion_keeps_minutes(self):
        self.register()
        task_id = self.create_task("Прочитать статью")
        url = f"/tasks/{task_id}/status"
        response = self.client.patch(url, params={"done": True, "minutes": 25})
        self.assertEqual(response.status_code, 200)
        response = self.client.patch(url, params={"done": True})
        self.assertEqual(response.json()["minutes"], 25)

    def test_sorting_and_pages(self):
        self.register()
        self.create_task("Доклад", priority=3)
        self.create_task("Уборка", priority=1, due_date="2027-01-10")
        self.create_task("Книга", priority=2, due_date="2027-02-10")
        by_priority = self.client.get("/tasks?sort=priority").json()
        self.assertEqual([task["title"] for task in by_priority], ["Доклад", "Книга", "Уборка"])
        by_date = self.client.get("/tasks?sort=due_date").json()
        self.assertEqual([task["title"] for task in by_date], ["Уборка", "Книга", "Доклад"])
        page = self.client.get("/tasks?sort=priority&page=2&size=1").json()
        self.assertEqual([task["title"] for task in page], ["Книга"])

    def test_other_users_cannot_access_tasks(self):
        self.register()
        task_id = self.create_task("Личное")
        url = f"/tasks/{task_id}"
        self.register("ivan")
        self.assertEqual(self.client.get("/tasks").json(), [])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.put(url, json={"title": "Чужая"}).status_code, 404)
        self.assertEqual(self.client.patch(url + "/status?done=true").status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)

    def test_prediction_from_completed_tasks(self):
        self.register()
        for category, minutes in [("Учёба", 20), ("Учёба", 40), ("Дом", 90)]:
            task_id = self.create_task("Задача", category=category)
            params = {"done": True, "minutes": minutes}
            response = self.client.patch(f"/tasks/{task_id}/status", params=params)
            self.assertEqual(response.status_code, 200)
        self.create_task("Ещё одна", category="Учёба")
        prediction = self.client.get("/prediction", params={"category": "Учёба"})
        self.assertEqual(prediction.json()["minutes"], 30)
        self.assertEqual(self.client.get("/prediction").json()["minutes"], 50)
        self.register("ivan")
        self.assertIsNone(self.client.get("/prediction").json()["minutes"])

    def test_invalid_task_data(self):
        self.register()
        for data in [
            {"title": "  "},
            {"title": "Книга", "priority": 5},
            {"title": "Книга", "due_date": "2027-02-30"},
            {"title": "Книга", "priority": True},
            {"title": "Книга", "category": "   "},
            {"title": "Книга", "due_date": 0},
            {"title": "Книга", "unknown": 1},
        ]:
            with self.subTest(data=data):
                response = self.client.post("/tasks", json=data)
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/tasks?page=0").status_code, 422)
        self.assertEqual(self.client.get("/tasks?size=0").status_code, 422)
        self.assertEqual(self.client.get("/tasks/9223372036854775808").status_code, 422)

    def test_restart_keeps_tasks(self):
        self.register()
        task_id = self.create_task("Подготовить доклад")
        with TestClient(app) as new_client:
            login = {"login": "ira", "password": "test1234"}
            self.assertEqual(new_client.post("/login", json=login).status_code, 200)
            task = new_client.get(f"/tasks/{task_id}").json()
            self.assertEqual(task["title"], "Подготовить доклад")

    def test_home_opens_docs(self):
        response = self.client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/docs")

    def test_invalid_user_data(self):
        for invalid in [{"login": "a b"}, {"first_name": " "}, {"password": " " * 8}]:
            with self.subTest(invalid=invalid):
                response = self.client.post("/register", json={**self.user_data, **invalid})
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.post("/login", json={}).status_code, 422)
        self.register()
        change = {"old_password": "test1234", "new_password": "123"}
        self.assertEqual(self.client.post("/password", json=change).status_code, 422)
        login = {"login": "ira", "password": "test1234"}
        self.assertEqual(self.client.post("/login", json=login).status_code, 200)

    def test_invalid_changes_leave_task_unchanged(self):
        self.register()
        task_id = self.create_task("Книга")
        url = f"/tasks/{task_id}"
        before = self.client.get(url).json()
        self.assertEqual(self.client.put(url, json={"title": ""}).status_code, 422)
        for query in ["done=yesno", "done=true&minutes=0", "done=false&minutes=5"]:
            with self.subTest(query=query):
                response = self.client.patch(f"{url}/status?{query}")
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get(url).json(), before)
        for path in ["/tasks?sort=bad", "/tasks?category= ", "/prediction?category= "]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 422)

    def test_shared_category_keeps_tasks_private(self):
        self.register()
        self.create_task("Задача Иры", category="Учёба")
        self.register("ivan")
        self.create_task("Задача Ивана", category="Учёба")
        tasks = self.client.get("/tasks", params={"category": "Учёба"}).json()
        self.assertEqual([task["title"] for task in tasks], ["Задача Ивана"])
        with closing(sqlite3.connect(database.DB_PATH)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM categories").fetchone()[0], 1)

    def test_expired_token_is_rejected(self):
        self.register()
        with closing(sqlite3.connect(database.DB_PATH)) as db:
            db.execute("UPDATE users SET expires_at = 0")
            db.commit()
        self.assertEqual(self.client.post("/refresh").status_code, 401)
        self.assertEqual(self.client.get("/tasks").status_code, 401)

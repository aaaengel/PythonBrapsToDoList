import re
import time
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Literal, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Path, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator

from auth import CurrentUser, router
from database import Database, apply_migrations


@asynccontextmanager
async def lifespan(_app: FastAPI):
    apply_migrations()
    yield


app = FastAPI(
    title="Список задач",
    description="Сначала выполните POST /register или POST /login. Браузер запомнит вход.",
    lifespan=lifespan,
)
app.include_router(router)


TaskId = Annotated[int, Path(ge=1, le=2**63 - 1)]
Category = Annotated[str, Field(pattern=r"\S", max_length=60)]


class Task(BaseModel, extra="forbid", str_strip_whitespace=True):
    title: str = Field(pattern=r"\S", max_length=200, examples=["Прочитать главу"])
    description: str = ""
    category: Category = "Общее"
    priority: int = Field(default=2, strict=True, ge=1, le=3, description="3 — самый высокий")
    due_date: Optional[date] = None

    @field_validator("due_date", mode="before")
    @classmethod
    def validate_due_date(cls, value):
        if value is None:
            return None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value)):
            raise ValueError("Укажите дату в формате ГГГГ-ММ-ДД")
        return value


def get_or_create_category_id(db, name):
    db.execute("INSERT OR IGNORE INTO categories (name) VALUES (?)", (name,))
    row = db.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()
    return row["id"]


TASKS_SQL = """
    SELECT t.id, t.title, t.description, c.name AS category, t.priority,
           t.due_date, t.done, t.minutes
    FROM tasks t JOIN categories c ON c.id = t.category_id
    WHERE t.user_id = ?
"""


def task_to_dict(row):
    task = dict(row)
    task["done"] = bool(task["done"])
    return task


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/docs")


@app.post("/tasks", status_code=201, tags=["Задачи"], summary="Добавить задачу")
def create_task(task: Task, user: CurrentUser, db: Database):
    category_id = get_or_create_category_id(db, task.category)
    due_date = task.due_date.isoformat() if task.due_date else None
    cursor = db.execute(
        """
        INSERT INTO tasks
            (user_id, title, description, category_id, priority, due_date, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user["id"],
            task.title,
            task.description,
            category_id,
            task.priority,
            due_date,
            int(time.time()),
        ),
    )
    return get_task(cursor.lastrowid, user, db)


@app.get("/tasks", tags=["Задачи"], summary="Получить список своих задач")
def list_tasks(
    user: CurrentUser,
    db: Database,
    done: Optional[bool] = None,
    category: Optional[Category] = None,
    sort: Literal["id", "priority", "due_date"] = "id",
    page: int = Query(1, ge=1, le=1_000_000),
    size: int = Query(10, ge=1, le=100),
):
    sql = TASKS_SQL
    params = [user["id"]]
    if done is not None:
        sql += " AND t.done = ?"
        params.append(done)
    if category is not None:
        sql += " AND c.name = ?"
        params.append(category)

    sort_columns = {
        "id": "t.id",
        "priority": "t.priority DESC, t.id",
        "due_date": "t.due_date IS NULL, t.due_date, t.id",
    }
    sql += " ORDER BY " + sort_columns[sort] + " LIMIT ? OFFSET ?"
    offset = (page - 1) * size
    params.extend([size, offset])
    return [task_to_dict(row) for row in db.execute(sql, params)]


@app.get("/tasks/{task_id}", tags=["Задачи"], summary="Найти задачу по номеру")
def get_task(task_id: TaskId, user: CurrentUser, db: Database):
    row = db.execute(TASKS_SQL + " AND t.id = ?", (user["id"], task_id)).fetchone()
    if row is None:
        raise HTTPException(404, "Задача не найдена")
    return task_to_dict(row)


@app.put("/tasks/{task_id}", tags=["Задачи"], summary="Изменить задачу")
def edit_task(task_id: TaskId, task: Task, user: CurrentUser, db: Database):
    get_task(task_id, user, db)
    category_id = get_or_create_category_id(db, task.category)
    due_date = task.due_date.isoformat() if task.due_date else None
    db.execute(
        """
        UPDATE tasks
        SET title = ?, description = ?, category_id = ?, priority = ?, due_date = ?
        WHERE id = ? AND user_id = ?
        """,
        (task.title, task.description, category_id, task.priority, due_date, task_id, user["id"]),
    )
    return get_task(task_id, user, db)


@app.patch(
    "/tasks/{task_id}/status",
    tags=["Задачи"],
    summary="Изменить статус",
    description=(
        "Укажите затраченные минуты или оставьте поле пустым для расчёта от создания задачи."
    ),
)
def set_status(
    task_id: TaskId,
    done: bool,
    user: CurrentUser,
    db: Database,
    minutes: Optional[int] = Query(None, ge=1, le=5_256_000),
):
    task = db.execute(
        "SELECT minutes, created_at FROM tasks WHERE id = ? AND user_id = ?",
        (task_id, user["id"]),
    ).fetchone()
    if task is None:
        raise HTTPException(404, "Задача не найдена")
    if not done and minutes is not None:
        raise HTTPException(422, "Минуты можно указывать только для выполненной задачи")
    if done and minutes is None:
        minutes = task["minutes"]
        if minutes is None:
            elapsed_seconds = int(time.time()) - task["created_at"]
            minutes = max(1, elapsed_seconds // 60)

    db.execute(
        "UPDATE tasks SET minutes = ? WHERE id = ? AND user_id = ?",
        (minutes, task_id, user["id"]),
    )
    return get_task(task_id, user, db)


@app.delete("/tasks/{task_id}", status_code=204, tags=["Задачи"], summary="Удалить задачу")
def delete_task(task_id: TaskId, user: CurrentUser, db: Database):
    cursor = db.execute("DELETE FROM tasks WHERE id = ? AND user_id = ?", (task_id, user["id"]))
    if cursor.rowcount == 0:
        raise HTTPException(404, "Задача не найдена")


@app.get(
    "/prediction",
    tags=["Задачи"],
    summary="Оценить время выполнения в минутах",
    description="Среднее время по завершённым задачам пользователя. Можно указать категорию.",
)
def prediction(user: CurrentUser, db: Database, category: Optional[Category] = None):
    row = db.execute(
        """
        SELECT AVG(t.minutes) AS average_minutes
        FROM tasks t JOIN categories c ON t.category_id = c.id
        WHERE t.user_id = ? AND t.done = 1 AND (? IS NULL OR c.name = ?)
        """,
        (user["id"], category, category),
    ).fetchone()
    average = row["average_minutes"]
    return {"minutes": round(average) if average is not None else None}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)

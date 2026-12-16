## Локальный запуск
Для запуска необходим Python 3.9 или выше.

Создание и активация виртуального окружения:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Установка зависимостей:

```bash
pip install -r requirements.txt
```

Запуск приложения:

```bash
python main.py
```

## Запуск через Docker

При установленном Docker достаточно выполнить команду:

```bash
docker compose up --build

# IT-форум — проект для проверки

В репозитории находятся исходный код Flask-приложения, схема SQLite, интеграционные тесты и отчёт по учебной практике. Структура организована по образцу: отдельно каталог базы данных и каталог приложения.

```text
source project/
├── db/                 схема SQLite; база данных создаётся приложением при запуске
└── it-forum-app/       Flask-приложение, шаблоны, стили, тесты и отчёт
```

## Запуск в VS Code (Windows)

1. Откройте корень репозитория в VS Code: **Файл → Открыть папку…**.
2. Выберите **Терминал → Создать терминал** и выполните команды из корня репозитория:

```powershell
cd "source project\it-forum-app"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

3. Оставьте сервер запущенным. Нажмите **Ctrl+Shift+P**, выберите `Simple Browser: Show` и введите `http://127.0.0.1:5000`, чтобы открыть сайт внутри VS Code.
4. Чтобы остановить сервер, вернитесь в терминал и нажмите **Ctrl+C**.

Если вход не сохраняется во встроенной вкладке, остановите сервер (**Ctrl+C**) и запустите его с режимом предпросмотра:

```powershell
$env:IT_FORUM_PREVIEW_AUTH="1"
.\.venv\Scripts\python.exe app.py
```

## Запуск на Linux или macOS

Из корня репозитория:

```bash
cd "source project/it-forum-app"
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

Затем используйте `Simple Browser: Show` в VS Code и адрес `http://127.0.0.1:5000`.

## Запуск в PyCharm

Откройте в PyCharm папку `source project/it-forum-app` — в ней находятся `app.py` и `requirements.txt`. Папку `source project/db` не перемещайте: приложение берёт оттуда SQL-схему.

1. Выберите **Файл → Открыть** (**File → Open**) и укажите `source project/it-forum-app`.
2. Откройте **Вид → Окна инструментов → Терминал** (**View → Tool Windows → Terminal**).
3. В терминале PyCharm выполните команды.

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Linux или macOS:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

Оставьте сервер работающим и откройте `http://127.0.0.1:5000` в браузере. Для запуска кнопкой PyCharm выберите интерпретатор `.venv` и выполните **Run app.py**. Остановить сервер можно в терминале сочетанием **Ctrl+C**.

## Тесты

Windows PowerShell, из корня репозитория:

```powershell
cd "source project\it-forum-app"
.\.venv\Scripts\python.exe "Проверка проекта.py" -v
```

Linux или macOS:

```bash
cd "source project/it-forum-app"
.venv/bin/python "Проверка проекта.py" -v
```

В проверенном наборе — 24 интеграционных теста. Полное описание функций и учётные записи для демонстрации приведены в README внутри `it-forum-app`.

## Отчёт

Редактируемый DOCX и PDF для просмотра находятся в `source project/it-forum-app/Отчёт/`.

## Важно о базе данных

Файл SQLite намеренно не включён в репозиторий: он создаётся при первом запуске и заполняется демонстрационными данными. В репозитории сохранён SQL-файл схемы. Это не раскрывает локальные сообщения и записи базы.

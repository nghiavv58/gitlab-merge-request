from pathlib import Path

# Đường dẫn đến file hiện tại và thư mục gốc của project
PATH_FILE_PYTHON = Path(__file__).resolve()
PATH_FOLDER_PROJECT = PATH_FILE_PYTHON.parent

# Các thư mục con
PATH_FOLDER_LOGS = PATH_FOLDER_PROJECT / "logs"

PATH_FOLDER_LOGS.mkdir(parents=True, exist_ok=True)

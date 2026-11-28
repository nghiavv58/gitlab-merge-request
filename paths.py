from pathlib import Path

# Đường dẫn đến file hiện tại và thư mục gốc của project
PATH_FILE_PYTHON = Path(__file__).resolve()
PATH_FOLDER_PROJECT = PATH_FILE_PYTHON.parent

# Các thư mục con
PATH_FOLDER_DATA = PATH_FOLDER_PROJECT / "data"
PATH_FOLDER_DOCS = PATH_FOLDER_PROJECT / "docs"
PATH_FOLDER_LOGS = PATH_FOLDER_PROJECT / "logs"
PATH_FOLDER_REPORTS = PATH_FOLDER_PROJECT / "reports"

# (Tùy chọn) Tự động tạo thư mục nếu chưa tồn tại
PATH_FOLDER_DATA.mkdir(parents=True, exist_ok=True)
PATH_FOLDER_DOCS.mkdir(parents=True, exist_ok=True)
PATH_FOLDER_LOGS.mkdir(parents=True, exist_ok=True)
PATH_FOLDER_REPORTS.mkdir(parents=True, exist_ok=True)
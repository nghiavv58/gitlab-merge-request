import paths
from datetime import datetime
from loguru import logger

stamp = datetime.now().strftime("%Y_%m_%d_%H_%M_%S")
LOG_FILE = paths.PATH_FOLDER_LOGS / f"{stamp}.log"

# Log chỉ có key Jira / số lượng / mã lỗi, không có nội dung issue, không có secret (xem README.md)
logger.add(LOG_FILE, level="DEBUG", encoding="utf-8", enqueue=True)

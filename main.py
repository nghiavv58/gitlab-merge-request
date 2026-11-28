"""Điểm vào của repo: `uv run main.py <lệnh>`.

    uv run main.py jira-sync     # Jira → Neon (workflow .github/workflows/jira-sync.yml)
    uv run main.py gitlab-mr     # tạo / merge / xem MR GitLab → kết quả vào Neon (gitlab-mr.yml)
"""
import sys

from loguru import logger

COMMANDS = {"jira-sync": "jira_sync", "gitlab-mr": "gitlab_mr"}


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in COMMANDS:
        logger.error(f"Lệnh không có: {name!r}. Có: {', '.join(COMMANDS)}")
        return 2
    module = __import__(COMMANDS[name])
    return module.main()


if __name__ == "__main__":
    sys.exit(main())

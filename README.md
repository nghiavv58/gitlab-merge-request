# github-actions

Repo GitHub chạy 2 workflow cho VPS. Nguồn: `.share/github/` (sửa ở đó, rồi đẩy lại lên repo).

| Workflow | Event (`repository_dispatch`) | Việc | Gọi từ VPS |
|---|---|---|---|
| `.github/workflows/jira-sync.yml` | `jira_sync` | Lấy issue Jira → ghi Postgres Neon (schema `jira`) | `uv run main.py jira-db --action sync --urls "…"` (`.share/tests/python`) |
| `.github/workflows/gitlab-mr.yml` | `gitlab_mr` | Tạo / merge / đóng / xem MR GitLab | `.share/scripts/mr-create.sh`, `mr-merge.sh`, `mr-close.sh`, `mr-info.sh`, `mr-board.sh` |

**Repo có thể public**: log Actions ai cũng xem được, nên `jira-sync` chỉ ghi số lượng ra log / Job summary; key, kết quả
từng key và nội dung chỉ nằm trong DB (VPS đọc). Không ghi tên site Jira vào repo (để trong secret `JIRA_SERVER`).

## Cài đặt (1 lần)
1. Tạo repo trên GitHub (vd `<owner>/<repo>`), rồi đẩy nguyên thư mục này lên `main`:
   ```bash
   cd github            # thư mục vừa tải về
   git init -b main && git add -A && git commit -m "github-actions"
   git remote add origin https://github.com/<owner>/<repo>.git
   git push -u origin main
   ```
2. Settings → Secrets and variables → Actions → **Secrets**:

   | Secret | Workflow | Giá trị |
   |---|---|---|
   | `JIRA_SERVER` | jira-sync | `https://<site>.atlassian.net` |
   | `JIRA_EMAIL` | jira-sync | email tài khoản Jira |
   | `JIRA_API_TOKEN` | jira-sync | id.atlassian.com → Security → API tokens |
   | `NEON_JIRA_WRITER_URL` | jira-sync, gitlab-mr | `NEON_JIRA_WRITER_URL` trong `.share/secrets/env/neon-jira.env` |
   | `GITLAB_TOKEN` | gitlab-mr | GitLab PAT scope `api` |
   | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | gitlab-mr | tuỳ chọn (tin báo MR) |
3. Token cho VPS gửi dispatch: fine-grained, chỉ repo này, **Contents: Read and write**, **Actions: Read**.
   - jira-sync: `.share/secrets/env/github-jira.env` → `GITHUB_JIRA_REPO=<owner>/<repo>`, `GITHUB_JIRA_TOKEN=…`
     (mẫu `github-jira.env.example`).
   - gitlab-mr: `.share/secrets/env/github-mr.env` → `GITHUB_MR_REPO=<owner>/<repo>` (+ token có quyền repo này).

## Chạy
```bash
# VPS (.share/tests/python): gửi URL → workflow → DB → tasks/<KEY>/jira-<KEY>.md
uv run main.py jira-db --action sync --urls "https://<site>.atlassian.net/browse/ABC-1 ABC-2" --yes

# Thử tay (không cần VPS)
curl -X POST -H "Authorization: Bearer <token>" -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/<owner>/<repo>/dispatches \
  -d '{"event_type":"jira_sync","client_payload":{"urls":["ABC-1"],"request_id":"manual1"}}'

# Chạy jira-sync trên máy (cần .env, chép từ .env.example; KHÔNG commit .env)
uv sync && uv run main.py jira-sync
```

## Không lộ nội dung
- Log và Job summary chỉ có số lượng `mới` / `đổi` / `như cũ` / `lỗi`: không key, không tiêu đề, mô tả, comment.
  Kết quả từng key ghi vào `jira.sync_run` (DB), nội dung vào `jira.issue`. `env.py` không log giá trị biến.
- URL gửi lên đọc từ file event (`GITHUB_EVENT_PATH`), không qua `env:` của bước (GitHub in `env:` ra log).
- gitlab-mr: `run-name` chỉ có `request_id`; payload (project, nhánh, tiêu đề) đọc từ file event; log + Job summary chỉ có
  `ok` / `lỗi`. Link MR, bước kiểm tra merge, commit, file, nhánh → `gh.result` (VPS đọc: `scripts/gh-result.py`).
- Token / URL DB là secret (mã hoá, GitHub tự che trong log). Chỉ trigger `repository_dispatch` (cần token có quyền repo);
  không có `pull_request` (fork không lấy được secret). `permissions: contents: read`.
- DB chỉ nhận TLS; role `jira_writer` chỉ SELECT / INSERT / UPDATE schema `jira` (không DELETE, không DDL).

## File
| File | Việc |
|---|---|
| `main.py` | điểm vào: `uv run main.py jira-sync`, `uv run main.py gitlab-mr` |
| `gitlab_mr.py` | GitLab API: create / merge (dev, develop) / close (đúng iid + nhánh) / info / list (MR đang mở của tôi, bảng Telegram) → ghi `gh.result` (theo `request_id`), Telegram 1 tin |
| `jira_sync.py` | Jira REST (`/rest/api/2/issue`, comment, `/rest/api/3/search/jql` khi có `JIRA_JQL`) → upsert `jira.issue`, ghi `jira.sync_run` (kết quả từng key, theo `request_id`) |
| `env.py` | đọc biến (secret trên Actions, `.env` khi chạy máy) |
| `logs.py`, `paths.py` | log loguru ra `logs/` (không commit) |
| `pyproject.toml`, `uv.lock`, `.python-version` | Python 3.13 + thư viện (workflow chạy `uv sync --frozen`) |
| `.env.example` | mẫu biến khi chạy máy |

Bảng DB do VPS tạo (`jira-db --action init`, Terraform `.share/infra/neon`). Markdown lưu giống `jira-<KEY>.md` cũ.

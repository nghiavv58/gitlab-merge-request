# hdc-github-actions

Repo GitHub **PRIVATE** chạy 2 workflow cho VPS HDC. Nguồn: `.share/github/` (sửa ở đó, rồi đẩy lại lên repo).

| Workflow | Event (`repository_dispatch`) | Việc | Gọi từ VPS |
|---|---|---|---|
| `.github/workflows/jira-sync.yml` | `jira_sync` | Lấy issue Jira → ghi Postgres Neon (schema `jira`) | `uv run main.py jira-db --action sync --urls "…"` (`.share/tests/python`) |
| `.github/workflows/gitlab-mr.yml` | `gitlab_mr` | Tạo / merge / xem MR GitLab | `.share/scripts/mr-create.sh`, `mr-merge.sh`, `mr-info.sh` |

**Repo phải để private**: log Actions của repo public ai cũng xem được. `jira-db --action sync` từ chối gửi tới repo public.

## Cài đặt (1 lần)
1. Tạo repo private trên GitHub (vd `nghiavv58/hdc-github-actions`), rồi đẩy nguyên thư mục này lên `main`:
   ```bash
   cd github            # thư mục vừa tải về
   git init -b main && git add -A && git commit -m "hdc-github-actions"
   git remote add origin https://github.com/nghiavv58/hdc-github-actions.git
   git push -u origin main
   ```
2. Settings → Secrets and variables → Actions → **Secrets**:

   | Secret | Workflow | Giá trị |
   |---|---|---|
   | `JIRA_SERVER` | jira-sync | `https://keisapo-team.atlassian.net` |
   | `JIRA_EMAIL` | jira-sync | email tài khoản Jira |
   | `JIRA_API_TOKEN` | jira-sync | id.atlassian.com → Security → API tokens |
   | `NEON_JIRA_WRITER_URL` | jira-sync | `NEON_JIRA_WRITER_URL` trong `.share/secrets/env/neon-jira.env` |
   | `GITLAB_TOKEN` | gitlab-mr | GitLab PAT scope `api` (nếu chuyển gitlab-mr sang repo này) |
   | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | gitlab-mr | tuỳ chọn (tin báo MR) |
3. Token cho VPS gửi dispatch: fine-grained, chỉ repo này, **Contents: Read and write**, **Actions: Read**.
   - jira-sync: `.share/secrets/env/github-jira.env` → `GITHUB_JIRA_REPO=<owner>/<repo>`, `GITHUB_JIRA_TOKEN=…`
     (mẫu `github-jira.env.example`).
   - gitlab-mr (nếu chuyển từ `nghiavv58/gitlab-merge-request`, repo đó đang public): `.share/secrets/env/github-mr.env`
     → `GITHUB_MR_REPO=<owner>/<repo>` (+ token có quyền repo này).

## Chạy
```bash
# VPS (.share/tests/python): gửi URL → workflow → DB → tasks/<KEY>/jira-<KEY>.md
uv run main.py jira-db --action sync --urls "https://keisapo-team.atlassian.net/browse/MB-2837 MRAG-1939" --yes

# Thử tay (không cần VPS)
curl -X POST -H "Authorization: Bearer <token>" -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/<owner>/<repo>/dispatches \
  -d '{"event_type":"jira_sync","client_payload":{"urls":["MB-2837"],"request_id":"manual1"}}'

# Chạy jira-sync trên máy (cần .env, chép từ .env.example; KHÔNG commit .env)
uv sync && uv run main.py jira-sync
```

## Không lộ nội dung
- Log và Job summary chỉ có key + `mới` / `đổi` / `như cũ` / `lỗi` (lỗi chỉ ghi mã HTTP / loại lỗi), không có tiêu đề,
  mô tả, comment. Nội dung chỉ nằm trong DB Neon. `env.py` không log giá trị biến.
- Token / URL DB là secret (mã hoá, GitHub tự che trong log). Chỉ trigger `repository_dispatch` (cần token có quyền repo);
  không có `pull_request` (fork không lấy được secret). `permissions: contents: read`.
- DB chỉ nhận TLS; role `jira_writer` chỉ SELECT / INSERT / UPDATE schema `jira` (không DELETE, không DDL).

## File
| File | Việc |
|---|---|
| `main.py` | điểm vào: `uv run main.py jira-sync` |
| `jira_sync.py` | Jira REST (`/rest/api/2/issue`, comment, `/rest/api/3/search/jql` khi có `JIRA_JQL`) → upsert `jira.issue`, ghi `jira.sync_run`; in `SYNC_JSON=` cho VPS |
| `env.py` | đọc biến (secret trên Actions, `.env` khi chạy máy) |
| `logs.py`, `paths.py` | log loguru ra `logs/` (không commit) |
| `pyproject.toml`, `uv.lock`, `.python-version` | Python 3.13 + thư viện (workflow chạy `uv sync --frozen`) |
| `.env.example` | mẫu biến khi chạy máy |

Bảng DB do VPS tạo (`jira-db --action init`, Terraform `.share/infra/neon`). Markdown lưu giống `jira-<KEY>.md` cũ.

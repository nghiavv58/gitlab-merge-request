"""Lấy issue Jira → ghi vào Postgres Neon (schema jira). `uv run main.py jira-sync` (.github/workflows/jira-sync.yml).

Chạy bằng repository_dispatch jira_sync (VPS: `jira-db --action sync --urls …`): URL / key đọc từ file event
(GITHUB_EVENT_PATH → client_payload.urls), KHÔNG qua env (GitHub in env của bước ra log). Repo có thể public nên
log / Job summary CHỈ có số lượng (không key, không nội dung); kết quả từng key ghi vào jira.sync_run.detail
(request_id = client_payload.request_id), VPS đọc từ DB.

Env (secret / variable của repo GitHub, không in ra log):
  JIRA_SERVER            https://<site>.atlassian.net
  JIRA_EMAIL, JIRA_API_TOKEN   tài khoản Jira (API token: id.atlassian.com → Security → API tokens)
  NEON_JIRA_WRITER_URL   postgresql://jira_writer:…@…/jira?sslmode=require (role chỉ ghi được schema jira)
  JIRA_JQL               (tuỳ chọn) JQL chọn issue, vd `assignee = currentUser() AND updated >= -14d`
  JIRA_KEYS              (tuỳ chọn) key / URL Jira, cách nhau bởi dấu phẩy / khoảng trắng / xuống dòng
  JIRA_MAX               (tuỳ chọn) tối đa số issue mỗi lần (mặc định 200)

Log và Job summary CHỈ có số lượng (mới / đổi / như cũ / lỗi): không key, không tiêu đề, mô tả, comment. Nội dung chỉ nằm trong DB. Bảng do `jira-db --action init` (VPS) tạo; role writer không có DDL.
Markdown giống tasks/<KEY>/jira-<KEY>.md trước đây (temp/main_jira_folder.py): VPS đọc cột `markdown`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

import httpx
import psycopg2
from loguru import logger
from psycopg2.extras import Json

import env

KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")   # định dạng key Jira (cấu trúc), lấy cả từ URL …/browse/KEY
FIELDS = "summary,status,issuetype,priority,assignee,reporter,labels,created,updated,description,project,environment"


def keys_from(text: str) -> list[str]:
    return list(dict.fromkeys(KEY_RE.findall(text or "")))


class Jira:
    def __init__(self, server: str, email: str, token: str):
        self.server = server.rstrip("/")
        self.http = httpx.Client(base_url=self.server, auth=(email, token), timeout=60,
                                 headers={"Accept": "application/json"})

    def get(self, path: str, **params) -> dict:
        r = self.http.get(path, params=params)
        if r.status_code >= 400:
            # chỉ mã lỗi: thân lỗi có thể chứa nội dung issue / tên người
            raise RuntimeError(f"Jira {path.split('?')[0]} → HTTP {r.status_code}")
        return r.json()

    def search(self, jql: str, limit: int) -> list[str]:
        keys: list[str] = []
        token = None
        while len(keys) < limit:
            params = {"jql": jql, "fields": "summary", "maxResults": min(100, limit - len(keys))}
            if token:
                params["nextPageToken"] = token
            data = self.get("/rest/api/3/search/jql", **params)
            keys += [i["key"] for i in data.get("issues", [])]
            token = data.get("nextPageToken")
            if not token:
                break
        return keys

    def issue(self, key: str) -> dict:
        return self.get(f"/rest/api/2/issue/{key}", fields=FIELDS)

    def comments(self, key: str) -> list[dict]:
        out: list[dict] = []
        start = 0
        while True:
            data = self.get(f"/rest/api/2/issue/{key}/comment", startAt=start, maxResults=100, orderBy="created")
            page = data.get("comments", [])
            out += page
            start += len(page)
            if not page or start >= data.get("total", 0):
                return out


def name(person: dict | None) -> str:
    return (person or {}).get("displayName") or ""


def markdown(server: str, issue: dict, comments: list[dict]) -> str:
    f = issue["fields"]
    text = (f"# {issue['key']}\n\n"
            f"**Link:** {server}/browse/{issue['key']}\n\n"
            f"**Tiêu đề:** {f.get('summary') or ''}\n\n"
            f"**Mô tả:**\n\n{f.get('description') or 'Không có mô tả'}\n")
    if (f.get("environment") or "").strip():   # vài ticket (vd MRAG-2004) ghi mô tả ở trường Environment
        text += f"\n**Environment:**\n\n{f['environment'].strip()}\n"
    if comments:
        lines = ["", f"**Comments ({len(comments)}):**", ""]
        for i, c in enumerate(comments, start=1):
            created, updated = c.get("created", ""), c.get("updated", "")
            lines.append(f"## #{i} - {name(c.get('author')) or 'Unknown'}")
            lines.append(f"- **Thời gian tạo:** {created}")
            if updated and updated != created:
                lines.append(f"- **Cập nhật lần cuối:** {updated}")
            lines += ["", (c.get("body") or "").strip(), "", "---", ""]
        text += "\n".join(lines)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def row(server: str, issue: dict, comments: list[dict]) -> dict:
    f = issue["fields"]
    md = markdown(server, issue, comments)
    return {
        "key": issue["key"], "url": f"{server}/browse/{issue['key']}",
        "project": (f.get("project") or {}).get("key"), "summary": f.get("summary"),
        "status": (f.get("status") or {}).get("name"), "issue_type": (f.get("issuetype") or {}).get("name"),
        "priority": (f.get("priority") or {}).get("name"), "assignee": name(f.get("assignee")) or None,
        "reporter": name(f.get("reporter")) or None, "labels": f.get("labels") or [],
        "created_at": f.get("created"), "updated_at": f.get("updated"), "description": f.get("description"),
        "comments": Json([{"author": name(c.get("author")), "created": c.get("created"), "updated": c.get("updated"),
                           "body": c.get("body")} for c in comments]),
        "markdown": md, "content_hash": hashlib.sha256(md.encode()).hexdigest(),
    }


UPSERT = """
INSERT INTO jira.issue (key, url, project, summary, status, issue_type, priority, assignee, reporter, labels,
                        created_at, updated_at, description, comments, markdown, content_hash)
VALUES (%(key)s, %(url)s, %(project)s, %(summary)s, %(status)s, %(issue_type)s, %(priority)s, %(assignee)s,
        %(reporter)s, %(labels)s, %(created_at)s, %(updated_at)s, %(description)s, %(comments)s, %(markdown)s,
        %(content_hash)s)
ON CONFLICT (key) DO UPDATE SET
  url = EXCLUDED.url, project = EXCLUDED.project, summary = EXCLUDED.summary, status = EXCLUDED.status,
  issue_type = EXCLUDED.issue_type, priority = EXCLUDED.priority, assignee = EXCLUDED.assignee,
  reporter = EXCLUDED.reporter, labels = EXCLUDED.labels, created_at = EXCLUDED.created_at,
  updated_at = EXCLUDED.updated_at, description = EXCLUDED.description, comments = EXCLUDED.comments,
  markdown = EXCLUDED.markdown, content_hash = EXCLUDED.content_hash, fetched_at = now(),
  changed_at = CASE WHEN jira.issue.content_hash IS DISTINCT FROM EXCLUDED.content_hash
                    THEN now() ELSE jira.issue.changed_at END
"""


def summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def payload() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh).get("client_payload") or {}


def main() -> int:
    event = payload()
    request_id = str(event.get("request_id") or "")
    server = env.required("JIRA_SERVER")
    jira = Jira(server, env.required("JIRA_EMAIL"), env.required("JIRA_API_TOKEN"))
    jql, limit = env.optional("JIRA_JQL"), int(env.optional("JIRA_MAX", "200"))
    keys = keys_from(" ".join(event.get("urls") or []) + " " + env.optional("JIRA_KEYS"))
    if jql:
        keys += [k for k in jira.search(jql, limit) if k not in keys]
    keys = keys[:limit]
    logger.info(f"{len(keys)} issue")
    started = datetime.now(timezone.utc)

    conn = psycopg2.connect(env.required("NEON_JIRA_WRITER_URL"), connect_timeout=20)
    result: dict[str, str] = {}
    for key in keys:
        try:
            data = jira.issue(key)
            r = row(jira.server, data, jira.comments(key))
            with conn, conn.cursor() as cur:
                cur.execute("SELECT content_hash FROM jira.issue WHERE key = %s", (r["key"],))
                old = cur.fetchone()
                cur.execute(UPSERT, r)
            result[key] = "mới" if old is None else ("đổi" if old[0] != r["content_hash"] else "như cũ")
        except Exception as e:  # noqa: BLE001 - một issue lỗi không chặn issue khác
            result[key] = f"lỗi: {type(e).__name__}: {str(e)[:120]}"   # chỉ vào DB, không ra log
            logger.warning(f"1 issue lỗi ({type(e).__name__})")

    failed = [k for k, v in result.items() if v.startswith("lỗi")]
    counts = {s: sum(1 for v in result.values() if v == s) for s in ("mới", "đổi", "như cũ")}
    with conn, conn.cursor() as cur:
        cur.execute("INSERT INTO jira.sync_run (started_at, source, request_id, total, changed, failed, detail) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (started, os.environ.get("GITHUB_EVENT_NAME", "manual"), request_id or None, len(keys),
                     counts["mới"] + counts["đổi"], len(failed), Json(result)))
    conn.close()
    logger.info(json.dumps({"total": len(keys), **counts, "lỗi": len(failed)}, ensure_ascii=False))
    summary(["### Jira → Neon", "", f"{len(keys)} issue: {counts['mới']} mới, {counts['đổi']} đổi, "
             f"{counts['như cũ']} như cũ, {len(failed)} lỗi"])
    return 1 if failed else 0

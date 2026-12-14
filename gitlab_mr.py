"""Tạo / merge / xem MR GitLab. `uv run main.py gitlab-mr` (.github/workflows/gitlab-mr.yml, repository_dispatch gitlab_mr).

Payload (client_payload, đọc từ file event GITHUB_EVENT_PATH, KHÔNG qua env: GitHub in env của bước ra log):
  action        create | merge | close | info | list (mặc định create)
                list (05/12): CHỈ ĐỌC, mọi MR đang mở do chủ token tạo, ở mọi project (bảng MR trên Telegram)
                + recent_mrs (14/12): MR đã merge / close trong `recent_days` ngày (mặc định 30), VPS đồng bộ mr-<TASK>.json
  project       đường dẫn project GitLab (group/repo)
  source_branch, target_branch   (create, merge)
  title, assignee_id, remove_source_branch   (create)
  sha           (merge) commit VPS đã push: MR ở commit khác → không merge
  asked         (merge) true = người dùng yêu cầu merge đúng lần này; false → chỉ merge khi công tắc auto_dev
                (Neon gh.setting, bật / tắt từ VPS auto-dev.sh hoặc Telegram /autodev) đang "on"
  iid           (close) số MR cần đóng; phải là MR đang mở đúng source_branch → target_branch
  note          (close) lý do, ghi thành comment trên MR trước khi đóng (vd "conflict → thay bằng !5")
  query         (info) tên nhánh / chuỗi tìm; trống = mọi MR đang mở
  notify        (info) true = gửi Telegram
  request_id    VPS tìm kết quả theo id này

Repo có thể public → log và Job summary KHÔNG có project, nhánh, tiêu đề, link, file: chỉ "ok" / "lỗi".
Mọi chi tiết (mr_url, merge, mr_info, info, checks, summary markdown) ghi vào gh.result (Neon, role jira_writer,
secret NEON_JIRA_WRITER_URL); VPS (`.share/scripts/gh-result.py`, gọi từ gh-mr-lib.sh) đọc bằng role chỉ đọc.
Telegram (tuỳ chọn, secret TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID): 1 tin / run, vào nhóm riêng, không ra log.

Merge chỉ khi đích thuộc MERGE_TARGETS (env của workflow, dev,develop), (asked hoặc auto_dev = on), MR không Draft,
không conflict, đúng sha.
Close (05/12): chỉ đóng MR đang mở có đúng iid + nhánh nguồn + đích VPS gửi (tránh đóng nhầm); ghi comment lý do rồi
state_event=close. Không xoá nhánh, không đụng MR khác; mở lại được trên GitLab (Reopen).
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import psycopg2
from loguru import logger
from psycopg2.extras import Json

import env


class Stop(Exception):
    """Dừng run (lỗi / từ chối merge): lý do vào result["error"], không ra log."""


def esc(t) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def payload() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        raise SystemExit("thiếu GITHUB_EVENT_PATH")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh).get("client_payload") or {}


class Run:
    def __init__(self, p: dict):
        self.p = p
        self.action = (p.get("action") or "create").strip()
        self.src, self.dst = p.get("source_branch") or "", p.get("target_branch") or ""
        self.result: dict = {"action": self.action, "ok": False, "error": "", "mr_url": "", "merge": "",
                             "mr_info": [], "info": None, "checks": [], "tg_sent": False}
        self.summary: list[str] = []      # markdown chi tiết (lưu DB, không ghi Job summary)
        self.facts: dict = {}
        self.tg_lines: list[str] = []
        self.head = {"PRIVATE-TOKEN": env.required("GITLAB_TOKEN"), "Content-Type": "application/json"}
        self.api = ""

    # ---------- GitLab ----------
    def call(self, method: str, url: str, body=None):
        req = urllib.request.Request(url, method=method, headers=self.head,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def info(self, line: str) -> None:
        self.result["mr_info"].append(line)

    def open_mr(self) -> dict:
        q = urllib.parse.urlencode({"state": "opened", "source_branch": self.src, "target_branch": self.dst})
        code, found = self.call("GET", self.api + "/merge_requests?" + q)
        return found[0] if code == 200 and found else {}

    def describe(self, mr: dict) -> dict:
        """MR facts + file thay đổi (+/− dòng) → mr_info + summary (DB)."""
        iid = mr["iid"]
        _, full = self.call("GET", self.api + f"/merge_requests/{iid}")
        mr = full or mr
        commits = []
        for _ in range(5):   # MR mới "preparing" vài giây: danh sách commit trả về rỗng
            _, commits = self.call("GET", self.api + f"/merge_requests/{iid}/commits?per_page=100")
            if commits:
                break
            time.sleep(2)
        files, page = [], 1
        while page and page <= 10:   # /diffs: 100 file / trang, tối đa 1.000 file
            code, part = self.call("GET", self.api + f"/merge_requests/{iid}/diffs?per_page=100&page={page}")
            if code != 200 or not isinstance(part, list):
                break
            files += part
            page = page + 1 if len(part) == 100 else 0
        commits = commits if isinstance(commits, list) else []
        self.facts.update(iid=iid, title=mr.get("title", ""), url=mr.get("web_url", ""), commits=len(commits))
        self.info(f"!{iid} {mr.get('title', '')}")
        self.info(f"{self.src} → {self.dst} | state={mr.get('state')} draft={bool(mr.get('draft'))} "
                  f"merge_status={mr.get('detailed_merge_status')} conflicts={bool(mr.get('has_conflicts'))} "
                  f"commits={len(commits)} files={len(files)}")
        self.summary.extend([f"## !{iid} {mr.get('title', '')}", "", f"[{mr.get('web_url')}]({mr.get('web_url')})", "",
                             "| | |", "|---|---|", f"| Nhánh | `{self.src}` → `{self.dst}` |",
                             f"| Trạng thái | {mr.get('state')}{' (Draft)' if mr.get('draft') else ''} |",
                             f"| Merge status | `{mr.get('detailed_merge_status')}` |",
                             f"| Conflict | {'có' if mr.get('has_conflicts') else 'không'} |",
                             f"| Commit | {len(commits)} |", f"| File thay đổi | {len(files)} |", ""])
        if commits:
            self.summary.append("### Commit")
            self.summary.extend(f"- `{c.get('short_id')}` {c.get('title', '')}" for c in reversed(commits))
            self.summary.append("")
        if files:
            self.summary.extend(["### File thay đổi", "", "| File | Loại | + | − |", "|---|---|---:|---:|"])
            for f in files:
                lines = (f.get("diff") or "").splitlines()
                add = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
                rem = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
                kind = ("mới" if f.get("new_file") else "xoá" if f.get("deleted_file")
                        else "đổi tên" if f.get("renamed_file") else "sửa")
                name = f.get("new_path") or f.get("old_path")
                if f.get("renamed_file"):
                    name = f"{f.get('old_path')} → {f.get('new_path')}"
                self.info(f"  {kind:7} +{add:<5} -{rem:<5} {name}")
                self.summary.append(f"| `{name}` | {kind} | {add} | {rem} |")
            self.summary.append("")
        return mr

    def done(self, mr: dict) -> None:
        self.result["mr_url"] = mr.get("web_url", "")

    def check(self, ok: bool, name: str, detail: str) -> None:
        self.result["checks"].append({"ok": ok, "name": name, "detail": detail})
        self.info(f"{'✅' if ok else '❌'} {name}: {detail}")
        if not ok:
            raise Stop(f"{self.action} refused: {name}: {detail}")

    # ---------- actions ----------
    def create(self) -> str:
        p = self.p
        title = str(p.get("title") or self.src)
        if self.dst == "main" and not title.startswith("Draft:"):
            title = "Draft: " + title          # MR vào main luôn là Draft
        body = {"source_branch": self.src, "target_branch": self.dst, "title": title,
                "remove_source_branch": bool(p.get("remove_source_branch"))}
        if str(p.get("assignee_id") or "").isdigit():
            body["assignee_id"] = int(p["assignee_id"])
        code, mr = self.call("POST", self.api + "/merge_requests", body)
        existed = code == 409
        if existed:   # đã có MR mở source → target
            mr = self.open_mr()
            self.info("MR đã có sẵn")
            self.summary.append("_MR đã có sẵn: không tạo mới._\n")
        if not mr.get("web_url"):
            raise Stop(f"GitLab HTTP {code}: {mr.get('message') or mr}")
        self.done(self.describe(mr))
        return ("ℹ️ <b>MR đã có sẵn</b>" if existed else
                f"🆕 <b>Đã tạo MR</b>{' (Draft)' if title.startswith('Draft:') else ''}")

    def merge(self) -> str:
        allowed = [t.strip() for t in env.optional("MERGE_TARGETS", "dev,develop").split(",") if t.strip()]
        dst = self.dst
        # 1. chỉ nhánh test (dev / develop): staging, main merge tay
        self.check(dst in allowed, "Nhánh đích được phép",
                   f"{dst} thuộc {allowed}" if dst in allowed else f"{dst} không thuộc {allowed} (staging / main merge tay)")
        # 2. người dùng yêu cầu lần này, hoặc công tắc auto_dev (Neon) đang bật; không đọc được DB → coi như tắt
        asked = self.p.get("asked") is True
        switch = "người dùng yêu cầu lần này" if asked else auto_dev()
        self.check(asked or switch == "on", "Được phép merge",
                   switch if asked else "auto_dev = on (công tắc trong DB)" if switch == "on" else
                   f"auto_dev = {switch}: chỉ merge khi người dùng yêu cầu (bật: /autodev trên Telegram)")
        # 3. có MR đang mở source → target
        mr = self.open_mr()
        self.check(bool(mr), "Có MR đang mở", f"!{mr['iid']}" if mr else f"không có MR mở {self.src} → {dst}")
        mr = self.describe(mr)
        # 4. không Draft
        draft = bool(mr.get("draft") or mr.get("work_in_progress"))
        self.check(not draft, "Không phải Draft", "Draft" if draft else "MR thường")
        # 5. không conflict
        self.check(not mr.get("has_conflicts"), "Không conflict",
                   f"conflict với {dst}" if mr.get("has_conflicts") else f"merge sạch vào {dst}")
        # 6. đúng commit VPS đã push (push xen giữa → không merge code chưa test)
        sha = str(self.p.get("sha") or "").strip()
        same = not sha or str(mr.get("sha") or "").startswith(sha)
        self.check(same, "Đúng commit đã push",
                   "không gửi sha (bỏ qua)" if not sha else f"{sha[:8]}" if same else
                   f"MR ở {str(mr.get('sha', ''))[:8]}, không phải {sha[:8]} (có push mới xen giữa)")
        # 7. GitLab tính mergeability nền sau push: chờ ≤ 60 s
        status = ""
        for _ in range(12):
            status = mr.get("detailed_merge_status") or ""
            if status not in ("checking", "unchecked", "preparing", "approvals_syncing"):
                break
            time.sleep(5)
            _, mr = self.call("GET", self.api + f"/merge_requests/{mr['iid']}")
        # 8. mergeable → merge; pipeline đang chạy / phải đạt → auto-merge; khác → từ chối
        body = {"sha": mr["sha"], "should_remove_source_branch": False}   # giữ nhánh nguồn
        if status in ("ci_still_running", "ci_must_pass"):
            body["auto_merge"] = True
            self.check(True, "Trạng thái merge", f"{status}: bật auto-merge (GitLab merge khi pipeline đạt)")
        else:
            self.check(status == "mergeable", "Trạng thái merge",
                       "mergeable" if status == "mergeable" else f"{status}: GitLab chưa cho merge")
        code, out = self.call("PUT", self.api + f"/merge_requests/{mr['iid']}/merge", body)
        self.check(code == 200, "GitLab merge", "OK" if code == 200 else f"HTTP {code}: {out.get('message') or out}")
        state = "merged" if out.get("state") == "merged" else "auto_merge"
        self.summary.append(f"\n**{'✅ Đã merge' if state == 'merged' else '⏳ Auto-merge: chờ pipeline'}**")
        self.done(out)
        self.result["merge"] = state
        return "✅ <b>Đã merge</b>" if state == "merged" else "⏳ <b>Auto-merge</b>: GitLab merge khi pipeline đạt"

    def close(self) -> str:
        iid = str(self.p.get("iid") or "").strip().lstrip("!")
        # 1. có số MR
        self.check(iid.isdigit(), "Có số MR", f"!{iid}" if iid.isdigit() else "thiếu iid")
        code, mr = self.call("GET", self.api + f"/merge_requests/{iid}")
        # 2. MR tồn tại
        self.check(code == 200 and bool(mr.get("iid")), "MR tồn tại", f"!{iid}" if code == 200 else f"HTTP {code}")
        # 3. đúng nhánh nguồn → đích (VPS gửi): không đóng nhầm MR khác
        same = mr.get("source_branch") == self.src and mr.get("target_branch") == self.dst
        self.check(same, "Đúng nhánh", f"{self.src} → {self.dst}" if same else
                   f"!{iid} là {mr.get('source_branch')} → {mr.get('target_branch')}, không phải {self.src} → {self.dst}")
        mr = self.describe(mr)
        # 4. đang mở (đã đóng / đã merge thì không làm gì)
        state = mr.get("state")
        self.check(state == "opened", "Đang mở", "opened" if state == "opened" else f"state={state}: không cần đóng")
        # 5. comment lý do (lỗi comment không chặn việc đóng)
        note = str(self.p.get("note") or "").strip()
        if note:
            c, _ = self.call("POST", self.api + f"/merge_requests/{iid}/notes", {"body": note[:2000]})
            self.info(f"comment: {'OK' if c in (200, 201) else f'HTTP {c}'}")
        # 6. đóng
        code, out = self.call("PUT", self.api + f"/merge_requests/{iid}", {"state_event": "close"})
        closed = code == 200 and out.get("state") == "closed"
        self.check(closed, "GitLab close", "closed" if closed else f"HTTP {code}: {out.get('message') or out.get('state')}")
        self.summary.append("\n**🚫 Đã đóng MR**" + (f": {note}" if note else ""))
        self.done(out)
        self.result["merge"] = "closed"
        if note:
            self.tg_lines.append(f"📝 {esc(note[:300])}")
        return "🚫 <b>Đã đóng MR</b>"

    def list_action(self) -> str:
        """Chỉ đọc (GET): mọi MR đang mở do chủ GITLAB_TOKEN tạo, mọi project (scope=created_by_me)."""
        rows, page = [], 1
        while page and page <= 5:
            code, part = self.call("GET", self.api + "/merge_requests?" + urllib.parse.urlencode(
                {"scope": "created_by_me", "state": "opened", "per_page": 100, "page": page, "order_by": "updated_at"}))
            if code != 200 or not isinstance(part, list):
                raise Stop(f"GitLab HTTP {code}")
            for m in part:
                url = m.get("web_url") or ""
                rows.append({"iid": m["iid"], "project": url.split("://", 1)[-1].split("/", 1)[-1].split("/-/")[0],
                             "source": m["source_branch"], "target": m["target_branch"], "title": m.get("title", ""),
                             "draft": bool(m.get("draft")), "merge_status": m.get("detailed_merge_status"),
                             "conflicts": bool(m.get("has_conflicts")), "updated": (m.get("updated_at") or "")[:16],
                             "url": url})
            page = page + 1 if len(part) == 100 else 0
        # 14/12: thêm MR đã merge / close trong `recent_days` ngày (mặc định 30) để VPS đồng bộ tài liệu MR của task
        # (merge / close làm tay trên GitLab mà AI không biết).
        days = int(self.p.get("recent_days") or 30)
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
        recent = []
        for state in ("merged", "closed"):
            page = 1
            while page and page <= 3:
                code, part = self.call("GET", self.api + "/merge_requests?" + urllib.parse.urlencode(
                    {"scope": "created_by_me", "state": state, "updated_after": since, "per_page": 100, "page": page,
                     "order_by": "updated_at"}))
                if code != 200 or not isinstance(part, list):
                    raise Stop(f"GitLab HTTP {code}")
                for m in part:
                    url = m.get("web_url") or ""
                    recent.append({"iid": m["iid"], "project": url.split("://", 1)[-1].split("/", 1)[-1].split("/-/")[0],
                                   "source": m["source_branch"], "target": m["target_branch"], "state": state,
                                   "at": ((m.get("merged_at") if state == "merged" else m.get("closed_at"))
                                          or m.get("updated_at") or "")[:16], "url": url})
                page = page + 1 if len(part) == 100 else 0
        self.result["info"] = {"query": "created_by_me", "branches": [], "open_mrs": rows, "recent_mrs": recent}
        self.info(f"{len(rows)} MR đang mở, {len(recent)} MR merge / close trong {days} ngày")
        return f"📋 {len(rows)} MR đang mở"

    def info_action(self) -> str:
        """Chỉ đọc (GET): nhánh khớp query, MR đã merge của nhánh, MR đang mở."""
        query = str(self.p.get("query") or "").strip()
        q = query.lower()

        def mr_row(m):
            return {"iid": m["iid"], "source": m["source_branch"], "target": m["target_branch"],
                    "title": m.get("title", ""), "state": m.get("state"), "draft": bool(m.get("draft")),
                    "merge_status": m.get("detailed_merge_status"), "conflicts": bool(m.get("has_conflicts")),
                    "author": (m.get("author") or {}).get("username"), "updated": (m.get("updated_at") or "")[:16],
                    "merged_at": (m.get("merged_at") or "")[:16], "url": m.get("web_url")}

        _, opened = self.call("GET", self.api + "/merge_requests?state=opened&per_page=100&order_by=updated_at")
        opened = [mr_row(m) for m in (opened if isinstance(opened, list) else [])
                  if not q or q in m["source_branch"].lower() or q in (m.get("title") or "").lower()]
        branches = []
        if query:
            _, found = self.call("GET", self.api + "/repository/branches?per_page=100&search=" + urllib.parse.quote(query))
            for b in (found if isinstance(found, list) else [])[:30]:
                c = b.get("commit") or {}
                _, merged = self.call("GET", self.api + "/merge_requests?state=merged&per_page=50&source_branch="
                                      + urllib.parse.quote(b["name"]))
                branches.append({"name": b["name"], "commit": c.get("short_id"), "date": (c.get("committed_date") or "")[:16],
                                 "title": c.get("title", ""), "merged_into_default": bool(b.get("merged")),
                                 "merged_mrs": [mr_row(m) for m in (merged if isinstance(merged, list) else [])],
                                 "open_mrs": [m for m in opened if m["source"] == b["name"]]})
        self.info(f"project {self.p['project']} | query '{query or '*'}' | {len(branches)} nhánh, {len(opened)} MR đang mở")
        for b in branches:
            done_to = ", ".join(f"{m['target']} !{m['iid']} ({m['merged_at']})" for m in b["merged_mrs"]) or "—"
            open_to = ", ".join(f"{m['target']} !{m['iid']}{' Draft' if m['draft'] else ''}" for m in b["open_mrs"]) or "—"
            self.info(f"  nhánh {b['name']} @{b['commit']} {b['date']} | đã merge: {done_to} | đang mở: {open_to}")
        for m in opened:
            self.info(f"  MR !{m['iid']} {m['source']} → {m['target']} | draft={m['draft']} status={m['merge_status']} "
                      f"conflicts={m['conflicts']} | {m['updated']} | {m['url']}")
        self.result["info"] = {"query": query, "branches": branches, "open_mrs": opened}
        self.tg_lines += [f"🌿 <code>{esc(b['name'])}</code>: đã merge "
                          f"{esc(', '.join(m['target'] + ' !' + str(m['iid']) for m in b['merged_mrs']) or '—')}"
                          for b in branches[:10]]
        self.tg_lines += [f'🔀 <a href="{esc(m["url"])}">!{m["iid"]}</a> {esc(m["source"])} → {esc(m["target"])}'
                          f"{' Draft' if m['draft'] else ''} <code>{esc(m['merge_status'])}</code>" for m in opened[:15]]
        return f"🔎 <b>{esc(query or 'MR đang mở')}</b>: {len(branches)} nhánh, {len(opened)} MR đang mở"

    # ---------- Telegram ----------
    def notify(self, outcome: str) -> None:
        """1 tin Telegram (HTML) / run. Không bao giờ làm run lỗi, không in token, không in nội dung ra log."""
        token, chat = env.optional("TELEGRAM_BOT_TOKEN"), env.optional("TELEGRAM_CHAT_ID")
        if not token or not chat or (self.action in ("info", "list") and not self.p.get("notify")):
            return
        lines = [outcome, f"📦 <b>{esc(str(self.p.get('project') or '').split('/')[-1])}</b>"]
        if self.src or self.dst:
            lines.append(f"🌿 <code>{esc(self.src)}</code> → <code>{esc(self.dst)}</code>")
        if self.facts.get("iid"):
            lines.append(f'🔀 <a href="{esc(self.facts["url"])}">!{self.facts["iid"]}</a> {esc(self.facts.get("title", ""))}')
        bad = [c for c in self.result["checks"] if not c["ok"]]
        if bad:
            lines.append(f"❌ <b>{esc(bad[0]['name'])}</b>: {esc(bad[0]['detail'])}")
        lines += self.tg_lines
        run = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', '')}"
               f"/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}")
        lines += ["", f'⚙️ <a href="{esc(run)}">GitHub run</a>']
        fields = {"chat_id": chat, "text": "\n".join(lines)[:4000], "parse_mode": "HTML", "disable_web_page_preview": "true"}
        # 05/12: nút bấm to (link !iid nhỏ, khó bấm trên điện thoại): mở MR / MR đang mở (info) / GitHub run
        buttons = []
        if self.facts.get("url"):
            buttons.append([{"text": f"🔀 Mở MR !{self.facts['iid']} trên GitLab", "url": self.facts["url"]}])
        if self.action == "info":
            buttons += [[{"text": f"🔀 !{m['iid']} → {m['target']}"[:60], "url": m["url"]}]
                        for m in (self.result.get("info") or {}).get("open_mrs", [])[:8] if m.get("url")]
        if not self.facts.get("url") and self.p.get("project"):
            web = env.optional("GITLAB_WEB", "https://gitlab.com")
            buttons.append([{"text": "🦊 MR đang mở trên GitLab", "url": f"{web}/{self.p['project']}/-/merge_requests"}])
        buttons.append([{"text": "⚙️ GitHub run", "url": run}])
        fields["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        if env.optional("TELEGRAM_THREAD_ID"):
            fields["message_thread_id"] = env.optional("TELEGRAM_THREAD_ID")
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                                        data=urllib.parse.urlencode(fields).encode(), timeout=15) as r:
                self.result["tg_sent"] = bool(json.load(r).get("ok"))
        except Exception as e:  # noqa: BLE001 - không in URL (có token)
            logger.warning(f"telegram: gửi lỗi ({type(e).__name__})")

    # ---------- run ----------
    def execute(self) -> None:
        p = self.p
        label = {"create": "Không tạo được MR", "merge": "Không merge", "close": "Không đóng MR",
                 "info": "Không đọc được", "list": "Không đọc được"}.get(self.action, self.action)
        try:
            need = (() if self.action == "list" else ("project",) if self.action == "info"
                    else ("project", "source_branch", "target_branch"))
            for k in need:
                if not str(p.get(k) or "").strip():
                    raise Stop(f"missing {k}")
            base = env.optional("GITLAB_API", "https://gitlab.com/api/v4")   # đổi chỉ khi chạy thử (GitLab giả)
            self.api = base if self.action == "list" else f"{base}/projects/" + urllib.parse.quote(p["project"], safe="")
            run = {"create": self.create, "merge": self.merge, "close": self.close,
                   "info": self.info_action, "list": self.list_action}.get(self.action)
            if run is None:
                raise Stop(f"unknown action {self.action}")
            outcome = run()
            self.result["ok"] = True
        except Stop as e:
            self.result["error"] = str(e)
            outcome = f"❌ <b>{label}</b>" + ("" if self.result["checks"] else f": {esc(str(e)[:300])}")
            self.summary.append(f"\n**❌ {e}**")
        self.notify(outcome)
        self.result["summary"] = "\n".join(self.summary)


def auto_dev() -> str:
    """Công tắc auto_dev trong gh.setting ("on" / "off"); lỗi DB → "không đọc được DB" (coi như tắt)."""
    try:
        conn = psycopg2.connect(env.required("NEON_JIRA_WRITER_URL"), connect_timeout=20)
        with conn, conn.cursor() as cur:
            cur.execute("SELECT value FROM gh.setting WHERE key = 'auto_dev'")
            row = cur.fetchone()
        conn.close()
        return (row[0] if row else "off")
    except Exception as e:  # noqa: BLE001
        return f"không đọc được DB ({type(e).__name__})"


def save(request_id: str, result: dict) -> None:
    conn = psycopg2.connect(env.required("NEON_JIRA_WRITER_URL"), connect_timeout=20)
    with conn, conn.cursor() as cur:
        cur.execute("INSERT INTO gh.result (request_id, workflow, ok, data) VALUES (%s, %s, %s, %s)",
                    (request_id, "gitlab-mr", result["ok"], Json(result)))
    conn.close()


def main() -> int:
    p = payload()
    request_id = str(p.get("request_id") or "").strip()
    if not request_id:
        logger.error("thiếu request_id")
        return 1
    r = Run(p)
    r.execute()
    try:
        save(request_id, r.result)
    except Exception as e:  # noqa: BLE001
        logger.error(f"ghi DB lỗi ({type(e).__name__})")
        return 1
    ok = r.result["ok"]
    (logger.info if ok else logger.warning)(f"{r.action}: {'ok' if ok else 'lỗi'} (chi tiết trong DB)")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"### GitLab MR\n\n{r.action}: {'✅ ok' if ok else '❌ lỗi'} (chi tiết trong DB)\n")
    return 0 if ok else 1

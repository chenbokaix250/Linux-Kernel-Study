#!/usr/bin/env python3
"""Single-writer Linux-Kernel-Study producer. Run in a dedicated checkout."""
import argparse, datetime, fcntl, json, os, pathlib, re, subprocess, sys

P = pathlib.Path
TAG = "v6.12.121"
INDEX = ("README.md", "progress.md", "ROADMAP.md", "DELIVERY_PLAN.md")
REMOTE = re.compile(r"^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)chenbokaix250/Linux-Kernel-Study(?:\.git)?$")
ID = re.compile(r"\d{3}-[ABC]")
LABEL = dict(A="架构与数据结构", B="源码、并发与异常", C="工程实验")

def run(args, cwd=None, timeout=120, **kw):
    return subprocess.run(args, cwd=cwd, timeout=timeout, check=True, text=True, **kw)

def git(repo, *args):
    return run(["git", *args], cwd=repo, stdout=subprocess.PIPE).stdout.strip()

def read(path):
    return path.read_text(encoding="utf-8")

def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)

def stamp():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")

def plan_rows(plan):
    rows = {}
    for line in plan.splitlines():
        if re.match(r"^\| \d{3} \|", line):
            cols = [x.strip() for x in line.split("|")[1:-1]]
            if len(cols) != 5 or cols[0] in rows:
                raise ValueError("invalid/duplicate plan row")
            rows[cols[0]] = (line, cols)
    if len(rows) != 180:
        raise ValueError(f"expected 180 topics, found {len(rows)}")
    return rows

def articles(repo):
    found = {}
    for p in repo.glob("[0-9][0-9]-*/Day-*-*.md"):
        m = re.match(r"Day-(\d{3}-[ABC])-.*\.md$", p.name)
        if not m:
            continue
        if p.is_symlink() or m[1] in found:
            raise ValueError(f"duplicate or symlink: {p}")
        found[m[1]] = p.relative_to(repo).as_posix()
    return found

def choose(rows, found, hint):
    keys = [f"{num}-{part}" for num in sorted(rows) for part in "ABC"]
    # Complete the currently active parent first, then return to earliest missing ID.
    if hint and hint[:3] in rows and hint not in found:
        same = [x for x in keys if x[:3] == hint[:3] and x not in found]
        if same:
            return same[0]
    return next((x for x in keys if x not in found), None)

def count_han(doc):
    doc = re.sub(r"```[\s\S]*?```", "", doc)
    doc = re.sub(r"\[[^\]]*\]\([^)]*\)", "", doc)
    return len(re.findall(r"[\u3400-\u9fff]", doc))

def replace_unique(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"non-unique index anchor: {old[:100]}")
    return text.replace(old, new, 1)

def set_readme_row(text, key, row):
    matches = re.findall(rf"^\| {re.escape(key)} \|.*$", text, re.M)
    if matches:
        return replace_unique(text, matches[0], row)
    last = [x for x in text.splitlines() if re.match(r"^\| \d{3}(?:-[ABC])? \|", x)][-1]
    return replace_unique(text, last, last + "\n" + row)

def index_changes(repo, rows, found, key, rel, n):
    num, part = key.split("-")
    topic = rows[num][1][1]
    label = topic + "：" + LABEL[part]
    updated = dict(found, **{key: rel})
    next_id = choose(rows, updated, f"{num}-A")
    # choose() ignores hint when A already exists; finish remaining siblings explicitly.
    next_id = next((f"{num}-{x}" for x in "ABC" if f"{num}-{x}" not in updated), next_id)
    if next_id is None:
        next_label = "全部深化正文已归档，转最终验收"
    else:
        next_label = next_id + "，" + rows[next_id[:3]][1][1] + "：" + LABEL[next_id[-1]]
    texts = {f: read(repo/f) for f in INDEX}
    texts["README.md"] = set_readme_row(texts["README.md"], key, f"| {key} | [{label}]({rel}) | 正文已交付，实验待执行 |")
    if next_id:
        texts["README.md"] = set_readme_row(texts["README.md"], next_id, f"| {next_id} | {next_label.split('，',1)[1]} | 下一课 |")
    old = re.findall(r"^- 下一编号：.*$", texts["progress.md"], re.M)
    if len(old) != 1:
        raise ValueError("progress requires a unique next-ID marker")
    note = f"- {stamp()}：Day {key} [正文]({rel}) 已归档；{n} 个中文汉字，固定标签源码 SHA 已核验，实验待执行。正文提交 SHA 通过 git log -- {rel} 查询（正文与索引原子提交）。"
    texts["progress.md"] = replace_unique(texts["progress.md"], old[0], note + "\n- 下一编号：" + next_label + "。")
    roadmap = texts["ROADMAP.md"]
    child = re.findall(rf"^  - \[[ x]\] {key} .*$", roadmap, re.M)
    new_child = f"  - [x] {key} [{LABEL[part]}]({rel})（正文已提交，实验待执行）"
    if child:
        roadmap = replace_unique(roadmap, child[0], new_child)
    else:
        parent = re.search(rf"^- \[[ x]\] {num} .*$(?:\n  - \[[ x]\] {num}-[ABC] .*$)*", roadmap, re.M)
        if not parent:
            roadmap = roadmap.rstrip() + f"\n\n- [ ] {num} {topic}\n{new_child}\n"
        else:
            roadmap = roadmap[:parent.end()] + "\n" + new_child + roadmap[parent.end():]
    if all(f"{num}-{x}" in updated for x in "ABC"):
        roadmap = re.sub(rf"^- \[ \] {num} ", f"- [x] {num} ", roadmap, count=1, flags=re.M)
    texts["ROADMAP.md"] = roadmap
    old_row, cols = rows[num]
    cols["ABC".index(part)+2] = f"[已归档]({rel})"
    plan = replace_unique(texts["DELIVERY_PLAN.md"], old_row, "| " + " | ".join(cols) + " |")
    note = f"- {stamp()} 独立生产交付：{key}（{n} 中文汉字），累计 {len(updated)}/540，余 {540-len(updated)}；下一篇 {next_label}。"
    texts["DELIVERY_PLAN.md"] = replace_unique(plan, "\n## 2. 倒排里程碑", "\n"+note+"\n\n## 2. 倒排里程碑")
    return texts, next_id

def validate_draft(draft, source, key, repo, found):
    for name, limit in (("manifest.json", 32_768), ("article.md", 150_000)):
        candidate = draft / name
        if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size > limit:
            raise ValueError("invalid draft file: " + name)
    data = json.loads(read(draft/"manifest.json"))
    rel = data["path"]
    if not re.fullmatch(r"[0-9]{2}-[A-Za-z0-9_-]+/Day-"+key+r"-[a-z0-9][a-z0-9-]*\.md", rel):
        raise ValueError("invalid article path")
    target = repo/rel
    if target.exists() or target.parent.is_symlink():
        raise ValueError("target already exists or unsafe parent")
    if (draft/"article.md").is_symlink():
        raise ValueError("symlink article")
    doc = read(draft/"article.md")
    n = count_han(doc)
    if not 4000 <= n <= 8000 or TAG not in doc or "ARM64" not in doc or key not in doc or "未" not in doc:
        raise ValueError(f"article gate failed: {n} Han characters")
    refs = data["sources"]
    if not 3 <= len(refs) <= 12 or len({r["path"] for r in refs}) != len(refs):
        raise ValueError("need 3–12 unique source files")
    for item in refs:
        path, sha = item["path"], item["sha"]
        if not re.fullmatch(r"[A-Za-z0-9_./+~-]+", path) or ".." in P(path).parts or path.startswith("/"):
            raise ValueError("invalid source path")
        actual = git(source, "rev-parse", TAG+":"+path)
        if actual != sha or git(source,"cat-file","-t",actual) != "blob" or path not in doc or sha not in doc:
            raise ValueError("source evidence mismatch: "+path)
    return rel, doc, n

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", type=P, required=True)
    ap.add_argument("--source", type=P, required=True)
    ap.add_argument("--state", type=P, required=True)
    ap.add_argument("--max-articles", type=int, default=1, choices=range(1, 7))
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--require-draft", action="store_true", help="Validate an existing draft; never invoke Codex.")
    ap.add_argument("--expected-base", help="Reject remote changes after a separately generated draft.")
    a = ap.parse_args()
    repo, src, state = (x.expanduser().resolve() for x in (a.repo,a.source,a.state))
    if repo == src or state.is_relative_to(repo) or state.is_relative_to(src):
        raise ValueError("state must be outside both repositories")
    state.mkdir(parents=True, exist_ok=True)
    lock = (state/"worker.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if not all(REMOTE.fullmatch(git(repo,"remote","get-url",*args,"origin")) for args in ((),("--push",))):
        raise ValueError("unexpected origin")
    if git(repo,"branch","--show-current") != "main" or git(repo,"status","--porcelain"):
        raise ValueError("dedicated main checkout must be clean; preserved edits require operator review")
    git(src,"rev-parse","--verify",TAG+"^{commit}")
    pending = state/"pending.json"
    for _ in range(a.max_articles):
        git(repo,"fetch","origin","main")
        head, upstream = git(repo,"rev-parse","HEAD"),git(repo,"rev-parse","origin/main")
        if a.expected_base and upstream != a.expected_base:
            raise ValueError("remote base changed since draft planning; do not publish")
        if pending.exists():
            saved = json.loads(read(pending))
            if head != saved["commit"] or git(repo,"merge-base",head,upstream) not in (head,upstream):
                raise ValueError("pending commit diverged; do not force-push")
            if git(repo,"merge-base",head,upstream) != head:
                git(repo,"push","origin","HEAD:main")
                git(repo,"fetch","origin","main")
            if git(repo,"merge-base",head,"origin/main") != head:
                raise ValueError("remote read-back failed")
            for path in saved["files"]:
                if git(repo,"rev-parse",head+":"+path) != git(repo,"rev-parse","origin/main:"+path):
                    raise ValueError("remote file changed; review "+path)
            write(state/"last-success.json",json.dumps(saved,ensure_ascii=False,indent=2)+"\n")
            pending.unlink()
            print("VERIFIED", head, saved["id"], flush=True)
            # Recovery itself counts as the round's delivery.
            continue
        if git(repo,"merge-base",head,upstream) != head:
            raise ValueError("untracked local commits/divergence; never push them automatically")
        git(repo,"merge","--ff-only","origin/main")
        rows = plan_rows(read(repo/"DELIVERY_PLAN.md"))
        found = articles(repo)
        for k in found:
            if k[:3] not in rows:
                raise ValueError("unknown article ID "+k)
        hint = re.search(r"^- 下一编号：(\d{3}-[ABC])",read(repo/"progress.md"),re.M)
        key = choose(rows,found,hint[1] if hint else None)
        if key is None:
            print("All 540 IDs present; final quality audit needed.",flush=True)
            return
        draft = state/"drafts"/key
        draft.mkdir(parents=True,exist_ok=True)
        try:
            validate_draft(draft,src,key,repo,found)
            needs_generation = False
        except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
            needs_generation = True
        if needs_generation:
            if a.require_draft:
                raise ValueError(f"required draft {key} absent or invalid; do not invoke Codex")
            prompt = f"""Write one full original Chinese Linux kernel study article {key}: {rows[key[:3]][1][1]} ({LABEL[key[-1]]}).
Use Linux {TAG}, ARM64. Read 3–6 relevant files from the local source repository {src} using git show {TAG}:path; verify each blob SHA with git rev-parse {TAG}:path. Existing project indices and neighboring articles are read-only at {repo}. Reuse them for naming, avoid duplication. Only write in current draft directory; never commit, push, change repo or kernel source, access secrets, or use nonpublic information.
Write article.md (4000–8000 Chinese Han characters excluding code blocks and Markdown links), with source paths, blob SHAs, actual call paths, architecture/locks/errors as relevant, Mermaid, vehicle Android/Yocto generic applications, experiment commands and expected outcomes explicitly UNRUN, review questions. A architecture, B implementation/concurrency, C labs. State source is fixed-tag checkout and official archive not independently verified.
Write manifest.json with path (relative repo path e.g. 02-Process/Day-{key}-topic.md; reuse same directory and slug as siblings), sources (array of objects path and sha). Read draft if present and complete it. Do not output a mere report."""
            print("GENERATING",key,flush=True)
            run(["codex","exec","--skip-git-repo-check","--sandbox","workspace-write","--ephemeral","--color","never","-"],cwd=draft,timeout=a.timeout,input=prompt)
        rel,doc,n=validate_draft(draft,src,key,repo,found)
        texts,next_id=index_changes(repo,rows,found,key,rel,n)
        # Reject changes arriving during generation, and leave work in durable draft.
        git(repo,"fetch","origin","main")
        base=git(repo,"rev-parse","HEAD")
        if base != git(repo,"rev-parse","origin/main") or git(repo,"status","--porcelain"):
            raise ValueError("repository moved during generation; retry from preserved draft")
        write(repo/rel,doc)
        for f,t in texts.items():
            write(repo/f,t)
        files=[rel,*INDEX]
        git(repo,"add","--",*files)
        staged=set(git(repo,"diff","--cached","--name-only").splitlines())
        if staged != set(files):
            raise ValueError("unexpected staged set; inspect retained checkout")
        git(repo,"commit","-m",f"docs: deliver {key} and sync study indexes")
        commit=git(repo,"rev-parse","HEAD")
        receipt=dict(id=key,commit=commit,han=n,files=files,next=next_id,day=stamp())
        # Journal before push. A crash before journal creation leaves local commit for manual review.
        write(pending,json.dumps(receipt,ensure_ascii=False,indent=2)+"\n")
        git(repo,"push","origin","HEAD:main")
        git(repo,"fetch","origin","main")
        if git(repo,"merge-base",commit,"origin/main") != commit:
            raise ValueError("remote commit not reachable")
        for path in files:
            if git(repo,"rev-parse",commit+":"+path) != git(repo,"rev-parse","origin/main:"+path):
                raise ValueError("remote file changed: "+path)
        write(state/"last-success.json",json.dumps(receipt,ensure_ascii=False,indent=2)+"\n")
        pending.unlink()
        print("VERIFIED",commit,key,n,flush=True)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"BLOCKED: {exc}",file=sys.stderr,flush=True)
        sys.exit(1)

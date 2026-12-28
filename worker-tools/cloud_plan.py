#!/usr/bin/env python3
"""Plan/check a single draft for the read-only GitHub Actions generation job."""
import argparse, json, os, pathlib, re, sys, uuid
sys.dont_write_bytecode = True
import produce as p

FIXED_COMMIT = "9d1a0a88d90ae4f45ec1a123b0a20ffd35ae54e4"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("plan", "check"))
    ap.add_argument("--repo", type=pathlib.Path, required=True)
    ap.add_argument("--source", type=pathlib.Path, required=True)
    ap.add_argument("--state", type=pathlib.Path, required=True)
    args = ap.parse_args()
    repo, src, state = (v.resolve() for v in (args.repo, args.source, args.state))
    if state.is_relative_to(repo) or state.is_relative_to(src) or repo == src:
        raise ValueError("state must be outside both repositories")
    if p.git(src, "rev-parse", p.TAG + "^{commit}") != FIXED_COMMIT:
        raise ValueError("unexpected kernel source commit")
    if p.git(repo, "status", "--porcelain"):
        raise ValueError("study checkout must be clean")
    base = p.git(repo, "rev-parse", "HEAD")
    rows = p.plan_rows(p.read(repo / "DELIVERY_PLAN.md"))
    found = p.articles(repo)
    hint = re.search(r"^- 下一编号：(\d{3}-[ABC])", p.read(repo / "progress.md"), re.M)
    key = p.choose(rows, found, hint[1] if hint else None)
    if key is None:
        raise ValueError("all 540 articles present; final audit required")
    draft = state / "drafts" / key
    draft.mkdir(parents=True,exist_ok=True)
    if args.mode == "check":
        rel, doc, n = p.validate_draft(draft, src, key, repo, found)
        print(json.dumps({"id":key,"base":base,"path":rel,"han":n},ensure_ascii=False))
        return
    prompt = f"""Produce the full original Chinese Linux kernel study article {key}: {rows[key[:3]][1][1]} ({p.LABEL[key[-1]]}).
Use Linux {p.TAG}, ARM64. Read relevant source using git show {p.TAG}:path in {src}, obtain 3–12 blob SHAs via git rev-parse {p.TAG}:path. Read only from {repo} and {src}; use sibling naming. Only write article.md and manifest.json in current directory {draft}; never commit, push, access credentials, run external network calls or edit either repo.
Article must contain 4000–8000 Chinese Han characters excluding fenced code and Markdown links; include ID, tag, ARM64, source paths and exact SHAs, relevant call paths, concurrency/error handling or practical labs as appropriate, Mermaid, vehicle Android/Yocto examples, review questions. Explicitly mark all unrun experiments and release archive signature/hash unverified. Do not invent practical results.
Manifest JSON: {{"path":"02-Process/Day-{key}-slug.md","sources":[{{"path":"fs/exec.c","sha":"actual source blob SHA"}}]}}. Use the correct directory and slug from sibling/topic, not this example blindly. Write the actual files, not merely a report."""
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        delim = "PROMPT_" + uuid.uuid4().hex
        with open(output,"a",encoding="utf-8") as f:
            f.write(f"id={key}\nbase={base}\ndraft={draft}\nprompt<<{delim}\n{prompt}\n{delim}\n")
    print(json.dumps({"id":key,"base":base,"draft":str(draft)},ensure_ascii=False))

if __name__ == "__main__":
    main()

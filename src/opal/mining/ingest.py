"""Full-history commit export: git log --numstat -> commits.jsonl."""
from opal.mining import gitio
from opal.mining.meta import write_jsonl

RECORD_SEP = "\x1e"
FIELD_SEP = "\x1f"
LOG_FORMAT = f"{RECORD_SEP}%H{FIELD_SEP}%aI{FIELD_SEP}%aN{FIELD_SEP}%s"


def parse_log(text):
    commits = []
    skipped = 0
    for chunk in text.split(RECORD_SEP):
        chunk = chunk.strip("\n")
        if not chunk:
            continue
        try:
            lines = chunk.split("\n")
            sha, date, author, subject = lines[0].split(FIELD_SEP, 3)
            files = []
            additions = deletions = 0
            for line in lines[1:]:
                if not line.strip():
                    continue
                added, deleted, path = line.split("\t", 2)
                a = int(added) if added != "-" else None
                d = int(deleted) if deleted != "-" else None
                files.append({"path": path, "added": a, "deleted": d})
                additions += a or 0
                deletions += d or 0
        except ValueError:
            skipped += 1
            continue
        commits.append({
            "sha": sha, "date": date, "author": author, "subject": subject,
            "files": files, "additions": additions, "deletions": deletions,
            "files_changed": len(files),
        })
    if skipped:
        print(f"parse_log: skipped {skipped} malformed chunks")
    return commits


def run_ingest(repo_dir, out_path):
    text = gitio.run_git(repo_dir, "log", "--numstat", f"--format={LOG_FORMAT}")
    commits = parse_log(text)
    write_jsonl(out_path, commits, {"mathlib_head": gitio.head_sha(repo_dir)})
    return len(commits)

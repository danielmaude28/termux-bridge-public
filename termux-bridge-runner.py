#!/usr/bin/env python3
"""Pelari jembatan Termux.

Menarik repo GitHub privat `termux-bridge`, lalu memproses file di inbox/*.cmd
(satu perintah per baris). Perintah yang ada di daftar aman dijalankan otomatis,
hasilnya ditulis ke outbox/NAMA.out dan didorong kembali ke repo.
Perintah lain DITAHAN dan hanya jalan setelah kamu menyetujuinya di HP.

Subperintah:
  setup            buat repo privat + folder kerja (sekali saja)
  run              jalankan pelari terus-menerus
  list             tampilkan perintah yang menunggu izin
  approve NAMA     setujui dan jalankan perintah yang ditahan
  deny NAMA        tolak perintah yang ditahan
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("BRIDGE_HOME", str(Path.home())))
REPO_NAME = "termux-bridge"  # ganti kalau mau nama repo privat berbeda
BASE = HOME / REPO_NAME
WORK = HOME / "hermes-work"
STATE = HOME / ".bridge_state.json"  # lokal saja, tidak masuk repo
SELF = HOME / "termux-bridge-runner.py"
POLL_SECONDS = 20
MAX_OUT_CHARS = 20000
MAX_OUT_LINES = 300

# Bagian path yang tidak boleh dibaca oleh perintah otomatis.
SECRET_PARTS = (
    ".env", ".config/gh", ".ssh", ".netrc", ".git-credentials", ".gnupg",
    "id_rsa", "id_ed25519", "hosts.yml", ".bridge_state",
)
NAME_OK = re.compile(r"^[A-Za-z0-9._-]+$")
PKG_NAME = re.compile(r"^[a-z0-9][a-z0-9+._-]*$")
PIP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(==[A-Za-z0-9.]+)?$")
GIT_URL = re.compile(r"^https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(\.git)?$")
SHELL_CHARS = set(";&|`$<>\n")

# Perintah baca-saja tanpa pembatasan argumen.
SIMPLE = {
    "uname", "date", "whoami", "id", "df", "free", "uptime", "pwd", "getprop",
    "termux-info", "termux-battery-status", "termux-wifi-connectioninfo",
    "pgrep", "ps",
}
# Perintah baca file: setiap argumen path harus di dalam HOME dan bukan rahasia.
READ_FILES = {"ls", "cat", "head", "tail", "wc", "du", "grep", "stat", "file"}
VERSION_FLAGS = {
    "python": ("--version",), "python3": ("--version",), "node": ("--version",),
    "pip": ("--version",), "git": ("--version",),
}
EXACT = {
    ("pkg", "list-installed"), ("pip", "list"), ("git", "status"), ("git", "log"),
    ("git", "diff"), ("git", "branch"), ("pkg", "update"),
}


def redact(text):
    text = re.sub(r"sk-[A-Za-z0-9_-]{10,}", "[REDACTED]", text)
    text = re.sub(r"(ghp_|gho_|github_pat_)[A-Za-z0-9_]+", "[REDACTED]", text)
    text = re.sub(
        r"((?:api[_-]?key|token|secret|password)[ =:]+)\S+", r"\1[REDACTED]",
        text, flags=re.I,
    )
    return text


def path_ok(arg):
    """Path harus di dalam HOME dan bukan lokasi rahasia."""
    p = Path(os.path.expanduser(arg))
    if not p.is_absolute():
        p = WORK / p
    try:
        real = Path(os.path.realpath(p))
        home = Path(os.path.realpath(HOME))
        real.relative_to(home)
    except ValueError:
        return False
    low = str(real).lower()
    return not any(part in low for part in SECRET_PARTS)


def classify(line):
    """Kembalikan (argv, None) jika boleh otomatis, atau (None, alasan)."""
    if any(c in SHELL_CHARS for c in line):
        return None, "mengandung karakter shell"
    try:
        argv = shlex.split(line)
    except ValueError:
        return None, "tidak bisa diurai"
    if not argv:
        return None, "kosong"
    cmd, args = argv[0], argv[1:]

    if cmd in SIMPLE and all(not a.startswith("/") or a.startswith("/proc") for a in args):
        return argv, None
    if cmd in READ_FILES:
        paths = [a for a in args if not a.startswith("-")]
        if all(path_ok(a) for a in paths):
            return argv, None
        return None, "path di luar HOME atau lokasi rahasia"
    if cmd in VERSION_FLAGS and tuple(args) == VERSION_FLAGS[cmd]:
        return argv, None
    if (cmd, *args) in EXACT or (len(argv) == 2 and tuple(argv) in EXACT):
        return argv, None
    if cmd == "pkg" and args[:1] in (["search"], ["show"]) and len(args) == 2 \
            and PKG_NAME.match(args[1]):
        return argv, None
    if cmd == "pkg" and args[:1] == ["upgrade"]:
        return ["pkg", "upgrade", "-y"], None
    if cmd == "pkg" and args[:1] == ["install"]:
        names = [a for a in args[1:] if a != "-y"]
        if names and all(PKG_NAME.match(n) for n in names):
            return ["pkg", "install", "-y", *names], None
        return None, "nama paket tidak valid"
    if cmd == "pip" and args[:1] == ["install"]:
        names = [a for a in args[1:] if a != "--upgrade"]
        if names and all(PIP_NAME.match(n) for n in names):
            up = ["--upgrade"] if "--upgrade" in args else []
            return ["pip", "install", *up, *names], None
        return None, "pip install di luar nama paket sederhana"
    if cmd == "git" and args[:1] == ["clone"] and 2 <= len(args) <= 3 \
            and GIT_URL.match(args[1]) \
            and (len(args) == 2 or NAME_OK.match(args[2])):
        return argv, None
    if cmd == "mkdir":
        names = [a for a in args if a != "-p"]
        if len(names) == 1 and NAME_OK.match(names[0]):
            return argv, None
    return None, "tidak ada di daftar aman"


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"pending": {}}


def save_state(st):
    STATE.write_text(json.dumps(st, indent=1))
    os.chmod(STATE, 0o600)


def run_one(line, use_shell):
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    long_job = line.startswith(("pkg ", "pip ", "git clone"))
    timeout = 900 if long_job else 120
    WORK.mkdir(parents=True, exist_ok=True)
    try:
        if use_shell:
            r = subprocess.run(["bash", "-c", line], cwd=WORK, env=env,
                               capture_output=True, text=True, timeout=timeout)
        else:
            argv, _ = classify(line)
            r = subprocess.run(argv, cwd=WORK, env=env, capture_output=True,
                               text=True, timeout=timeout)
        out = (r.stdout or "") + (r.stderr or "")
        code = r.returncode
    except subprocess.TimeoutExpired:
        out, code = "(timeout)", 124
    except FileNotFoundError as e:
        out, code = f"(tidak ditemukan: {e})", 127
    out = redact(out)
    lines = out.splitlines()
    if len(lines) > MAX_OUT_LINES:
        out = "\n".join(lines[:MAX_OUT_LINES // 2] + ["... dipotong ..."]
                        + lines[-MAX_OUT_LINES // 2:])
    if len(out) > MAX_OUT_CHARS:
        out = out[:MAX_OUT_CHARS] + "\n... dipotong ..."
    return code, out


def run_lines(lines, approved=False):
    parts = [f"Waktu: {datetime.now().astimezone().isoformat(timespec='seconds')}"]
    for line in lines:
        argv, _ = classify(line)
        use_shell = argv is None
        if use_shell and not approved:
            parts.append(f"$ {line}\n(dilewati: butuh izin)")
            continue
        code, out = run_one(line, use_shell)
        tag = " [disetujui pemilik]" if use_shell else ""
        parts.append(f"$ {line}{tag}\n(exit {code})\n{out}")
    return "\n\n".join(parts) + "\n"


def git(*args):
    return subprocess.run(["git", *args], cwd=BASE, capture_output=True, text=True)


def commit_push(msg):
    git("add", "-A", "outbox")
    git("commit", "-q", "-m", msg)
    for _ in range(3):
        if git("push", "-q").returncode == 0:
            return True
        git("pull", "--rebase", "--autostash", "-q")
    return False


def write_out(name, text):
    out_dir = BASE / "outbox"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"{name}.out").write_text(text)


def notify(name, bad):
    if not shutil.which("termux-notification"):
        return
    content = "; ".join(bad)[:200]
    base = ["termux-notification", "--title", "Bridge: butuh izin",
            "--content", content, "--id", f"bridge-{name}"]
    ok = f"python {SELF} approve {name}"
    no = f"python {SELF} deny {name}"
    r = subprocess.run(base + ["--button1", "Setujui", "--button1-action", ok,
                               "--button2", "Tolak", "--button2-action", no],
                       capture_output=True)
    if r.returncode != 0:
        subprocess.run(base, capture_output=True)


def cycle():
    git("pull", "--rebase", "--autostash", "-q")
    inbox, outbox = BASE / "inbox", BASE / "outbox"
    changed = False
    for f in sorted(inbox.glob("*.cmd")):
        name = f.stem
        if not NAME_OK.match(name) or (outbox / f"{name}.out").exists():
            continue
        lines = [l.strip() for l in f.read_text().splitlines()
                 if l.strip() and not l.strip().startswith("#")]
        held = [l for l in lines if classify(l)[0] is None]
        if held:
            st = load_state()
            st["pending"][name] = {"lines": lines, "held": held}
            save_state(st)
            body = "DITAHAN: menunggu izin pemilik di HP.\nButuh izin:\n" \
                + "\n".join(f"  - {l}" for l in held)
            write_out(name, body + "\n")
            notify(name, held)
        else:
            write_out(name, run_lines(lines))
        changed = True
    if changed:
        commit_push("bridge: hasil perintah")


def cmd_approve(name, deny=False):
    st = load_state()
    item = st["pending"].pop(name, None)
    if item is None:
        print("Tidak ada perintah tertahan dengan nama itu.")
        return
    save_state(st)
    if deny:
        write_out(name, "DITOLAK oleh pemilik.\n")
    else:
        write_out(name, run_lines(item["lines"], approved=True))
    commit_push("bridge: keputusan izin")
    print("Selesai.")


def cmd_list():
    st = load_state()
    if not st["pending"]:
        print("Tidak ada yang menunggu izin.")
    for name, item in st["pending"].items():
        print(f"{name}:")
        for l in item["held"]:
            print(f"  - {l}")


def cmd_setup():
    WORK.mkdir(parents=True, exist_ok=True)
    if not BASE.exists():
        subprocess.run(["gh", "repo", "create", REPO_NAME, "--private",
                        "--clone", "--add-readme"], cwd=HOME, check=True)
    for d in ("inbox", "outbox"):
        (BASE / d).mkdir(exist_ok=True)
        (BASE / d / ".gitkeep").touch()
    git("add", "-A")
    git("commit", "-q", "-m", "bridge: struktur awal")
    git("push", "-q")
    url = subprocess.run(["gh", "repo", "view", "--json", "url", "-q", ".url"],
                         cwd=BASE, capture_output=True, text=True).stdout.strip()
    print(f"Repo privat siap: {url}")


def cmd_run():
    print("Pelari jalan. Ctrl+C untuk berhenti.")
    while True:
        try:
            cycle()
        except Exception as e:  # jangan mati karena satu error
            print(f"error: {e}", flush=True)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["setup"]:
        cmd_setup()
    elif a[:1] == ["run"]:
        cmd_run()
    elif a[:1] == ["list"]:
        cmd_list()
    elif len(a) == 2 and a[0] in ("approve", "deny") and NAME_OK.match(a[1]):
        cmd_approve(a[1], deny=(a[0] == "deny"))
    else:
        print(__doc__)

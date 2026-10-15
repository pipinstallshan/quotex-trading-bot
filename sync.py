"""Refresh this repository from the live working folders.

The bots run from ../binary-bot and ../quotex-bot. Those
folders also hold things that must never be published: the Chrome profile
with the Quotex login, captured WebSocket traffic, trade logs carrying the
account id, screenshots, and the MetaTrader credentials file. So nothing is
copied by pattern. Only the files named below are copied, and the copy is
refused if any of them contains something that looks like a secret.

    python sync.py          copy, then show what changed with git status
"""
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)

FILES = {
    ".": [
        "README.md",
        "requirements.txt",
        "bot_config.py",
        "pytest.ini",
        "conftest.py",
    ],
    "scripts": [
        "analyze_trades.py",
    ],
    "binary-bot": [
        "run.py", "paper.py", "signals.py", "dashboard.py", "qxlink.py",
        "mt5feed.py",
        "qxpayouts.py", "alldata.py", "reset.py", "start.bat",
        "rsi_strength.py", "sr_test.py", "rules_test.py",
        "test_qxlink.py", "test_qxpayouts.py", "test_zone.py", "test_timing.py",
        "test_payout_handling.py",
    ],
    "quotex-bot": [
        "qx_chrome.py", "qx_capture.py", "qx_learn.py", "qx_live.py",
        "qx_mirror.py", "qx_watch.py", "qx_nywatch.py", "qx_collect.py",
        "qx_fire.py", "qx_assets.py", "qx_probe2.py", "qx_shot.py",
        "PROTOCOL.md", "chrome.bat", "mirror.bat", "watch.bat",
        "supervisor.py", "supervisor.bat", "logtee.py", "test_supervisor.py",
        "risk.py", "test_risk.py",
    ],
}

# Anything matching these blocks the sync. These are generic shapes of
# secrets. The literal account ids and keys belonging to this setup are kept
# in .sync-block (one regex per line, git-ignored) so this published file
# does not itself contain the values it exists to keep out.
BLOCK = [
    r"gh[opsu]_[A-Za-z0-9]{20,}",        # GitHub tokens
    r"[A-Za-z0-9._%+-]+@gmail\.com",
    r"C:\\Users\\",                     # absolute local paths
    r'"(session|token|ssid|password|secret)"\s*:\s*"[^"<]{8,}"',
    r'"uid"\s*:\s*\d{5,}',              # a real Quotex account id
]
_LOCAL = os.path.join(HERE, ".sync-block")
if os.path.exists(_LOCAL):
    with open(_LOCAL, encoding="utf-8") as _fh:
        BLOCK += [ln.strip() for ln in _fh if ln.strip()
                  and not ln.startswith("#")]


def main():
    bad, copied = [], 0
    for folder, names in FILES.items():
        os.makedirs(os.path.join(HERE, folder), exist_ok=True)
        for name in names:
            src = os.path.join(SRC, folder, name)
            if not os.path.exists(src):
                print(f"missing: {folder}/{name}")
                bad.append(f"{folder}/{name} missing")
                continue
            with open(src, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            for pat in BLOCK:
                m = re.search(pat, text)
                if m:
                    line = text[:m.start()].count("\n") + 1
                    bad.append(f"{folder}/{name}:{line} matches {pat}")
    if bad:
        print("REFUSING to sync:")
        for b in bad:
            print("  " + b)
        sys.exit(1)
    for folder, names in FILES.items():
        for name in names:
            shutil.copy2(os.path.join(SRC, folder, name),
                         os.path.join(HERE, folder, name))
            copied += 1
    print(f"copied {copied} files, secret scan clean")
    if os.path.isdir(os.path.join(HERE, ".git")):
        subprocess.run(["git", "status", "--short"], cwd=HERE)


if __name__ == "__main__":
    main()

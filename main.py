import subprocess, os

os.environ["LD_LIBRARY_PATH"] = (
    "/nix/store/bmi5znnqk4kg2grkrhk6py0irc8phf6l-gcc-14.2.1.20250322-lib/lib"
)

subprocess.run(
    ["/home/runner/workspace/venv/bin/python", "bot.py"],
    env=os.environ
)

"""Copy one file in a separate process: `python -m dm.library.copyfile SRC DST`.

Why a process of its own: on an rclone SMB share (streaming mode) the upload
ends at the first "flush" of the open file, and the kernel sends one whenever
ANY process holding a copy of the file descriptor closes it. The app starts
helper programs while copying (`docker compose ps` for the dashboard, …);
each child inherits and closes the descriptor, rclone ends the upload, and
the next write fails with "Bad file descriptor". Here the target is only ever
open in this process, which starts no other programs.

Prints the bytes written since the last line (every PROGRESS_EVERY bytes)
for the progress bar; exits 1 with the reason on stderr.
"""
import shutil
import sys

CHUNK = 1024 * 1024
PROGRESS_EVERY = 8 * CHUNK


def main(src: str, dst: str) -> int:
    pending = 0
    try:
        with open(src, "rb") as fin, open(dst, "wb") as fout:
            while chunk := fin.read(CHUNK):
                fout.write(chunk)
                pending += len(chunk)
                if pending >= PROGRESS_EVERY:
                    print(pending, flush=True)
                    pending = 0
        if pending:
            print(pending, flush=True)
        try:
            shutil.copystat(src, dst)
        except OSError:  # e.g. permissions on an SMB share, the content is what matters
            pass
    except OSError as exc:
        print(f"{exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))

"""TokenMonitor 启动脚本。

检测端口占用 → 询问用户是否杀死旧进程 → 启动 uvicorn。
用法: python start.py
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

SERVER_PORT = 17210


def find_port_pids(port: int) -> list[tuple[int, str]]:
    """查找占用指定端口的进程，返回 [(pid, image_name), ...]。"""
    try:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        return []

    pids: set[int] = set()
    for line in result.stdout.splitlines():
        if f":{port}" not in line or "LISTENING" not in line:
            continue
        parts = line.split()
        if len(parts) >= 5:
            try:
                pids.add(int(parts[-1]))
            except ValueError:
                continue

    # 排除自身
    my_pid = os.getpid()
    pids.discard(my_pid)

    # 查询进程名
    results: list[tuple[int, str]] = []
    for pid in pids:
        try:
            r = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=3,
            )
            name = r.stdout.strip().split(",")[0].strip('"') if r.stdout.strip() else "unknown"
        except Exception:
            name = "unknown"
        results.append((pid, name))

    return results


def kill_pids(pids: list[int]) -> None:
    """杀死指定 PID 列表。"""
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=5)
            print(f"  ✓ 已杀死 PID={pid}")
        except Exception as exc:
            print(f"  ✗ 杀死 PID={pid} 失败: {exc}")
    time.sleep(0.5)


def main() -> None:
    print(f"TokenMonitor 启动脚本 — 检测端口 {SERVER_PORT}")
    print("=" * 50)

    old_procs = find_port_pids(SERVER_PORT)

    if old_procs:
        print(f"\n⚠ 检测到端口 {SERVER_PORT} 已被以下进程占用:\n")
        for pid, name in old_procs:
            print(f"    PID={pid:<8} 进程名={name}")
        print()

        while True:
            answer = input("是否杀死旧进程? (y=杀死旧进程 / n=退出当前启动): ").strip().lower()
            if answer in ("y", "yes", "是"):
                print("\n正在杀死旧进程...")
                kill_pids([pid for pid, _ in old_procs])
                break
            elif answer in ("n", "no", "否"):
                print("\n用户选择不杀死旧进程，当前启动已取消。")
                sys.exit(0)
            else:
                print("请输入 y 或 n")

    print(f"\n启动 uvicorn (端口 {SERVER_PORT})...\n")
    try:
        subprocess.run(
            [sys.executable, "-m", "uvicorn", "backend.main:app",
             "--host", "0.0.0.0", "--port", str(SERVER_PORT), "--reload"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
        )
    except KeyboardInterrupt:
        print("\n服务已停止。")


if __name__ == "__main__":
    main()

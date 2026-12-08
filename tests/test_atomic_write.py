"""原子写入测试：并发写入不会产生损坏 JSON，也不残留临时文件。"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from logic import write_json_atomic


def test_write_and_read(tmp_path: Path):
    target = tmp_path / "state.json"
    write_json_atomic(str(target), {"a": 1, "b": "中文"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1, "b": "中文"}


def test_creates_missing_directory(tmp_path: Path):
    target = tmp_path / "sub" / "dir" / "state.json"
    write_json_atomic(str(target), {"ok": True})
    assert target.exists()


def test_overwrites_previous_content(tmp_path: Path):
    target = tmp_path / "state.json"
    write_json_atomic(str(target), {"gen": 1})
    write_json_atomic(str(target), {"gen": 2})
    assert json.loads(target.read_text(encoding="utf-8")) == {"gen": 2}


def test_concurrent_writes_stay_valid(tmp_path: Path):
    """模拟轮询线程与服务线程同时落盘：文件必须始终是完整 JSON，且不残留 .tmp"""
    target = tmp_path / "state.json"
    payloads = [{"writer": i, "padding": "x" * 200} for i in range(12)]
    errors: list[BaseException] = []

    def worker(data: dict) -> None:
        try:
            for _ in range(20):
                write_json_atomic(str(target), data)
        except BaseException as exc:  # noqa: BLE001 - 测试需要捕获全部异常
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(p,)) for p in payloads]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, errors
    result = json.loads(target.read_text(encoding="utf-8"))
    assert result in payloads, "最终内容必须是某一次完整写入的结果，而不是拼接产物"
    leftovers = [p for p in tmp_path.iterdir() if p.name != "state.json"]
    assert not leftovers, f"残留临时文件: {leftovers}"


def test_failed_write_leaves_no_temp_file(tmp_path: Path):
    """序列化失败时不应留下临时文件，也不应破坏已有内容"""
    target = tmp_path / "state.json"
    write_json_atomic(str(target), {"good": 1})
    try:
        write_json_atomic(str(target), {"bad": object()})  # 无法 JSON 序列化
    except TypeError:
        pass
    assert json.loads(target.read_text(encoding="utf-8")) == {"good": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]

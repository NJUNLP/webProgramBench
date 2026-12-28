#!/usr/bin/env python3
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from workspace_support import describe
from demo import document, human, parser
from wcs_cli import run_cli


def main():
    describe(HERE, "用共用输出库执行一次示例操作，同时展示 human、保存 human/JSON/event 文件；检查实时可读与同一次结果，不启动容器。")
    output = HERE / "output"
    output.mkdir(exist_ok=True)
    calls = []

    def execute(args):
        calls.append(1)
        return document("output", "ok", json.loads((HERE / "sample.json").read_text())), 0

    destination = output / "result.json"
    report = output / "report.txt"
    events = output / "events.jsonl"
    print("[人工输出] 一次操作 → human stdout、human/JSON/event 文件", flush=True)
    assert run_cli(["-o", "human", "-o", f"human={report}", "-o", f"json={destination}", "-o", f"event={events}"],
                   parser=parser(), execute=execute, document=document, human=human) == 0
    result = json.loads(destination.read_text())
    assert len(calls) == 1
    assert result["generated_at"] in report.read_text()
    assert result["data"]["message"] in report.read_text()
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert rows[-1]["data"] == {"exit_code": 0, "result": result}
    print("[JSON/event 校验] 一次执行、相同最终结果；结果与事件已保存。")
    print(f"Results: {output}")


if __name__ == "__main__":
    main()

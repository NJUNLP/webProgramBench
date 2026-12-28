"""Remove only this scene's artifacts; the harness stops its own test API."""

from pathlib import Path
import shutil

output = Path(__file__).resolve().parent / 'output'
shutil.rmtree(output, ignore_errors=True)
print('[复位] 已清理 pipelines 测试产物。')

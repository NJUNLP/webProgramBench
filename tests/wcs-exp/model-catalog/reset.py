from pathlib import Path
import shutil

shutil.rmtree(Path(__file__).resolve().parent / 'output', ignore_errors=True)
print('[复位] model-catalog：仅清理本场景产物；没有运行资源。')

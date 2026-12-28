from pathlib import Path
import shutil


if __name__ == '__main__':
    shutil.rmtree(Path(__file__).resolve().parent / 'output', ignore_errors=True)

from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from support import ImmichScene

if __name__ == '__main__':
    def after_business(scene):
        scene.check("websocket")
        scene.check("machine_learning")
        scene.exp(['copy','in',str(scene.experiment),'ground/ground',str(scene.scene/'inputs/browser.py'),'/workspace/browser.py'],'copy-browser')
        scene.execute('ground/ground',['python3','/workspace/browser.py'],'browser-interaction')
    ImmichScene(Path(__file__).parent).run(after_business=after_business)

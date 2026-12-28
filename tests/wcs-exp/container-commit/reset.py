import json
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from managed_docker_support import reset_managed
from workspace_support import reset
from wcs_resource_manager.observed import _client


def reset_images(scene):
    records = list((scene / 'output').glob('**/artifacts/containers/*/*/operations/*/result.json'))
    client = _client() if records else None
    try:
        for record in records:
            data = json.loads(record.read_text())
            directory = Path(data['directory']).resolve()
            if not directory.is_relative_to(scene.resolve() / 'output'):
                raise RuntimeError('Foreign commit record')
            if not data.get('image_id'):
                continue
            try:
                image = client.images.get(data['image'])
            except Exception as error:
                from docker.errors import ImageNotFound
                if isinstance(error, ImageNotFound):
                    continue
                raise
            if image.id != data['image_id']:
                raise RuntimeError('Image tag changed; refusing cleanup')
            client.images.remove(data['image'])
    finally:
        if client:
            client.close()


if __name__ == '__main__':
    reset_managed(SCENE)
    reset_images(SCENE)
    reset(SCENE)

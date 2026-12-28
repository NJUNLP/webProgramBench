"""Explicitly rebuild adapter images using the repository's optional build proxy."""
import os
from pathlib import Path
import subprocess
from dotenv import dotenv_values

repo=Path(__file__).resolve().parents[3]
proxy=dotenv_values(repo/'.env').get('WCS_PROXY_URL')
env=dict(os.environ)
if proxy:
    env.update({name:proxy for name in ('HTTP_PROXY','HTTPS_PROXY','http_proxy','https_proxy')})
raise SystemExit(subprocess.call(['docker','compose','-f',str(repo/'docker/websites/baserow/compose.build.yaml'),'build'],cwd=repo,env=env))

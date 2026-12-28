import json
from pathlib import Path
from types import SimpleNamespace

from wcs_cli import Settings
from wcs_resource_manager import inventory
from wcs_resource_manager.ledger import Ledger, local_identity


def test_read_only_projection_supports_old_schema_and_missing_files(tmp_path,monkeypatch):
    engine=SimpleNamespace(api=SimpleNamespace(base_url='http+docker://localhost'),info=lambda:{'ID':'test-daemon'},close=lambda:None)
    identity=local_identity(engine)
    state=tmp_path/'state'
    ledger=Ledger(state,identity,create=True)
    directory=tmp_path/'missing'
    ledger.db.execute('INSERT INTO batches VALUES (?,?,?)',(str(directory),'reserved',json.dumps({'projects':[]})))
    ledger.db.execute("UPDATE metadata SET value='1' WHERE key='schema'")
    ledger.close()
    monkeypatch.setattr(inventory,'docker_connection',lambda:SimpleNamespace(client=lambda:engine))
    before=(state/'ledger.sqlite3').read_bytes()
    result=inventory.registered_workspaces(Settings(tmp_path,{'WCS_RESOURCE_STATE_DIR':'state'}))
    assert result['batches']==[{'directory':str(directory),'reservation_state':'reserved','projects':[],'exists':False}]
    assert (state/'ledger.sqlite3').read_bytes()==before

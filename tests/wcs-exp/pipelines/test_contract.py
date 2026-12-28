from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
sys.path.insert(0,str(Path(__file__).resolve().parent))
from workflows.infer.prepare import prepare_task
from check_contract import exercise_contract


def test_task_preparation_matches_v2_public_fields_and_removes_retired_schema(tmp_path):
    exercise_contract(tmp_path,prepare_task.fn)


def test_prepare_reads_native_postgres_mysql_and_mariadb_configuration():
    from contextlib import nullcontext
    from unittest.mock import patch
    from workflows.testsuite import static_analysis
    class Workspace:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def operation(self, **kwargs): return nullcontext()
        def capture(self): return {'website': {'services': {'database': {'environment': environment}}}}
    with patch.object(static_analysis, 'Workspace', Workspace), patch.object(static_analysis, 'current_settings', return_value=None):
        for prefix in ('MYSQL', 'MARIADB'):
            environment = {prefix + '_' + key: 'website' for key in ('DATABASE', 'USER', 'PASSWORD')}
            assert static_analysis.database_configuration('experiment') == {
                'driver': 'mysql+pymysql', 'host': 'database', 'port': 3306,
                'name': 'website', 'user': 'website', 'password': 'website'}
        environment = {'POSTGRES_DB':'website', 'POSTGRES_USER':'website', 'POSTGRES_PASSWORD':'website'}
        assert static_analysis.database_configuration('experiment') == {
            'host':'database', 'port':5432, 'name':'website', 'user':'website', 'password':'website'}
        environment = {}
        assert static_analysis.database_configuration('experiment') is None


def test_analysis_preflight_error_is_not_replaced_by_missing_batch(tmp_path):
    import json
    import pytest
    from wcs_cli.events import make_event
    from workflows.testsuite.static_analysis import _reply
    path = tmp_path / 'stdout.log'
    path.write_text(json.dumps(make_event('urn:wcs:test', 'wcs.command.finished', {'result':{
        'status':'error', 'data':None, 'errors':[{'code':'analysis_failed',
            'message':'Cannot resume from incompatible checkpoint'}]}}))+'\n')
    with pytest.raises(RuntimeError, match='Cannot resume from incompatible checkpoint'):
        _reply({'stdout':str(path)}, tmp_path, '/workspace/AutoTestSuite')
    path.write_text(json.dumps(make_event('urn:wcs:test', 'wcs.command.finished', {'result':{
        'status':'ok', 'data':{}, 'errors':[]}}))+'\n')
    with pytest.raises(RuntimeError, match='did not report every selected endpoint'):
        _reply({'stdout':str(path)}, tmp_path, '/workspace/AutoTestSuite')

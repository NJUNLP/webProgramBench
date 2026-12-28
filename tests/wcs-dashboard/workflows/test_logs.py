from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from prefect.client.schemas.sorting import LogSort
from wcs_dashboard import workflow_views


def test_logs_use_the_full_run_tree_and_its_earliest_creation_time(monkeypatch):
    created = datetime(2026, 1, 1, tzinfo=timezone.utc)
    root = SimpleNamespace(id=uuid4(), created=created)
    child = SimpleNamespace(id=uuid4(), created=created + timedelta(seconds=1))
    connection = SimpleNamespace(read_flow_run=Mock(return_value=root), read_logs=Mock(return_value=[]))
    monkeypatch.setattr(workflow_views, 'client', lambda settings: nullcontext(connection))
    monkeypatch.setattr(workflow_views, '_tree', lambda connection, root: ({root.id: root, child.id: child}, []))

    result = workflow_views.logs(str(root.id), None, offset=100, limit=10)

    assert result == {'logs': [], 'offset': 100, 'next_offset': None}
    assert connection.read_logs.call_count == 1
    query = connection.read_logs.call_args.kwargs
    assert query['log_filter'].flow_run_id.any_ == [root.id, child.id]
    assert query['log_filter'].timestamp.after_ == created
    assert (query['sort'], query['offset'], query['limit']) == (LogSort.TIMESTAMP_DESC, 100, 10)

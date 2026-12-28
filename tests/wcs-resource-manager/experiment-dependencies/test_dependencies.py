import json

import pytest
from wcs_recipe.yaml_io import dump_yaml, load_yaml
from wcs_resource_manager import compose_render
from wcs_resource_manager.ledger import Ledger, ResourceError, local_identity
from render_support import simple_model


def consumer(tmp_path, batch_factory, provider, name, *, value_only=False):
    model = simple_model()
    model['services']['worker']['environment']['SOURCE_IP'] = '{{ ref:judge/app#/services/worker/networks/net/ipv4_address }}'
    model['services']['worker']['environment']['CHAIN'] = '{{ ref:app#/services/worker/environment/SOURCE_IP }}'
    model['services']['worker']['command'] = '{{ ref:judge/app#/services/worker/command }}'
    model['networks'] = {'net': {'external': True, 'name': '{{ ref:judge/app#/networks/net/name }}'}}
    if value_only:
        model.pop('networks')
        model['services']['worker'].pop('networks')
        model['services']['worker'].pop('ports')
        model['services']['worker']['network_mode'] = 'none'
    source = batch_factory({'app': model}, name=name)
    (source / 'experiment.yaml').write_text(dump_yaml({'projects': {'app': ['not-needed']}, 'dependencies': {'judge': str(provider)}}))
    (source / 'dependencies.json').write_text(json.dumps({'judge': str(provider)}))
    return source


def test_external_network_new_ips_types_and_cleanup_order(tmp_path, settings, fake_engine, batch_factory):
    client, _ = fake_engine
    source = batch_factory({'app': simple_model()}, name='provider-input')
    provider = tmp_path / 'provider'
    compose_render.render_compose(source, provider, settings)
    original = load_yaml(provider / 'app.compose.yaml')
    addresses = []
    for name in ['left', 'right']:
        assembled = consumer(tmp_path, batch_factory, provider, name + '-input')
        result = compose_render.render_compose(assembled, tmp_path / name, settings)
        final = load_yaml(tmp_path / name / 'app.compose.yaml')
        worker = final['services']['worker']
        addresses.append(worker['networks']['net']['ipv4_address'])
        assert isinstance(worker['command'], list)
        assert worker['environment']['SOURCE_IP'] == worker['environment']['CHAIN'] == original['services']['worker']['networks']['net']['ipv4_address']
        assert final['networks']['net'] == {'external': True, 'name': original['networks']['net']['name']}
        assert result['dependencies']['judge']['directory'] == str(provider)
        assert compose_render.render_compose(assembled, tmp_path / name, settings)['reused']
    assert len(set(addresses)) == 2
    assert original['services']['worker']['networks']['net']['ipv4_address'] not in addresses
    db = Ledger(settings.path('WCS_RESOURCE_STATE_DIR'), local_identity(client))
    with db.transaction(readonly=True):
        batches = db.batches()
        blockers = db.consumer_blockers_by_workspace(batches)[str(provider)]
        assert {b['workspace'] for b in blockers if b.get('resource_id')} == {
            str(tmp_path / 'left'), str(tmp_path / 'right'),
        }
        assert {b['workspace'] for b in blockers if b.get('dependency') == 'judge'} == {
            str(tmp_path / 'left'), str(tmp_path / 'right'),
        }
    db.close()
    with pytest.raises(ResourceError) as error:
        compose_render.release_compose(provider, settings)
    assert error.value.code == 'release_blocked'
    compose_render.release_compose(tmp_path / 'left', settings)
    with pytest.raises(ResourceError):
        compose_render.release_compose(provider, settings)
    compose_render.release_compose(tmp_path / 'right', settings)
    compose_render.release_compose(provider, settings)


def test_value_only_provenance_is_not_a_second_ip_allocation(tmp_path, settings, fake_engine, batch_factory):
    client, _ = fake_engine
    provider = tmp_path / 'provider'
    compose_render.render_compose(batch_factory({'app': simple_model()}), provider, settings)
    assembled = consumer(tmp_path, batch_factory, provider, 'value-input', value_only=True)
    result = compose_render.render_compose(assembled, tmp_path / 'consumer', settings)
    assert not any(r['kind'] == 'ip_address' for r in result['resources'])
    db = Ledger(settings.path('WCS_RESOURCE_STATE_DIR'), local_identity(client))
    assert any(b.get('dependency') == 'judge' for b in db.consumer_blockers(provider))
    with pytest.raises(ResourceError):
        db.begin_closing(provider)
    db.close()
    assert 'example-never-persist-business-environment' not in (tmp_path / 'consumer/dependencies.json').read_text()


def test_changed_dependency_manifest_blocks_retry(tmp_path, settings, fake_engine, batch_factory):
    provider = tmp_path / 'provider'
    compose_render.render_compose(batch_factory({'app': simple_model()}), provider, settings)
    assembled = consumer(tmp_path, batch_factory, provider, 'consumer-input')
    destination = tmp_path / 'consumer'
    compose_render.render_compose(assembled, destination, settings)
    with (destination / 'dependencies.json').open('a') as stream:
        stream.write('\n')
    with pytest.raises(ResourceError) as error:
        compose_render.render_compose(assembled, destination, settings)
    assert error.value.code == 'render_output_mismatch'


def test_provider_generation_is_not_silently_rebound(tmp_path, settings, fake_engine, batch_factory):
    client, _ = fake_engine
    provider = tmp_path / 'provider'
    compose_render.render_compose(batch_factory({'app': simple_model()}), provider, settings)
    assembled = consumer(tmp_path, batch_factory, provider, 'consumer-input')
    destination = tmp_path / 'consumer'
    compose_render.render_compose(assembled, destination, settings)
    db = Ledger(settings.path('WCS_RESOURCE_STATE_DIR'), local_identity(client))
    batch = db.batch(provider)
    batch['stage'] += '-different-generation'
    db.confirm(provider, 'reserved', {k: v for k, v in batch.items() if k not in ('workspace', 'phase')})
    db.close()
    with pytest.raises(ResourceError) as error:
        compose_render.render_compose(assembled, destination, settings)
    assert error.value.code == 'render_input_mismatch'


def test_failed_publication_releases_only_consumer(tmp_path, settings, fake_engine, batch_factory):
    client, _ = fake_engine
    provider = tmp_path / 'provider'
    compose_render.render_compose(batch_factory({'app': simple_model()}), provider, settings)
    assembled = consumer(tmp_path, batch_factory, provider, 'consumer-input')
    def fail(phase):
        if phase == 'staged':
            raise RuntimeError('controlled publication failure')
    with pytest.raises(RuntimeError, match='controlled'):
        compose_render.render_compose(assembled, tmp_path / 'consumer', settings, checkpoint=fail)
    db = Ledger(settings.path('WCS_RESOURCE_STATE_DIR'), local_identity(client))
    assert db.batch(provider)['phase'] == 'reserved'
    assert db.batch(tmp_path / 'consumer') is None
    assert not db.consumer_blockers(provider)
    db.close()


def test_closing_provider_rejects_new_reservation(tmp_path, settings, fake_engine, batch_factory):
    client, _ = fake_engine
    provider = tmp_path / 'provider'
    compose_render.render_compose(batch_factory({'app': simple_model()}), provider, settings)
    db = Ledger(settings.path('WCS_RESOURCE_STATE_DIR'), local_identity(client))
    db.begin_closing(provider)
    db.close()
    source = consumer(tmp_path, batch_factory, provider, 'consumer-input')
    with pytest.raises(ResourceError) as error:
        compose_render.render_compose(source, tmp_path / 'consumer', settings)
    assert error.value.code == 'provider_unavailable'
    assert not (tmp_path / 'consumer').exists()


def test_render_and_provider_close_cannot_both_succeed(tmp_path, settings, fake_engine, batch_factory):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    client, _ = fake_engine
    provider = tmp_path / 'provider'
    compose_render.render_compose(batch_factory({'app': simple_model()}), provider, settings)
    assembled = consumer(tmp_path, batch_factory, provider, 'consumer-input')
    reserved, finish = Event(), Event()

    def checkpoint(phase):
        if phase == 'preparing':
            reserved.set()
            assert finish.wait(15)

    def close_provider():
        db = Ledger(settings.path('WCS_RESOURCE_STATE_DIR'), local_identity(client))
        try:
            with db.target_lock(provider):
                db.begin_closing(provider)
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        rendering = pool.submit(compose_render.render_compose, assembled, tmp_path / 'consumer', settings, checkpoint=checkpoint)
        assert reserved.wait(15)
        closing = pool.submit(close_provider)
        try:
            assert not closing.done()
        finally:
            finish.set()
        assert rendering.result(timeout=20)['reservation_state'] == 'reserved'
        with pytest.raises(ResourceError) as error:
            closing.result(timeout=20)
        assert error.value.code == 'consumer_conflict'

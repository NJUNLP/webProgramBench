from pathlib import Path

import pytest
from wcs_cli import Settings
from wcs_recipe.assembly import RecipeError
from wcs_recipe.yaml_io import dump_yaml
from wcs_resource_manager.allocation import allocate, project_name, read_batch
from wcs_resource_manager.ledger import ResourceError
from wcs_resource_manager.settings import resource_settings


def config(tmp_path, ports="20000-20010", prefix="29", pools="10.240.0.0/16"):
    return resource_settings(
        Settings(
            tmp_path,
            {
                "WCS_RESOURCE_STATE_DIR": "state",
                "WCS_RESOURCE_IPV4_POOLS": pools,
                "WCS_RESOURCE_HOST_PORT_RANGES": ports,
                "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX": prefix,
            },
        )
    )


def model(subnet="{{ auto }}", ip="{{ auto }}", gateway="{{ auto }}"):
    return {
        "services": {
            "worker": {
                "image": "busybox:1.36",
                "command": ["sleep", "infinity"],
                "networks": {"net": {"ipv4_address": ip}},
                "ports": [
                    {"target": 80, "published": "{{ auto }}", "host_ip": "127.0.0.1"}
                ],
            }
        },
        "networks": {
            "net": {
                "name": "{{ auto }}",
                "ipam": {"config": [{"subnet": subnet, "gateway": gateway}]},
            }
        },
    }


def images(models, volumes=()):
    return {
        g: {
            s: {
                "reference": "sha256:" + "a" * 64,
                "id": "sha256:" + "a" * 64,
                "volumes": list(volumes),
            }
            for s in m["services"]
        }
        for g, m in models.items()
    }


def render(tmp_path, models, **kw):
    return allocate(
        models,
        tmp_path / "run",
        kw.pop("settings", config(tmp_path)),
        kw.pop("existing", []),
        [],
        images(models, kw.pop("volumes", ())),
        runtime_user=kw.pop("runtime_user", "2006:2006"),
    )


def test_runtime_user_is_derived_without_an_exclusive_borrowing(tmp_path):
    first, second = model(), model()
    first["services"]["worker"]["user"] = "{{ auto }}"
    second["services"]["worker"]["user"] = "{{ ref:first#/services/worker/user }}"
    baseline = render(tmp_path, {"first": model(), "second": model()})
    result, assignments, resources, uses, _ = render(tmp_path, {"first": first, "second": second})
    assert result["first"]["services"]["worker"]["user"] == "2006:2006"
    assert result["second"]["services"]["worker"]["user"] == "2006:2006"
    assert assignments["first#/services/worker/user"] == "2006:2006"
    assert resources == baseline[2] and uses == baseline[3]
    first["services"]["worker"]["user"] = "1000:1000"
    result, *_ = render(tmp_path, {"first": first})
    assert result["first"]["services"]["worker"]["user"] == "1000:1000"


def test_named_bind_path_is_relative_to_each_rendered_directory(tmp_path):
    m = model()
    m["services"]["worker"]["volumes"] = [{"type": "bind", "source": "{{ auto:workspace }}", "target": "/workspace"}]
    result, assignments, resources, uses, directories = render(tmp_path, {"ground": m})
    expected = str(tmp_path / "run/workspace")
    assert result["ground"]["services"]["worker"]["volumes"][0]["source"] == expected
    assert assignments["ground#/services/worker/volumes/0/source"] == expected
    assert directories == [expected]
    assert any(resource["kind"] == "bind_path" and resource["key"] == expected for resource in resources)
    other, *_ = allocate({"ground": m}, tmp_path / "another", config(tmp_path), resources, uses, images({"ground": m}))
    assert other["ground"]["services"]["worker"]["volumes"][0]["source"] == str(tmp_path / "another/workspace")


@pytest.mark.parametrize("path", ["../outside", "/absolute", ".", "nested/../../outside"])
def test_named_bind_cannot_escape_or_replace_the_rendered_root(tmp_path, path):
    m = model()
    m["services"]["worker"]["volumes"] = [{"type": "bind", "source": "{{ auto:" + path + " }}", "target": "/workspace"}]
    with pytest.raises(RecipeError, match="within the rendered directory"):
        render(tmp_path, {"ground": m})


def test_order_small_subnets_gateway_offsets_and_namespace(tmp_path):
    zeta = model(ip="{{ auto:1 }}")
    zeta["services"]["agent"] = {
        "image": "busybox:1.36",
        "network_mode": "service:worker",
    }
    result, assignments, res, uses, dirs = render(
        tmp_path, {"zeta": zeta, "alpha": model()}
    )
    assert list(result) == ["zeta", "alpha"]
    z = result["zeta"]
    a = result["alpha"]
    assert z["networks"]["net"]["ipam"]["config"][0] == {
        "subnet": "10.240.0.0/29",
        "gateway": "10.240.0.2",
    }
    assert a["networks"]["net"]["ipam"]["config"][0]["subnet"] == "10.240.0.8/29"
    assert z["services"]["worker"]["ports"][0]["published"] == "20000"
    assert a["services"]["worker"]["ports"][0]["published"] == "20001"
    assert sum(r["kind"] == "ip_address" for r in res) == 2
    assert any(u["usage"] == "share_network_namespace" for u in uses)


def test_capacity_explicit_and_absolute_constraint(tmp_path):
    with pytest.raises(ResourceError, match="fit prefix") as exc:
        render(tmp_path, {"p": model(ip="{{ auto:253 }}")})
    assert exc.value.code == "subnet_capacity_exceeded"
    result, *_ = render(tmp_path, {"p": model("{{ auto:24 }}", "{{ auto:253 }}")})
    assert (
        result["p"]["services"]["worker"]["networks"]["net"]["ipv4_address"]
        == "10.240.0.253"
    )
    result, *_ = render(tmp_path, {"p": model(ip="10.240.1.19")})
    assert (
        result["p"]["networks"]["net"]["ipam"]["config"][0]["subnet"]
        == "10.240.1.16/29"
    )


def test_forward_ref_chain_collection_and_duplicate_ip(tmp_path):
    provider = model(ip="{{ auto:3 }}")
    consumer = model(ip="{{ auto:2 }}")
    consumer["networks"]["net"] = {
        "external": True,
        "name": "{{ ref:zeta#/networks/net/name }}",
    }
    consumer["services"]["worker"]["environment"] = {
        "ADDRESS": "{{ ref:zeta#/services/worker/networks/net/ipv4_address }}"
    }
    models = {"alpha": consumer, "zeta": provider}
    result, *_ = render(tmp_path, models)
    assert list(result) == ["alpha", "zeta"]
    assert (
        result["alpha"]["services"]["worker"]["environment"]["ADDRESS"] == "10.240.0.3"
    )
    assert "ipam" not in result["alpha"]["networks"]["net"]
    models["alpha"]["services"]["worker"]["networks"]["net"]["ipv4_address"] = (
        "{{ ref:zeta#/services/worker/networks/net/ipv4_address }}"
    )
    with pytest.raises(ResourceError):
        render(tmp_path, models)
    models = {"p": model()}
    models["p"]["services"]["other"] = {
        "image": "busybox:1.36",
        "network_mode": "none",
        "environment": "{{ ref:p#/services/worker/environment }}",
    }
    models["p"]["services"]["worker"]["environment"] = {
        "VALUE": "{{ ref:p#/networks/net/ipam/config/0/subnet }}"
    }
    result, *_ = render(tmp_path, models)
    assert result["p"]["services"]["other"]["environment"] == {"VALUE": "10.240.0.0/29"}


def test_external_unmanaged_and_registered(tmp_path):
    m = model()
    m["networks"]["net"] = {"external": True, "name": "shared"}
    with pytest.raises(ResourceError) as exc:
        render(tmp_path, {"p": m})
    assert exc.value.code == "external_resource_unmanaged"
    existing = [
        {
            "kind": "network",
            "key": "shared",
            "attributes": {"subnet": "10.240.0.0/29", "gateway": "10.240.0.1"},
        },
        {
            "kind": "ip_address",
            "key": "shared/10.240.0.2",
            "attributes": {"network": "shared", "address": "10.240.0.2"},
        },
    ]
    result, *_ = render(tmp_path, {"p": m}, existing=existing)
    assert (
        result["p"]["services"]["worker"]["networks"]["net"]["ipv4_address"]
        == "10.240.0.3"
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m["networks"]["net"].pop("ipam"),
        lambda m: m["networks"]["net"]["ipam"]["config"][0].pop("gateway"),
        lambda m: m["services"]["worker"]["networks"]["net"].pop("ipv4_address"),
        lambda m: m["services"]["worker"].pop("networks"),
        lambda m: m["services"]["worker"]["ports"][0].pop("published"),
        lambda m: m["services"]["worker"]["ports"][0].update(published=0),
        lambda m: m["services"]["worker"]["ports"][0].update(published="20000-20002"),
        lambda m: m["services"]["worker"].update(
            volumes=[{"type": "volume", "target": "/data"}]
        ),
        lambda m: m["services"]["worker"].update(build="."),
        lambda m: m["services"]["worker"].update(scale=2),
        lambda m: m["services"]["worker"].update(deploy={"replicas": 2}),
        lambda m: m["services"]["worker"].update(network_mode="host"),
        lambda m: m["networks"]["net"].update(driver="overlay"),
        lambda m: m["networks"]["net"].update(driver_opts={"anything": "x"}),
        lambda m: m["networks"]["net"].update(enable_ipv6=True),
        lambda m: m["networks"]["net"]["ipam"]["config"].append(
            {"subnet": "10.0.0.0/24"}
        ),
        lambda m: m["services"]["worker"].update(pull_policy="always"),
    ],
)
def test_strict_rejections(tmp_path, mutate):
    m = model()
    mutate(m)
    with pytest.raises(ResourceError) as exc:
        render(tmp_path, {"p": m})
    assert "#/" in str(exc.value)


def test_ports_fixed_protocol_wildcard_and_exhaustion(tmp_path):
    a, b = model(), model()
    a["services"]["worker"]["ports"][0]["published"] = "20000"
    b["services"]["worker"]["ports"][0].update(published="20000", protocol="udp")
    render(tmp_path, {"a": a, "b": b})
    b["services"]["worker"]["ports"][0].update(protocol="tcp", host_ip="0.0.0.0")
    with pytest.raises(ResourceError) as exc:
        render(tmp_path, {"a": a, "b": b})
    assert exc.value.code == "resource_conflict"
    with pytest.raises(ResourceError) as exc:
        render(
            tmp_path,
            {"a": model(), "b": model()},
            settings=config(tmp_path, ports="20000"),
        )
    assert exc.value.code == "resource_pool_exhausted"
    a["services"]["worker"]["ports"][0]["published"] = "19999"
    with pytest.raises(ResourceError) as exc:
        render(tmp_path, {"a": a})
    assert exc.value.code == "resource_outside_pool"


def test_image_volume_coverage_and_bind_data(tmp_path):
    m = model()
    with pytest.raises(ResourceError, match="VOLUME"):
        render(tmp_path, {"p": m}, volumes=["/data"])
    m["services"]["worker"]["volumes"] = [
        {"type": "bind", "source": "{{ auto }}", "target": "/data"}
    ]
    result, assignments, res, uses, dirs = render(tmp_path, {"p": m}, volumes=["/data"])
    assert Path(dirs[0]).is_relative_to(tmp_path / "run" / "data")
    assert result["p"]["services"]["worker"]["pull_policy"] == "never"
    assert result["p"]["services"]["worker"]["image"].startswith("sha256:")


def test_input_and_identity(tmp_path):
    src = tmp_path / "assembled"
    src.mkdir()
    with pytest.raises(ResourceError):
        read_batch(src, tmp_path / "run")
    (src / "experiment.yaml").write_text(
        "projects:\n  zeta: [unavailable]\n  alpha: [unavailable]\n"
    )
    for g in ["zeta", "alpha"]:
        (src / (g + ".compose.yaml")).write_text(dump_yaml(model()))
    models, fingerprint, snapshot = read_batch(src, tmp_path / "run")
    assert snapshot == (src / "experiment.yaml").read_bytes()
    assert list(models) == ["zeta", "alpha"]
    with pytest.raises(ResourceError):
        read_batch(src, src / "child")
    (src / "extra.compose.yaml").write_text("services: {}")
    with pytest.raises(ResourceError):
        read_batch(src, tmp_path / "run")
    (src / "extra.compose.yaml").unlink()
    (src / "alpha.compose.yaml").write_text("name: forbidden\nservices: {}")
    with pytest.raises(ResourceError):
        read_batch(src, tmp_path / "run")


def test_projects_share_workspace_hash(tmp_path):
    concrete, *_ = render(tmp_path, {"zeta": model(), "alpha": model()})
    zeta = concrete["zeta"]["name"]
    alpha = concrete["alpha"]["name"]
    assert zeta.rsplit("-", 1)[0] == alpha.rsplit("-", 1)[0]
    assert zeta.endswith("-zeta") and alpha.endswith("-alpha")
    assert project_name(tmp_path / "run", "zeta") == zeta
    assert (
        project_name(tmp_path / "other" / "run", "zeta").split("-")[1]
        != zeta.split("-")[1]
    )


@pytest.mark.parametrize(
    "groups", [("ABC", "abc"), ("a" * 24 + "x", "a" * 24 + "y")]
)
def test_normalized_project_suffix_collision_rejected(tmp_path, groups):
    with pytest.raises(ResourceError, match="generated project name collision") as exc:
        render(tmp_path, {group: model() for group in groups})
    assert exc.value.code == "resource_conflict"


def test_literal_subnet_range_aux_and_capacity(tmp_path):
    m = model("10.240.2.0/24", "10.240.2.10", "10.240.2.1")
    block = m["networks"]["net"]["ipam"]["config"][0]
    block.update(ip_range="10.240.2.0/29", aux_addresses={"reserved": "10.240.2.2"})
    concrete, _, resources, _, _ = render(tmp_path, {"p": m})
    assert next(r["key"] for r in resources if r["kind"] == "subnet") == "10.240.2.0/24"
    m["networks"]["net"]["ipam"]["config"][0]["subnet"] = "10.241.0.0/24"
    with pytest.raises(ResourceError) as exc:
        render(tmp_path, {"p": m})
    assert exc.value.code == "resource_outside_pool"
    m = model()
    m["services"]["worker"]["networks"]["net"]["ipv4_address"] = "{{ auto:1 }}"
    m["networks"]["net"]["ipam"]["config"][0]["aux_addresses"] = {"aux": "10.240.2.2"}
    concrete, *_ = render(tmp_path, {"p": m})
    assert (
        concrete["p"]["networks"]["net"]["ipam"]["config"][0]["gateway"] == "10.240.2.3"
    )
    m = model("{{ auto:30 }}")
    m["services"]["second"] = {
        "image": "busybox:1.36",
        "networks": {"net": {"ipv4_address": "{{ auto }}"}},
    }
    with pytest.raises(ResourceError) as exc:
        render(tmp_path, {"p": m})
    assert exc.value.code == "subnet_capacity_exceeded"


def test_fixed_ip_collides_with_registered_endpoint(tmp_path):
    m = model(ip="10.240.0.2")
    m["networks"]["net"] = {"external": True, "name": "shared"}
    existing = [
        {
            "kind": "network",
            "key": "shared",
            "attributes": {"subnet": "10.240.0.0/29", "gateway": "10.240.0.1"},
        },
        {
            "kind": "ip_address",
            "key": "shared/10.240.0.2",
            "attributes": {"network": "shared", "address": "10.240.0.2"},
        },
    ]
    with pytest.raises(ResourceError) as exc:
        render(tmp_path, {"p": m}, existing=existing)
    assert exc.value.code == "resource_conflict" and exc.value.conflict


def test_subnet_best_fit_uses_ledger_holes_before_larger_low_addresses(tmp_path):
    existing = [
        {"kind": "subnet", "key": subnet, "attributes": {}}
        for subnet in (
            "10.240.0.64/26", "10.240.0.128/26",
            "10.240.0.192/27", "10.240.0.224/28",
        )
    ]
    result, *_ = render(
        tmp_path,
        {"small": model("{{ auto:29 }}"), "large": model("{{ auto:26 }}")},
        existing=existing,
        settings=config(tmp_path, pools="10.240.0.0/24"),
    )
    assert result["small"]["networks"]["net"]["ipam"]["config"][0]["subnet"] == "10.240.0.240/29"
    assert result["large"]["networks"]["net"]["ipam"]["config"][0]["subnet"] == "10.240.0.0/26"


def test_endpoint_prefers_single_address_hole(tmp_path):
    m = model("10.240.0.0/28", gateway="10.240.0.1")
    m["networks"]["net"]["ipam"]["config"][0]["aux_addresses"] = {
        "left": "10.240.0.4", "right": "10.240.0.6"
    }
    concrete, *_ = render(tmp_path, {"p": m})
    assert concrete["p"]["services"]["worker"]["networks"]["net"]["ipv4_address"] == "10.240.0.5"


def test_gateway_and_endpoint_use_smallest_contiguous_holes(tmp_path):
    m = model("10.240.0.0/28")
    m["networks"]["net"]["ipam"]["config"][0]["aux_addresses"] = {
        "left": "10.240.0.4", "right": "10.240.0.6"
    }
    concrete, *_ = render(tmp_path, {"p": m})
    assert concrete["p"]["networks"]["net"]["ipam"]["config"][0]["gateway"] == "10.240.0.5"
    assert concrete["p"]["services"]["worker"]["networks"]["net"]["ipv4_address"] == "10.240.0.1"


def test_endpoint_best_fit_in_registered_network(tmp_path):
    m = model()
    m["networks"]["net"] = {"external": True, "name": "shared"}
    existing = [
        {
            "kind": "network", "key": "shared",
            "attributes": {"subnet": "10.240.0.0/28", "gateway": "10.240.0.1"},
        },
        {
            "kind": "ip_address", "key": "shared/10.240.0.9",
            "attributes": {"network": "shared", "address": "10.240.0.9"},
        },
    ]
    concrete, *_ = render(tmp_path, {"p": m}, existing=existing)
    assert concrete["p"]["services"]["worker"]["networks"]["net"]["ipv4_address"] == "10.240.0.10"

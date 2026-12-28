import ipaddress
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from managed_docker_support import setup, remember, start
from workspace_support import cli, describe
from wcs_resource_manager.ipv4 import IPv4Space
from wcs_recipe.yaml_io import load_yaml

SCENE = Path(__file__).resolve().parent


def show_best_fit():
    pools = [ipaddress.IPv4Network(value) for value in ("10.0.0.0/24", "10.0.1.0/28")]
    space = IPv4Space(pools)
    small, large = space.take(29), space.take(24)
    assert str(small) == "10.0.1.0/29" and str(large) == "10.0.0.0/24"
    print(f"[网段分配] /29 → {small}，后续 /24 → {large}；选择最小足够空缺，保留大块。")
    space = IPv4Space(
        [ipaddress.IPv4Network("10.0.0.0/28")],
        [
            ipaddress.IPv4Network(value)
            for value in (
                "10.0.0.0/32",
                "10.0.0.1/32",
                "10.0.0.4/32",
                "10.0.0.6/32",
                "10.0.0.15/32",
            )
        ],
    )
    address = space.take(32).network_address
    assert str(address) == "10.0.0.5"
    print(f"[IP 分配] {address}；优先填长度为 1 的空缺。")


def exercise(work):
    show_best_fit()
    source = setup(SCENE, work)
    assembled = work / "assembled"
    assembly = cli(
        SCENE,
        "wcs_recipe.cli",
        ["assemble", str(source), "-dest", str(assembled)],
        "assemble-render",
        cwd=work,
    )
    assert (
        Path(assembly["data"]["experiment_snapshot"]).read_bytes()
        == source.read_bytes()
    )
    mount = assembly["data"]["projects"]["zeta"]["compose"]["services"]["worker"][
        "volumes"
    ][0]
    assert mount["type"] == "volume" and mount["source"] == "state"
    assert mount["volume"]["nocopy"]
    print(
        "[断言] Docker 已展开 named volume 短格式并保留 nocopy；auto/ref 留待 render。"
    )
    results = []
    for name, option in [("run-a", "-dest"), ("run-b", "--destination")]:
        destination = work / name
        remember(work, destination)
        doc = cli(
            SCENE,
            "wcs_resource_manager",
            ["compose", "render", str(assembled), option, str(destination)],
            name,
            cwd=work,
        )
        assert [p["group"] for p in doc["data"]["projects"]] == ["zeta", "alpha"]
        assert Path(doc["data"]["experiment_snapshot"]).read_bytes() == (assembled / "experiment.yaml").read_bytes()
        assert len({p["name"].split("-")[1] for p in doc["data"]["projects"]}) == 1
        bind = next(r for r in doc["data"]["resources"] if r["kind"] == "bind_path")
        assert bind["key"] == str(destination / "workspace")
        assert Path(bind["key"]).is_dir()
        print(f"[工作区] auto:workspace → {bind['key']}；每场实验单独创建可写目录。")
        results.append(doc["data"])
    left, right = results
    left_hash = left["projects"][0]["name"].split("-")[1]
    right_hash = right["projects"][0]["name"].split("-")[1]
    assert left_hash != right_hash
    print("[断言] 同一 render 目录内的项目共用 hash，不同目录的 hash 不同。")
    a = [
        ipaddress.ip_network(r["key"])
        for r in left["resources"]
        if r["kind"] == "subnet"
    ]
    b = [
        ipaddress.ip_network(r["key"])
        for r in right["resources"]
        if r["kind"] == "subnet"
    ]
    assert not any(x.overlaps(y) for x in a for y in b)
    assert {r["key"] for r in left["resources"] if r["kind"] == "host_port"}.isdisjoint(
        {r["key"] for r in right["resources"] if r["kind"] == "host_port"}
    )
    print("[断言] 两批尚未启动的预留已隔离网段和端口。")
    start(SCENE, work, left, "render-live")
    observed_ips, observed_ports, observed_subnets, observed_volumes, observed_binds = (
        set(),
        set(),
        set(),
        set(),
        set(),
    )
    for i, project in enumerate(left["projects"]):
        actual = cli(
            SCENE,
            "wcs_resource_manager",
            ["compose", "actual", project["name"]],
            f"actual-{i}",
            cwd=work,
        )["data"]
        assert actual["found"] and all(
            c["state"] == "running" for c in actual["containers"]
        )
        planned = {
            r["attributes"]["address"]
            for r in left["resources"]
            if r["kind"] == "ip_address"
        }
        observed = {
            n["ipv4_address"]
            for c in actual["containers"]
            for n in c["networks"]
            if n["ipv4_address"]
        }
        assert observed <= planned
        observed_ips.update(observed)
        observed_ports.update(
            f"{p['protocol']}/{p['host_ip']}/{p['host_port']}"
            for c in actual["containers"]
            for p in c["ports"]
        )
        observed_subnets.update(
            b["subnet"] for n in actual["networks"] for b in n["subnets"]
        )
        observed_volumes.update(v["name"] for v in actual["volumes"])
        observed_binds.update(
            m["source"]
            for c in actual["containers"]
            for m in c["mounts"]
            if m["type"] == "bind"
        )
    assert observed_ips == planned
    for kind, observed in [
        ("host_port", observed_ports),
        ("subnet", observed_subnets),
        ("volume", observed_volumes),
        ("bind_path", observed_binds),
    ]:
        assert observed == {r["key"] for r in left["resources"] if r["kind"] == kind}
    print(
        "[代理] 从调用目录 .env 注入所有 service，核对实际 exec 继承环境及内网直连名单。"
    )
    with (work / ".env").open("a") as stream:
        stream.write(
            "\nWCS_PROXY_URL=http://test-user:literal-$TOKEN@proxy.example:7890\nWCS_NO_PROXY=.example.internal\n"
        )
    destination = work / "run-proxy"
    remember(work, destination)
    cli(
        SCENE,
        "wcs_resource_manager",
        ["compose", "render", str(assembled), "-dest", str(destination)],
        "proxy-render",
        cwd=work,
    )
    cli(SCENE, "wcs_exp", ["up", str(destination)], "proxy-up", cwd=work)
    for project in ("zeta", "alpha"):
        model = load_yaml(destination / (project + ".compose.yaml"))
        for service in model["services"].values():
            environment = service["environment"]
            assert (
                environment["HTTP_PROXY"]
                == environment["http_proxy"]
                == "http://test-user:literal-$$TOKEN@proxy.example:7890"
            )
            assert (
                environment["HTTPS_PROXY"]
                == environment["https_proxy"]
                == "http://test-user:literal-$$TOKEN@proxy.example:7890"
            )
            assert {".test", ".example.internal", "worker", "client", "agent"} <= set(
                environment["NO_PROXY"].split(",")
            )
    execution = cli(
        SCENE,
        "wcs_exp",
        [
            "exec",
            str(destination),
            "zeta/worker",
            "--",
            "sh",
            "-c",
            'test "$HTTP_PROXY" = "$http_proxy" && test "$HTTPS_PROXY" = "$https_proxy" && test "$NO_PROXY" = "$no_proxy" && echo "proxy inherited: $HTTP_PROXY; bypass: $NO_PROXY"',
        ],
        "proxy-exec",
        cwd=work,
    )
    output = Path(execution["data"]["stdout"]).read_text()
    print(output, end="")
    assert "http://test-user:literal-$TOKEN@proxy.example:7890" in output
    assert "$$TOKEN" not in output
    assert execution["data"]["process_exit_code"] == 0
    print("[断言] 代理已进入容器及 exec，未添加任何宿主网站端口或改变 DNS。")
    return results


def main():
    describe(
        SCENE,
        "检查网段/IP 等长优先与最小足够空缺；组装并预留两批 BusyBox 实验，启动第一批，用 actual 与 exec 对照固定资源。",
    )
    exercise(SCENE / "output" / "manual")
    print(f"[清理入口] uv run python {SCENE.relative_to(SCENE.parents[2])}/reset.py")


if __name__ == "__main__":
    main()

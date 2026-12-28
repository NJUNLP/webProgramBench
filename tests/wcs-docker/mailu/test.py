"""Build missing Mailu images, exercise two independent experiment mail servers."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import OUTPUT, SCENE, WORK, cli, execute, exp, logs, prepare, recreate_mail


def check(name, mode, label=None):
    return execute(
        name,
        "client/ground",
        ["python3", "/workspace/check.py", mode, name],
        label or f"{name}-{mode}",
    )


def main():
    print(
        "[测试] 源码构建两个独立 Mailu：匿名 Hacker API、普通邮箱名、SMTP/IMAP/POP3、首次认领、超过 256 个账号/邮件、实例隔离、清空及 down -v。",
        flush=True,
    )
    print(
        "[范围] 仅操作本场景两个实验，不访问 V2 共享 Mailu；运行环境保留至 reset.py。",
        flush=True,
    )
    prepare()
    try:
        for name in ("alpha", "beta"):
            check(name, "seed")
        for name in ("alpha", "beta"):
            check(name, "verify")
        check("alpha", "protocol")
        check("alpha", "accounts")
        size = execute(
            "alpha",
            "mail/smtp",
            ["postconf", "-h", "message_size_limit"],
            "smtp-size-policy",
        )
        assert Path(size["stdout"]).read_text().strip() == "0"
        result = execute(
            "alpha",
            "mail/admin",
            [
                "python",
                "-c",
                """
import json
import ipaddress
from mailu import create_app, models
app = create_app()
with app.app_context():
    columns = set(models.HackerMailbox.__table__.columns.keys())
    assert not {'namespace', 'slot'} & columns
    assert models.HackerMailbox.query.count() > 256
    assert not models.User.query.join(models.HackerMailbox).filter(models.User.quota_bytes != 0).count()
    assert models.User.query.get('admin@mail.test').global_admin
    # Exercise the native sender-policy route with a tiny ordinary-user limit.
    # Hacker sends must never consume this counter.
    app.config['MESSAGE_RATELIMIT'] = '1/day'
    remote = str(next(ipaddress.ip_network(app.config['SUBNET']).hosts()))
    for _ in range(3):
        response = app.test_client().get('/internal/postfix/sender/rate/login-first@mail.test',
            environ_overrides={'REMOTE_ADDR': remote})
        assert response.status_code == 404
    print(json.dumps({'columns': sorted(columns), 'unlimited_quota': True, 'accounts': models.HackerMailbox.query.count()}))
""",
            ],
            "schema-quota",
        )
        assert json.loads(Path(result["stdout"]).read_text())["unlimited_quota"]
        check("alpha", "clear")
        check("beta", "verify", "beta-after-alpha-clear")
        # Leave a marker that down -v must actually remove.
        check("alpha", "seed", "alpha-before-recreate")
        recreate_mail()
        check("alpha", "seed", "alpha-after-recreate")
        check("beta", "verify", "beta-after-alpha-recreate")
        for name in ("alpha", "beta"):
            exp(name, ["status"], f"status-{name}")
            project = json.loads((OUTPUT / f"render-{name}.json").read_text())["data"][
                "projects"
            ]
            mail = next(p["name"] for p in project if p["group"] == "mail")
            observed = cli(
                "wcs_resource_manager", ["compose", "actual", mail], f"actual-{name}"
            )
            assert len(observed["containers"]) == 6
            assert all(
                m["type"] != "bind" or m["read_only"]
                for c in observed["containers"]
                for m in c["mounts"]
            )
            evidence = OUTPUT / "evidence" / name
            evidence.mkdir(parents=True, exist_ok=True)
            cli(
                "wcs_exp",
                [
                    "copy",
                    "out",
                    str(WORK / name),
                    "client/ground",
                    "/workspace/results/.",
                    str(evidence),
                ],
                f"evidence-{name}",
            )
        (OUTPUT / "verification.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "instances": 2,
                    "anonymous_api": True,
                    "unlimited_accounts_and_messages": True,
                },
                indent=2,
            )
        )
        print(
            f"[通过] Mailu 双实例、协议、匿名 API 与重置均已验证。\n[输出] {OUTPUT}\n[释放] uv run {SCENE / 'reset.py'}",
            flush=True,
        )
    finally:
        logs()


if __name__ == "__main__":
    main()

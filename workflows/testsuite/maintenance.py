from wcs_cli.event_logs import open_event_log


def reply(result):
    terminal = None
    with open_event_log(result["stdout"]) as events:
        for event in events:
            if event["type"] == "wcs.command.finished":
                terminal = event["data"]["result"]
    if terminal is None or terminal["status"] != "ok":
        raise RuntimeError(f"Container command failed; evidence: {result['stdout']}")
    return terminal["data"]

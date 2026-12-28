"""Install this experiment's fixed OpenCode settings into its user config."""

import json
import os
from pathlib import Path
import tempfile


WORKTREE_PLUGIN = b'''export default {
  id: "wcs.disable-worktree",
  async setup(ctx) {
    await ctx.tool.transform((editor) => {
      editor.remove("opencode_worktree_create");
      editor.remove("opencode_worktree_list");
      editor.remove("opencode_worktree_remove");
    });
  },
};
'''


def write_changed(target, content):
    if target.exists() and target.read_bytes() == content:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def install_worktree_plugin(config_home):
    # OpenCode checks worktree_remove with the same permission as file edits.
    return write_changed(config_home / 'opencode/plugins/wcs-disable-worktree.js', WORKTREE_PLUGIN)


def configure():
    source = json.loads(Path('/opt/wcs/opencode.json').read_text())
    config_home = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    install_worktree_plugin(config_home)
    target = config_home / 'opencode/opencode.json'
    config = json.loads(target.read_text()) if target.exists() else {}
    config.setdefault('$schema', source['$schema'])
    config['update'] = source['update']
    config['websearch'] = source['websearch']
    # Ground owns these global denials; keep unrelated user rules and append
    # them once so every stage, including native child agents, inherits them.
    rules = source['permissions']
    config['permissions'] = [rule for rule in config.get('permissions', []) if rule not in rules] + rules
    # The experiment owns these named MCP servers; preserve other user settings,
    # providers and independently configured servers in the same global file.
    config.setdefault('mcp', {}).setdefault('servers', {}).update(source['mcp']['servers'])
    content = (json.dumps(config, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()
    write_changed(target, content)


if __name__ == '__main__':
    configure()
    os.execvp('sleep', ['sleep', 'infinity'])

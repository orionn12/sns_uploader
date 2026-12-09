"""Start the Playwright MCP server (--extension) for any local agent (設計書 7-2).

Claude Code, Codex and Antigravity register this script as their MCP command instead of npx, so
the Playwright Extension token stays in the DPAPI vault: it is read here and handed to the
server only through the environment, never written to an agent's config file or command line.
Without a saved token the server still runs and the extension asks for Connect each session.
stdin/stdout are passed straight through (MCP stdio transport); this script prints nothing.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from browser_publish import PLAYWRIGHT_MCP, TOKEN_ENV, extension_env  # noqa: E402
from core import Stop, Vault  # noqa: E402


def main():
    try:
        env = extension_env(Vault()) or dict(os.environ)
    except Stop as error:
        print('playwright_mcp_launcher: ' + str(error), file=sys.stderr)
        return 2
    npx = shutil.which('npx.cmd') or shutil.which('npx')
    if not npx:
        print('playwright_mcp_launcher: npx was not found.', file=sys.stderr)
        return 2
    command = [npx, '-y', PLAYWRIGHT_MCP, '--extension', *sys.argv[1:]]
    try:
        return subprocess.call(command, env=env)
    except KeyboardInterrupt:
        return 130
    finally:
        env.pop(TOKEN_ENV, None)


if __name__ == '__main__':
    sys.exit(main())
